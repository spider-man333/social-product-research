import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import { CDP, sleep, fetchJSON } from './cdp.mjs';
import { listPages, claimTab, releaseTab } from './browser.mjs';
import { log } from './config.mjs';
import { loadState as loadShardState, createBufferedSaver } from './state.mjs';
import { outPath } from './paths.mjs';

// ---------------------------------------------------------------------------
// Human-like flow (exactly what the user asked for):
//   on the listing -> click post -> read the address-bar URL -> go back to the
//   listing -> scroll down to the next post -> click it -> ... one at a time.
// No pre-batching, no Ctrl+click new tabs, no parallel opening.
// ---------------------------------------------------------------------------

const isPostUrl = (u) => /^https?:\/\/(www\.)?reddit\.com\/r\/[^/]+\/comments\//i.test(String(u || ''));
const postIdOf = (u) => (String(u || '').match(/\/comments\/([a-z0-9]+)/i) || [])[1] || '';
const cleanUrl = (u) => String(u || '').split('?')[0].replace(/\/+$/, '');

// Snapshot of posts currently in the listing, in DOM order.
const LIST_ITEMS_JS = `(() => {
  const out = [];
  const seen = new Set();
  for (const el of document.querySelectorAll('shreddit-post')) {
    if (el.closest('shreddit-ad-post')) continue;
    const perm = el.getAttribute('permalink') || el.getAttribute('content-href') || '';
    const id = (perm.match(/\\/comments\\/([a-z0-9]+)/i) || [])[1] || '';
    if (!id || seen.has(id)) continue;
    seen.add(id);
    out.push({
      id,
      href: perm ? new URL(perm, location.href).href : '',
      title: el.getAttribute('post-title') || '',
      sub: el.getAttribute('subreddit-prefixed-name') || '',
    });
  }
  return out;
})()`;

// Scroll the post into view and return clicking coordinates of its title link.
const POST_BOX_JS = (id) => `(async () => {
  const id = ${JSON.stringify(id)};
  let a = null;
  for (const el of document.querySelectorAll('shreddit-post')) {
    const perm = el.getAttribute('permalink') || el.getAttribute('content-href') || '';
    if (!perm.includes('/comments/' + id)) continue;
    a = el.querySelector('a[slot="full-post-link"], a[href*="/comments/"]') || el;
    break;
  }
  if (!a) a = document.querySelector('a[href*="/comments/${id}"]');
  if (!a) return { found: false };
  a.scrollIntoView({ block: 'center' });
  await new Promise(r => setTimeout(r, 400));
  const r = a.getBoundingClientRect();
  const x = Math.round(Math.min(window.innerWidth - 6, Math.max(6, r.left + Math.min(r.width / 2, 300))));
  const y = Math.round(Math.min(window.innerHeight - 6, Math.max(6, r.top + Math.min(r.height / 2, 18))));
  return { found: true, x, y };
})()`;

const READ_STATE_JS = `(() => {
  const h1 = document.querySelector('h1[slot="title"], shreddit-post h1, h1');
  const t = document.querySelector('shreddit-post');
  return {
    loc: String(location.href),
    title: h1 ? h1.textContent.trim() : '',
    sub: t ? (t.getAttribute('subreddit-prefixed-name') || '') : '',
    body: document.body ? document.body.innerText.slice(0, 300) : '',
  };
})()`;

async function waitFor(fn, timeoutMs, interval = 300) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    try { if (await fn()) return true; } catch {}
    await sleep(interval);
  }
  return false;
}

// State now lives in monthly shards (see state.mjs). These thin wrappers keep
// the collector readable while delegating the sharding and buffering.
function loadState(cfg) {
  return loadShardState(cfg);
}

function runId() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
}

const esc = (s) => String(s || '').replace(/\|/g, '\\|').replace(/\r?\n/g, ' ');

function buildMarkdown({ title, run, posts, previousCount }) {
  const md = [];
  md.push(`# ${title}`);
  md.push('');
  md.push(`- 任务时间：${run.startedAt}`);
  md.push(`- 来源列表页：${run.sourceUrl}`);
  md.push(`- 本次新采集：${posts.length} 条`);
  if (previousCount !== undefined) md.push(`- 历史累计：${previousCount} 条`);
  md.push('');
  md.push('| # | 标题 | 版块 | 分数 | 评论 | URL |');
  md.push('|---|---|---|---|---|---|');
  posts.forEach((p, i) => {
    md.push(`| ${i + 1} | ${esc(p.title)} | ${esc(p.subreddit)} | ${esc(p.score)} | ${esc(p.comments)} | ${esc(p.url)} |`);
  });
  md.push('');
  md.push('## URL 列表');
  md.push('');
  posts.forEach((p, i) => md.push(`${i + 1}. ${p.url}`));
  md.push('');
  return md.join('\n');
}

