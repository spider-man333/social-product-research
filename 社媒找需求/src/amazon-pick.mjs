// Amazon 选品：从「商品推测」文档取关键词 -> 搜索 -> AI 挑出符合的商品。
import fsp from 'node:fs/promises';
import path from 'node:path';
import { log } from './config.mjs';
import { searchMany } from './amazon.mjs';
import { outPath, findReport, listKindFiles } from './paths.mjs';

export const amazonDir = (cfg) => path.join(cfg.reportDir, 'amazon-products');

// The product doc uses this shape, so keywords are recoverable both by parse
// and by asking the model when the format drifts.
// The product doc keeps the exact comments that produced each need, in the
// "需求原文" line. Those are the quotes to show next to the products — they are
// what justified the keyword in the first place.
export function parseProductDoc(markdown) {
  const text = String(markdown || '').split('\n## 附：')[0];
  const blocks = [];
  const re = /^###\s+(\d+)\.\s*(.+)$/gm;
  const heads = [...text.matchAll(re)];
  for (let i = 0; i < heads.length; i++) {
    const start = heads[i].index;
    const end = i + 1 < heads.length ? heads[i + 1].index : text.length;
    const block = text.slice(start, end);
    const kwBlock = /```(?:[\w-]*)\n([\s\S]*?)```/.exec(block);
    const keywords = kwBlock
      ? kwBlock[1].split(/\r?\n/).map((s) => s.trim().toLowerCase()).filter(Boolean)
      : [];
    const productLine = (block.match(/\*\*推测商品\*\*[：:]\s*(.+)/) || [])[1]?.trim() || '';
    const evidenceLine = (block.match(/\*\*需求原文\*\*[：:]\s*(.+)/) || [])[1]?.trim() || '';
    blocks.push({
      index: Number(heads[i][1]),
      summary: heads[i][2].trim(),
      products: productLine,
      keywords: [...new Set(keywords)].slice(0, 8),
      evidence: evidenceLine,
      sourceUrl: (block.match(/\*\*来源\*\*[：:]\s*(\S+)/) || [])[1]?.trim() || '',
    });
  }
  return blocks.filter((b) => b.keywords.length);
}

// Split a "需求原文" line into individual verbatim quotes. The product doc
// writes them as  "a" / "b"  (ASCII or full-width quotes), sometimes followed
// by a parenthetical attribution.
export function splitEvidence(line) {
  const s = String(line || '').trim();
  if (!s) return [];
  const out = [];
  // match “...” or "..." runs
  const re = /[“"]([^”"]{4,})[”"]/g;
  let m;
  while ((m = re.exec(s))) out.push(m[1].trim());
  if (!out.length && s.length > 4 && !/^\(?link post/i.test(s)) out.push(s);
  return [...new Set(out)].slice(0, 4);
}

export function amazonDocNameFor(productDocName) {
  return productDocName.replace(/\.products\.md$/i, '') + '.amazon.md';
}

// Build the AI instruction: given keyword + scraped candidates, keep the ones
// that actually match the requirement, return 3-5.
const MATCH_INSTRUCTION = (blocks, results) => {
  const payload = blocks.map((b) => ({
    needId: b.index,
    need: b.summary,
    evidence: b.evidence,
    expectedProducts: b.products,
    source: b.sourceUrl,
    keywords: b.keywords.map((kw) => {
      const r = results.find((x) => x.keyword === kw);
      return {
        keyword: kw,
        candidates: (r?.items || []).slice(0, 10).map((it) => ({
          asin: it.asin, title: it.title, price: it.price, rating: it.rating,
          reviews: it.reviews, sponsored: it.sponsored,
        })),
      };
    }),
  }));

  return `你是亚马逊选品审核员。下面给出若干条「需求」（含当初产生这条需求的原帖评论）、以及从亚马逊搜索页抓到的候选商品（关键词、标题、价格、评分、评论数、是否广告）。

任务：为每条需求挑出**真正符合**的商品，每条需求保留 3-5 个，不多于 5 个、不少于 3 个（候选不足时给全部，并说明）。

判断标准：
- 标题描述的商品必须能解决该需求，不能只是品类相近
- 优先非广告（sponsored=false）、评分 4 分以上、评论数百以上的
- 同一需求下的商品不要重复同一型号的不同配色/规格，最多保留 2 个变体
- 不能因为关键词命中就判为符合，要看标题实际是什么东西
- 若某关键词下的候选全都不符合，就如实跳过，并在 keywordVerdicts 里写 none

严格输出 JSON，不要 markdown 代码块、不要任何解释文字：
{
  "needs": [
    {
      "needId": 1,
      "verdict": "matched" | "none",
      "reason": "一句话",
      "products": [
        { "asin": "B0...", "keyword": "命中该商品的搜索词", "matchScore": 0-100, "why": "为什么符合这条需求" }
      ],
      "keywordVerdicts": [ { "keyword": "xxx", "result": "good" | "weak" | "none", "note": "一句话" } ]
    }
  ]
}

数据：
${JSON.stringify(payload)}`;
};

function extractJson(text) {
  const s = String(text || '').trim();
  const fenced = /```(?:json)?\s*([\s\S]*?)```/.exec(s);
  const body = fenced ? fenced[1] : s;
  const start = body.indexOf('{');
  const end = body.lastIndexOf('}');
  if (start < 0 || end <= start) throw new Error('模型没有返回 JSON');
  return JSON.parse(body.slice(start, end + 1));
}

// Parse a combined thread doc into {url,title,comments:[{id,author,score,text}]}.
// Used to look up the full text of a quoted comment when available.
export function parseThreadComments(markdown) {
  const threads = [];
  for (const raw of String(markdown || '').split(/\n---\n/)) {
    const block = raw.trim();
    if (!/^##\s+\S/.test(block)) continue;
    const title = (block.match(/^##\s+(.+)$/m) || [])[1]?.trim() || '';
    const url = (block.match(/^\*\*URL:\*\*\s*(\S+)/m) || [])[1]?.trim() || '';
    const comments = [];
    const lines = block.split('\n');
    let cur = null;
    for (const line of lines) {
      const m = /^(>+)\s*\*\*(.+?)\*\*\s*\(score:\s*(-?\d+)\)\s*$/.exec(line);
      if (m) {
        if (cur) comments.push(cur);
        cur = { id: `c${comments.length + 1}`, depth: m[1].length - 1, author: m[2].trim(), score: Number(m[3]), text: '' };
        continue;
      }
      const body = /^(>+)\s?(.*)$/.exec(line);
      if (cur && body && body[1].length >= cur.depth + 1) {
        const t = body[2].replace(/^>\s?/, '').trim();
        if (t) cur.text += (cur.text ? ' ' : '') + t;
      } else if (cur) {
        comments.push(cur); cur = null;
      }
    }
    if (cur) comments.push(cur);
    threads.push({ url, title, comments: comments.filter((c) => c.text) });
  }
  return threads;
}

// Merge the model's picks back onto the scraped product data.
export function buildResult(productDocName, blocks, results, aiPicks) {
  const byAsin = new Map();
  for (const r of results) for (const it of r.items) byAsin.set(it.asin, it);

  const needs = [];
  for (const pick of aiPicks.needs || []) {
    const block = blocks.find((b) => b.index === Number(pick.needId));
    if (!block) continue;
    const products = (pick.products || []).slice(0, 5).map((p) => {
      const raw = byAsin.get(p.asin) || {};
      return {
        asin: p.asin,
        title: raw.title || '',
        href: raw.href || `https://www.amazon.com/dp/${p.asin}`,
        img: raw.img || '',
        price: raw.price || '',
        rating: raw.rating || '',
        reviews: raw.reviews || '',
        sponsored: !!raw.sponsored,
        keyword: p.keyword || '',
        matchScore: Number(p.matchScore) || 0,
        why: p.why || '',
      };
    });
    // the quotes that generated this need, taken verbatim from the product doc
    const quotes = splitEvidence(block.evidence).map((t) => ({
      text: t,
      author: '',
      score: null,
      threadUrl: block.sourceUrl || '',
      threadTitle: '',
    }));

    needs.push({
      needId: block.index,
      need: block.summary,
      expected: block.products,
      source: block.sourceUrl,
      verdict: pick.verdict === 'matched' && products.length ? 'matched' : 'none',
      reason: pick.reason || '',
      quotes,
      products,
      keywordVerdicts: Array.isArray(pick.keywordVerdicts) ? pick.keywordVerdicts : [],
    });
  }
  return {
    source: productDocName,
    generatedAt: new Date().toLocaleString('zh-CN', { hour12: false }),
    totalNeeds: blocks.length,
    matchedNeeds: needs.filter((n) => n.verdict === 'matched').length,
    needs,
  };
}

export function renderAmazonMarkdown(result) {
  const md = [];
  md.push(`# 亚马逊选品结果`);
  md.push('');
  md.push(`- 来源商品文档：${result.source}`);
  md.push(`- 生成时间：${result.generatedAt}`);
  md.push(`- 需求条目：${result.totalNeeds} 条，命中商品：${result.matchedNeeds} 条`);
  md.push('');
  md.push('| 需求 | 关键词 | 商品 | 价格 | 评分 | ASIN |');
  md.push('|---|---|---|---|---|---|');
  for (const n of result.needs) {
    if (!n.products.length) continue;
    for (const p of n.products) {
      md.push(`| ${esc(n.need)} | ${esc(p.keyword)} | ${esc(p.title)} | ${esc(p.price)} | ${esc(p.rating)} | ${p.asin} |`);
    }
  }
  const none = result.needs.filter((n) => !n.products.length);
  if (none.length) {
    md.push('');
    md.push('## 未找到合适商品的需求');
    md.push('');
    for (const n of none) md.push(`- ${n.need}${n.reason ? '：' + n.reason : ''}`);
  }
  md.push('');
  return md.join('\n');
}

const esc = (s) => String(s || '').replace(/\|/g, '/').replace(/\r?\n/g, ' ');

// ---- persistence ----------------------------------------------------------
export async function saveAmazonResult(cfg, result) {
  const name = amazonDocNameFor(result.source);
  const md = renderAmazonMarkdown(result).replace(
    /^- 需求条目.*$/m,
    `- 需求条目：${result.totalNeeds} 条，命中商品：${result.matchedNeeds} 条`,
  );
  await fsp.writeFile(await outPath(cfg, 'amazon-products', name), md, 'utf8');
  await fsp.writeFile(await outPath(cfg, 'amazon-products', name.replace(/\.amazon\.md$/, '.amazon.json')), JSON.stringify(result, null, 2), 'utf8');
  return name;
}

export async function listAmazonDocs(cfg) {
  const files = listKindFiles(cfg, 'amazon-products', (f) => f.endsWith('.amazon.json'));
  const out = [];
  for (const file of files) {
    const f = path.basename(file);
    const st = await fsp.stat(file);
    let meta = {};
    try { meta = JSON.parse(await fsp.readFile(file, 'utf8')); } catch {}
    out.push({
      name: f.replace(/\.amazon\.json$/, '.amazon.md'),
      jsonName: f,
      source: meta.source || '',
      generatedAt: meta.generatedAt || '',
      totalNeeds: meta.totalNeeds ?? 0,
      matchedNeeds: meta.matchedNeeds ?? 0,
      productCount: (meta.needs || []).reduce((n, x) => n + (x.products?.length || 0), 0),
      mtime: st.mtimeMs,
    });
  }
  return out.sort((a, b) => b.mtime - a.mtime);
}

export async function loadAmazonResult(cfg, jsonName) {
  const safe = path.basename(jsonName);
  const file = findReport(cfg, safe, 'amazon-products');
  if (!file) throw new Error('结果不存在');
  return JSON.parse(await fsp.readFile(file, 'utf8'));
}

export async function deleteAmazonDoc(cfg, name) {
  const safe = path.basename(name).replace(/\.amazon\.md$/i, '');
  for (const f of [`${safe}.amazon.md`, `${safe}.amazon.json`]) {
    const file = findReport(cfg, f, 'amazon-products');
    if (file) await fsp.unlink(file).catch(() => {});
  }
}

export { MATCH_INSTRUCTION, extractJson };

// Translate the quotes and keywords into Chinese so the panel reads naturally.
// One call; failures are non-fatal (the result is still saved untranslated).
export async function translateResult(ai, chatFn, result) {
  const quotes = new Set();
  const keywords = new Set();
  for (const n of result.needs || []) {
    for (const q of n.quotes || []) if (q.text && !q.zh) quotes.add(q.text);
    for (const p of n.products || []) if (p.keyword && !p.keywordZh) keywords.add(p.keyword);
  }
  if (!quotes.size && !keywords.size) return 0;

  const prompt = `把下面的英文翻译成简体中文。要求：
- 评论是 Reddit 用户的原话，保留口语感和语气，不要润色成书面语
- 关键词是亚马逊搜索词，译成产品品类的常用中文说法
- 保持原意，不要加解释
- 严格输出 JSON，不要 markdown 代码块，不要任何多余文字

输出格式：
{"quotes":{"英文原文":"中文翻译"},"keywords":{"英文关键词":"中文翻译"}}

待翻译：
${JSON.stringify({ quotes: [...quotes].slice(0, 60), keywords: [...keywords].slice(0, 80) }, null, 2)}`;

  try {
    const { content } = await chatFn(ai, [
      { role: 'system', content: '你是翻译，只输出合法 JSON。' },
      { role: 'user', content: prompt },
    ]);
    const s = content.trim().replace(/^```(?:json)?\s*/, '').replace(/```\s*$/, '');
    const a = s.indexOf('{'), b = s.lastIndexOf('}');
    const map = JSON.parse(s.slice(a, b + 1));
    const qMap = map.quotes || {};
    const kMap = map.keywords || {};
    let n = 0;
    for (const need of result.needs || []) {
      for (const q of need.quotes || []) if (!q.zh && qMap[q.text]) { q.zh = qMap[q.text]; n++; }
      for (const p of need.products || []) if (!p.keywordZh && kMap[p.keyword]) { p.keywordZh = kMap[p.keyword]; n++; }
    }
    return n;
  } catch (e) {
    log('翻译失败（不影响结果）：' + (e.message || e));
    return 0;
  }
}

// Full pipeline: product doc -> keywords -> Amazon search -> AI pick -> save.
export async function pickFromProductDoc(cfg, ai, chatFn, productDocName, { onProgress = () => {}, shouldStop = () => false } = {}) {
  const src = findReport(cfg, productDocName, 'product-guess');
  if (!src) throw new Error(`找不到商品文档 ${productDocName}`);
  const markdown = await fsp.readFile(src, 'utf8');
  const blocks = parseProductDoc(markdown);
  if (!blocks.length) throw new Error(`${productDocName} 里没有解析到关键词（需要「AI 推测商品」生成的文档）`);

  const keywords = [...new Set(blocks.flatMap((b) => b.keywords))].slice(0, 20);
  onProgress({ phase: 'keywords', message: `共 ${blocks.length} 条需求、${keywords.length} 个关键词` });

  const results = await searchMany(cfg, keywords, {
    gapMs: 12000 + Math.floor(Math.random() * 4000),
    shouldStop,
    onProgress: (p) => {
      if (p.phase === 'searching') onProgress({ phase: 'searching', message: `[${p.index}/${p.total}] 搜索「${p.keyword}」`, index: p.index, total: p.total });
      else if (p.phase === 'waiting') onProgress({ phase: 'waiting', message: `等待 ${Math.round(p.wait / 1000)}s 再搜下一个` });
      else if (p.phase === 'stopped') onProgress({ phase: 'stopped', message: '已被手动停止，保留已搜到的商品' });
      else onProgress({ phase: p.phase, message: 'Amazon 返回验证页，已停止后续搜索' });
    },
  });

  const blocked = results.filter((r) => r.blocked).length;
  const got = results.reduce((n, r) => n + r.items.length, 0);
  log(`Amazon 搜索完成：${results.length} 个关键词，${got} 个商品，${blocked} 次被拦截`);
  if (!got) throw new Error('Amazon 没有返回任何商品（可能被反爬拦截，稍后重试或降低频率）');

  onProgress({ phase: 'ai', message: 'AI 正在筛选符合的商品' });
  const { content } = await chatFn(ai, [
    { role: 'system', content: '你是严谨的亚马逊选品审核员，只输出合法 JSON。' },
    { role: 'user', content: MATCH_INSTRUCTION(blocks, results) },
  ]);
  const picks = extractJson(content);
  const result = buildResult(productDocName, blocks, results, picks);
  onProgress({ phase: 'translate', message: '翻译原评论和关键词' });
  await translateResult(ai, chatFn, result);
  const name = await saveAmazonResult(cfg, result);
  onProgress({ phase: 'done', message: `完成：${result.matchedNeeds}/${result.totalNeeds} 条需求命中` });
  return { name, result, blocked };
}

export async function listProductDocsReady(cfg) {
  const files = listKindFiles(cfg, 'product-guess', (f) => f.endsWith('.products.md'));
  const out = [];
  for (const abs of files) {
    const f = path.basename(abs);
    const st = await fsp.stat(abs);
    let kw = 0;
    let blocks = 0;
    try {
      const parsed = parseProductDoc(await fsp.readFile(abs, 'utf8'));
      blocks = parsed.length;
      kw = parsed.reduce((n, b) => n + b.keywords.length, 0);
    } catch {}
    out.push({ name: f, keywords: kw, blocks, mtime: st.mtimeMs });
  }
  return out.sort((a, b) => b.mtime - a.mtime);
}

// Docs still awaiting an Amazon search: have keywords, no result yet.
// Docs already searched are excluded, so the panel's picker only ever offers
// genuinely pending work.
export async function listAmazonPending(cfg) {
  const results = await listAmazonDocs(cfg);
  const done = new Set(results.map((r) => r.source));
  const all = await listProductDocsReady(cfg);
  const pending = all.filter((d) => d.keywords > 0 && !done.has(d.name));
  return {
    pending: pending.map((d) => ({ name: d.name, keywords: d.keywords, mtime: d.mtime })),
    doneCount: all.filter((d) => done.has(d.name)).length,
    noKeywords: all.filter((d) => d.keywords === 0).length,
  };
}

// Product docs that actually have searchable keywords. A doc where the model
// found no concrete products has nothing to search, so it must not be retried
// every round.
export async function listSearchableProductDocs(cfg) {
  return (await listProductDocsReady(cfg)).filter((d) => d.keywords > 0);
}