function buildCsv(posts) {
  const q = (s) => `"${String(s ?? '').replace(/"/g, '""')}"`;
  const rows = ['index,title,subreddit,score,comments,url'];
  posts.forEach((p, i) => rows.push([i + 1, p.title, p.subreddit, p.score, p.comments, p.url].map(q).join(',')));
  return '﻿' + rows.join('\n');
}

// ---- chunked documents ----------------------------------------------------
// Posts are stored in state.documents[] as chunks of `reportChunkSize`. A chunk
// that reaches the size is sealed and a new one starts. Sealed docs never change.
function chunkDocs(state, size) {
  state.documents = state.documents || [];
  return state.documents;
}

function activeDoc(state) {
  const docs = state.documents || [];
  for (let i = docs.length - 1; i >= 0; i--) {
    if (!docs[i].sealed) return docs[i];
  }
  return null;
}

function newDoc(index) {
  return {
    id: `doc-${String(index).padStart(3, '0')}`,
    index,
    createdAt: new Date().toLocaleString('zh-CN', { hour12: false }),
    sealed: false,
    posts: [],
  };
}

// Append a post record to the active chunk, sealing when full.
function appendToDoc(state, rec, size) {
  chunkDocs(state, size);
  let doc = activeDoc(state);
  if (!doc) {
    doc = newDoc((state.documents.at(-1)?.index || 0) + 1);
    state.documents.push(doc);
  }
  // avoid duplicates within the same doc
  if (doc.posts.some((p) => p.url === rec.url)) return doc;
  doc.posts.push(rec);
  if (doc.posts.length >= size) {
    doc.sealed = true;
    doc.sealedAt = new Date().toLocaleString('zh-CN', { hour12: false });
    state.documents.push(newDoc(doc.index + 1)); // pre-create the next one
  }
  return doc;
}

function docMarkdown(doc, extra = {}) {
  const md = [];
  md.push(`# Reddit 帖子 URL 文档 ${String(doc.index).padStart(3, '0')}`);
  md.push('');
  md.push(`- 创建时间：${doc.createdAt}`);
  if (doc.sealedAt) md.push(`- 封存时间：${doc.sealedAt}`);
  md.push(`- 状态：${doc.sealed ? '已完成' : '进行中'}`);
  md.push(`- 条数：${doc.posts.length}`);
  md.push('');
  doc.posts.forEach((p) => md.push(p.url));
  md.push('');
  return md.join('\n');
}

function docFileName(doc) {
  return `reddit-doc-${String(doc.index).padStart(3, '0')}`;
}

async function writeDocFiles(cfg, doc, sourceUrl) {
  const base = await outPath(cfg, '', docFileName(doc));
  const root = path.dirname(base);
  const stem = path.join(root, docFileName(doc));
  await fsp.writeFile(`${stem}.md`, docMarkdown(doc, { sourceUrl }), 'utf8');
  await fsp.writeFile(`${stem}.csv`, buildCsv(doc.posts), 'utf8');
  await fsp.writeFile(`${stem}.json`, JSON.stringify(doc, null, 2), 'utf8');
  return `${docFileName(doc)}.md`;
}

export async function collect(cfg, { onProgress = () => {} } = {}) {
  const startedAt = new Date().toLocaleString('zh-CN', { hour12: false });
  const run = { id: runId(), startedAt, sourceUrl: cfg.sourceUrl, status: 'running' };
  const state = loadState(cfg);
  state.seen = state.seen || {};
  state.runs = state.runs || [];
  const saver = createBufferedSaver(cfg, { everyN: 20, everyMs: 120000 });

  // Collection uses real coordinate-based clicks, so it needs its OWN tab:
  // sharing one with the converter or Amazon searcher would make the clicks
  // land on whatever that other stage navigated to. Always open a fresh tab
  // and close it when done.
  let tab;
  let createdTab = true;
  try {
    tab = await fetchJSON(`${cfg.baseUrl}/json/new?${encodeURIComponent(cfg.sourceUrl)}`, { method: 'PUT' });
  } catch {
    tab = await fetchJSON(`${cfg.baseUrl}/json/new?${encodeURIComponent(cfg.sourceUrl)}`);
  }
  claimTab(tab.id, 'collect');

  const cdp = await CDP.connect(tab.webSocketDebuggerUrl);
  await cdp.send('Page.enable');
  await cdp.send('Runtime.enable');
  // bringToFront is required for trusted mouse events to hit this tab
  await cdp.send('Page.bringToFront');

  const ensureListing = async () => {
    const cur = await cdp.eval(`location.href`).catch(() => '');
    if (!isPostUrl(cur)) {
      const ok = await cdp.eval(`document.querySelectorAll('shreddit-post').length > 0`).catch(() => false);
      if (ok) return true;
    }
    await cdp.send('Page.navigate', { url: cfg.sourceUrl });
    await waitFor(() => cdp.eval(`document.readyState === 'complete'`), 25000);
    await waitFor(() => cdp.eval(`document.querySelectorAll('shreddit-post').length > 0`), 20000);
    await sleep(1200);
    return true;
  };

  // Returning from a post resets Reddit's virtual list to the top, which is why
  // scrolling stalled after a few posts. Remember where we were and put it back.
  let listScrollY = 0;
  const rememberScroll = async () => {
    try { listScrollY = await cdp.eval(`window.scrollY`) || 0; } catch {}
  };
  const restoreScroll = async () => {
    if (!listScrollY) return;
    try {
      await cdp.eval(`window.scrollTo(0, ${Math.round(listScrollY)})`);
      await sleep(600);
      await cdp.eval(`window.dispatchEvent(new Event('scroll'))`);
    } catch {}
  };

  const goBack = async () => {
    await rememberScroll();
    // Real in-page Back, as a user pressing the back button.
    await cdp.eval(`history.back()`).catch(() => {});
    const back = await waitFor(async () => {
      const u = await cdp.eval(`location.href`).catch(() => '');
      return !isPostUrl(u);
    }, 15000, 350);
    if (!back) {
      const ok = await ensureListing();
      await restoreScroll();
      return ok;
    }
    await waitFor(() => cdp.eval(`document.querySelectorAll('shreddit-post').length > 0`), 15000);
    await sleep(800 + Math.floor(Math.random() * 700));
    await restoreScroll();
    return true;
  };

  // Find the post's link in the current DOM. The virtual list only keeps ~28
  // recent nodes, so most harvested ids are no longer present — do a *quick*
  // search (a couple of scrolls) and give up fast; clickPost falls back to
  // direct navigation. A long scroll search here used to cost 40-60s per post
  // and was the main reason collection crawled.
  const locatePost = async (id) => {
    let box = await cdp.eval(POST_BOX_JS(id)).catch(() => null);
    if (box?.found) return box;
    for (let i = 0; i < 3; i++) {
      await cdp.eval(`(() => {
        window.scrollBy(0, Math.round(window.innerHeight * 0.7));
        window.dispatchEvent(new Event('scroll'));
        return 1;
      })()`).catch(() => {});
      await sleep(600);
      box = await cdp.eval(POST_BOX_JS(id)).catch(() => null);
      if (box?.found) return box;
    }
    return null;
  };

  // Open a post directly by its permalink — used when the DOM no longer holds
  // the node (virtual list recycled it). Falls back to a real navigation so the
  // page is still reached the way a user would, just without the click.
  const openByUrl = async (href) => {
    if (!href) return false;
    await cdp.send('Page.navigate', { url: href });
    return waitFor(async () => {
      const u = await cdp.eval(`location.href`).catch(() => '');
      return isPostUrl(u);
    }, 25000, 350);
  };

  // Trusted single click (no modifier) on the post's title link.
  const clickPost = async (id, href) => {
    const box = await locatePost(id);
    if (!box) {
      // node is gone from the virtual list; navigate instead of failing
      return openByUrl(href);
    }
    await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: box.x, y: box.y });
    await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: box.x, y: box.y, button: 'left', clickCount: 1 });
    await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: box.x, y: box.y, button: 'left', clickCount: 1 });
    const navigated = await waitFor(async () => isPostUrl(await cdp.eval(`location.href`).catch(() => '')), 25000, 350);
    if (navigated) return true;
    // fallback: DOM click on the link
    await cdp.eval(`(() => {
      for (const el of document.querySelectorAll('shreddit-post')) {
        const perm = el.getAttribute('permalink') || el.getAttribute('content-href') || '';
        if (!perm.includes('/comments/' + ${JSON.stringify(id)})) continue;
        const a = el.querySelector('a[slot="full-post-link"], a[href*="/comments/"]');
        if (a) { a.click(); return true; }
      }
      const a = document.querySelector('a[href*="/comments/${id}"]');
      if (a) { a.click(); return true; }
      return false;
    })()`).catch(() => false);
    const ok = await waitFor(async () => isPostUrl(await cdp.eval(`location.href`).catch(() => '')), 25000, 350);
    if (ok) return true;
    return openByUrl(href);
  };

  await ensureListing();
  onProgress({ phase: 'listing', message: '已在列表页，开始逐条点击进入' });

  const chunkSize = Math.max(1, Number(cfg.reportChunkSize) || 20);
  // hard bound: a non-positive maxPosts would make the loop below never end
  const maxPosts = Math.max(1, Number(cfg.maxPosts) || 40);
  const newPosts = [];
  let addDoc = null;
  let docSealedThisRun = 0;
  let fallbackReloads = 0;
  const visited = new Set();       // ids clicked this run
  const alreadySeen = new Set(     // ids already stored with a valid URL
    Object.entries(state.seen).filter(([, v]) => isPostUrl(v.url)).map(([k]) => k),
  );

  // Reddit renders a virtual list (~28 nodes kept, off-screen ones recycled)
  // but the feed itself loads endlessly as you scroll down. So we interleave:
  // scroll a bit -> the next new post appears -> click into it -> read the
  // address bar -> back -> scroll on. 滚一个、采一个，跟着信息流一直往下走。
  const pickNextNew = async () => {
    const items = await cdp.eval(LIST_ITEMS_JS).catch(() => []);
    return (items || []).find((it) => it.id && !visited.has(it.id) && !alreadySeen.has(it.id)) || null;
  };

  // Scroll until an unseen post renders (or we conclude the feed is exhausted).
  const scrollForNext = async () => {
    for (let i = 0; i < 200; i++) {
      await cdp.eval(`(() => {
        window.scrollBy(0, Math.round(window.innerHeight * 0.8));
        window.dispatchEvent(new Event('scroll'));
        return 1;
      })()`).catch(() => {});
      await sleep(1000 + Math.floor(Math.random() * 400));

      const next = await pickNextNew();
      if (next) return next;

      // stuck at the bottom: give the feed a few seconds to append more
      const atBottom = await cdp.eval(`(() => {
        const h = document.documentElement;
        return h.scrollTop + window.innerHeight >= h.scrollHeight - 200;
      })()`).catch(() => false);
      if (atBottom) {
        await sleep(3000);
        const still = await cdp.eval(`(() => {
          const h = document.documentElement;
          return h.scrollTop + window.innerHeight >= h.scrollHeight - 200;
        })()`).catch(() => false);
        if (still && i > 20) return null; // feed genuinely exhausted
      }
    }
    return null;
  };

  for (let step = 0; newPosts.length < maxPosts; step++) {
    // Look at the current listing, pick the first post we have not handled yet.
    let next = await pickNextNew();

    // Scroll down to reveal more posts if everything visible is handled.
    if (!next) next = await scrollForNext();

    if (!next) {
      // feed reshuffled into the same posts — reload once for a fresh batch
      fallbackReloads++;
      if (fallbackReloads > 2) break;
      await ensureListing();
      continue;
    }
    fallbackReloads = 0;

    const id = next.id;
    visited.add(id);

    let ok = false;
    let reason = '';
    let landed = '';
    let title = '';
    let sub = next.sub || '';

    for (let attempt = 0; attempt < 3 && !ok; attempt++) {
      try {
        const clicked = await clickPost(id, next.href);
        if (!clicked) { reason = 'no-navigation'; await ensureListing(); continue; }

        await waitFor(() => cdp.eval(`document.readyState === 'complete'`), 20000);
        await sleep(700 + Math.floor(Math.random() * 700));

        const st = await cdp.eval(READ_STATE_JS);
        landed = cleanUrl(st?.loc || '');
        const isError = /^chrome-error:/.test(st?.loc || '') ||
          /HTTP ERROR|该网页无法正常运作|Something went wrong|blocked/i.test(st?.body || '');
        const is429 = /HTTP ERROR 429|429/i.test(st?.body || '');

        if (isError || !isPostUrl(landed)) {
          reason = is429 ? '429' : (isError ? 'error-page' : 'bad-url');
          await goBack();
          if (is429) {
            const backoff = Math.min(180000, 30000 * (attempt + 1));
            onProgress({ phase: 'opening', message: `[${newPosts.length + 1}] 被限流，等待 ${Math.round(backoff / 1000)}s 后重试` });
            await sleep(backoff);
          }
          continue;
        }

        title = (st?.title || '').trim();
        sub = (st?.sub || sub || '').trim();
        ok = true;

        // leave the post and return to the listing, then pause like a human
        await goBack();
      } catch (e) {
        reason = String(e.message || e);
        await ensureListing();
        await sleep(2500);
      }
    }

    // If we never managed to open it, still return to the listing for the next.
    const cur = await cdp.eval(`location.href`).catch(() => '');
    if (isPostUrl(cur)) await goBack();

    const good = (s) => s && s.length > 3 && !/^(www\.)?reddit\.com$/i.test(s.trim()) &&
      !/HTTP ERROR|该网页无法正常运作/i.test(s);
    const finalTitle = good(title) ? title : (good(next.title) ? next.title.trim() : '');
    const finalUrl = ok && isPostUrl(landed) ? landed : cleanUrl(next.href);

    const rec = {
      url: finalUrl,
      title: finalTitle,
      subreddit: sub || '',
      score: '',
      comments: '',
      author: '',
      collectedAt: new Date().toLocaleString('zh-CN', { hour12: false }),
      runId: run.id,
      ...(!ok ? { note: 'open-failed: ' + reason } : {}),
    };
    const prev = state.seen[id] || { firstSeen: rec.collectedAt };
    state.seen[id] = {
      ...prev,
      ...rec,
      title: rec.title || prev.title || '',
      url: isPostUrl(finalUrl) ? finalUrl : (isPostUrl(prev.url) ? prev.url : finalUrl),
    };
    newPosts.push(state.seen[id]);

    // put it into the active 20-item document (seals + starts a new one when full)
    addDoc = appendToDoc(state, state.seen[id], chunkSize);
    if (addDoc.sealed) docSealedThisRun++;

    // Buffered state write: the doc file is small and still written per post,
    // but the state JSON is only flushed every N posts (or every 2 minutes).
    saver.push(state);
    await writeDocFiles(cfg, addDoc, cfg.sourceUrl);
    onProgress({
      phase: 'opening',
      message: `[${newPosts.length}/${maxPosts}] 已加入文档 ${String(addDoc.index).padStart(3, '0')}（${addDoc.posts.length}/${chunkSize}）`,
      index: newPosts.length, total: maxPosts,
      docIndex: addDoc.index, docCount: addDoc.posts.length, docSealed: addDoc.sealed,
    });

    await sleep(cfg.openPostDelayMin + Math.floor(Math.random() * Math.max(1, cfg.openPostDelayMax - cfg.openPostDelayMin)));
  }

  if (createdTab) {
    try { await fetchJSON(`${cfg.baseUrl}/json/close/${tab.id}`); } catch {}
    releaseTab(tab.id);
  }
  cdp.close();

  // ---- documents / reports ----
  // doc files were written per post into the current month folder; just make
  // sure the folder exists for the aggregate files below
  await fsp.mkdir(cfg.reportDir, { recursive: true });

  const all = Object.values(state.seen).sort((a, b) => String(b.collectedAt).localeCompare(String(a.collectedAt)));
  const allMd = await outPath(cfg, '', 'all-posts.md');
  const allRoot = path.dirname(allMd);
  await fsp.writeFile(allMd,
    buildMarkdown({ title: 'Reddit 帖子 URL 全量汇总', run, posts: all, previousCount: all.length }), 'utf8');
  await fsp.writeFile(path.join(allRoot, 'all-posts.csv'), buildCsv(all), 'utf8');
  await fsp.writeFile(path.join(allRoot, 'all-posts.json'),
    JSON.stringify({ updatedAt: new Date().toISOString(), posts: all }, null, 2), 'utf8');

  const sealedDocs = (state.documents || []).filter((d) => d.sealed && d.posts.length).length;
  const activeDocNow = activeDoc(state);
  run.status = 'done';
  run.finishedAt = new Date().toLocaleString('zh-CN', { hour12: false });
  run.count = newPosts.length;
  run.totalSeen = all.length;
  run.docCount = sealedDocs + (activeDocNow && activeDocNow.posts.length ? 1 : 0);
  run.newDocs = docSealedThisRun;
  run.currentDoc = activeDocNow ? `${activeDocNow.id}(${activeDocNow.posts.length}/${chunkSize})` : null;
  state.runs.unshift(run);
  state.runs = state.runs.slice(0, 200);
  saver.push(state);
  await saver.flush(); // final flush: everything collected this run is on disk

  onProgress({
    phase: 'done',
    message: `完成：本次 ${newPosts.length} 条，文档 ${run.docCount} 个（新增封存 ${docSealedThisRun}），累计 ${all.length} 条`,
    totalSeen: all.length, docCount: run.docCount,
  });
  return { run, posts: newPosts };
}

export { loadState, buildMarkdown, buildCsv, writeDocFiles, docFileName, docMarkdown, activeDoc };
