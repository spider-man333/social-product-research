// Convert URL docs into full thread documents via the "Reddit to Claude
// Exporter" extension, then merge the exports into one combined document.
// Tracks converted URLs so the same thread is never fetched twice.
import fs from 'node:fs/promises';
import path from 'node:path';
import { CDP, sleep, fetchJSON } from './cdp.mjs';
import { log } from './config.mjs';
import { outPath, findReport, listRootFiles } from './paths.mjs';
import { claimTab, releaseTab } from './browser.mjs';

const EXT_ID = 'oagnefcgckojleeahikjlkjbkofimmln';
const POPUP_URL = `chrome-extension://${EXT_ID}/popup/popup.html`;
const SETTLE_MS = 5000;

const URL_RE = /^https:\/\/www\.reddit\.com\/r\/[^/]+\/comments\//;

const convertedFile = (cfg) => path.join(path.dirname(cfg.stateFile), 'converted.json');
const docRecordsFile = (cfg) => path.join(path.dirname(cfg.stateFile), 'converted-docs.json');

// Serialize read-modify-write on the JSON state files: two concurrent
// saveDocRecord/markConverted calls otherwise clobber each other's changes.
let writeChain = Promise.resolve();
function serialize(fn) {
  const next = writeChain.then(fn, fn);
  writeChain = next.catch(() => {});
  return next;
}

async function loadDocRecords(cfg) {
  try {
    return JSON.parse(await fs.readFile(docRecordsFile(cfg), 'utf8'));
  } catch {
    return {};
  }
}

export async function loadDocRecord(cfg, docName) {
  const all = await loadDocRecords(cfg);
  return all[docName] || null;
}

export async function saveDocRecord(cfg, docName, patch) {
  return serialize(async () => {
    const all = await loadDocRecords(cfg);
    all[docName] = { ...(all[docName] || {}), ...patch };
    await fs.mkdir(path.dirname(docRecordsFile(cfg)), { recursive: true });
    await fs.writeFile(docRecordsFile(cfg), JSON.stringify(all, null, 2), 'utf8');
    return all[docName];
  });
}

export async function loadConverted(cfg) {
  try {
    const raw = JSON.parse(await fs.readFile(convertedFile(cfg), 'utf8'));
    return { urls: raw.urls || {} };
  } catch {
    return { urls: {} };
  }
}

export async function saveConverted(cfg, data) {
  await fs.mkdir(path.dirname(convertedFile(cfg)), { recursive: true });
  await fs.writeFile(convertedFile(cfg), JSON.stringify(data, null, 2), 'utf8');
}

export async function markConverted(cfg, urls, meta = {}) {
  return serialize(async () => {
    const data = await loadConverted(cfg);
    const at = new Date().toLocaleString('zh-CN', { hour12: false });
    for (const u of urls) data.urls[u] = { at, ...meta };
    await saveConverted(cfg, data);
    return Object.keys(data.urls).length;
  });
}

export async function readDocUrls(file) {
  const text = await fs.readFile(file, 'utf8');
  return text.split(/\r?\n/).map((l) => l.trim()).filter((l) => URL_RE.test(l));
}

export async function listUrlDocs(cfg) {
  // doc files live in reports/<month>/ (legacy: flat reports/)
  const files = listRootFiles(cfg, (f) => /^reddit-doc-\d{3}\.md$/.test(f));
  const out = [];
  for (const abs of files) {
    const f = path.basename(abs);
    const urls = await readDocUrls(abs);
    const st = await fs.stat(abs);
    const index = Number(f.match(/(\d{3})/)[1]);

    // per-doc completion is recorded when its summary doc was produced
    const rec = await loadDocRecord(cfg, f);
    const converted = await loadConverted(cfg);
    const done = urls.filter((u) => converted.urls[u]).length;
    const fresh = urls.length - done;

    out.push({
      name: f,
      index,
      urls: urls.length,
      done,
      fresh,
      status: rec?.status || (fresh === 0 && urls.length ? 'done' : 'pending'),
      combined: rec?.combined || null,
      convertedAt: rec?.convertedAt || null,
      mtime: st.mtimeMs,
    });
  }
  return out;
}

function downloadDir() {
  return path.join(process.env.USERPROFILE || '', 'Downloads');
}

// Run the extension over [{file, urls}] and return per-doc results + exports.
export async function runPluginExport(cfg, jobs, { onProgress = () => {} } = {}) {
  const popupTab = await fetchJSON(`${cfg.baseUrl}/json/new?${encodeURIComponent(POPUP_URL)}`, { method: 'PUT' })
    .catch(() => fetchJSON(`${cfg.baseUrl}/json/new?${encodeURIComponent(POPUP_URL)}`));
  claimTab(popupTab.id, 'convert');
  const cdp = await CDP.connect(popupTab.webSocketDebuggerUrl);
  await cdp.send('Page.enable');
  await cdp.send('Runtime.enable');
  await sleep(1500);

  const exports = [];
  const results = [];
  try {
    for (let d = 0; d < jobs.length; d++) {
      const { file, urls } = jobs[d];
      onProgress({ phase: 'converting', doc: file, docIndex: d + 1, docTotal: jobs.length, current: 0, total: urls.length });

      const before = new Set(
        (await fs.readdir(downloadDir()).catch(() => []))
          .filter((x) => /^reddit-export-\d{4}-\d{2}-\d{2}-\d{4}\.md$/.test(x)),
      );

      await cdp.eval(`new Promise(r => chrome.storage.local.set({ threadQueue: [] }, r))`);
      await cdp.eval(`new Promise(r => chrome.storage.local.remove('bulkProgress', r))`);
      await cdp.eval(`(() => {
        document.getElementById('bulkBtn').click();
        document.querySelector('.bulk-tab[data-tab="urls"]').click();
        document.getElementById('bulkUrlInput').value = ${JSON.stringify(urls.join('\n'))};
        document.getElementById('bulkAddBtn').click();
        return true;
      })()`);

      const end = Date.now() + 30 * 60 * 1000;
      let done = null;
      while (Date.now() < end) {
        const p = await cdp.eval(`new Promise(r => chrome.storage.local.get('bulkProgress', o => r(o.bulkProgress || null)))`);
        if (p) {
          if (p.status === 'fetching') {
            onProgress({ phase: 'converting', doc: file, docIndex: d + 1, docTotal: jobs.length, current: p.current, total: p.total });
          }
          if (p.status === 'done' || p.status === 'cancelled') { done = p; break; }
        }
        await sleep(1500);
      }

      const queue = await cdp.eval(`new Promise(r => chrome.storage.local.get('threadQueue', o => r(o.threadQueue||[])))`);
      const capturedUrls = (queue || []).map((t) => t.url).filter(Boolean);

      await cdp.eval(`document.getElementById('exportBtn').click()`);
      let exportFile = null;
      const dlEnd = Date.now() + 30000;
      while (Date.now() < dlEnd) {
        await sleep(1000);
        const files = await fs.readdir(downloadDir()).catch(() => []);
        const fresh = files.find((x) => /^reddit-export-\d{4}-\d{2}-\d{2}-\d{4}\.md$/.test(x) && !before.has(x));
        if (fresh) { exportFile = fresh; break; }
      }

      if (exportFile) exports.push(exportFile);

      // Immediately turn this doc's export into its own summary document and
      // mark the doc completed, so progress is not lost if a later doc fails.
      let combined = null;
      if (exportFile && capturedUrls.length) {
        await markConverted(cfg, capturedUrls, { via: 'plugin', doc: file });
        const merged = await mergeExports(cfg, [exportFile], { label: file });
        combined = merged.name;
        await saveDocRecord(cfg, file, {
          status: 'done',
          combined,
          convertedAt: new Date().toLocaleString('zh-CN', { hour12: false }),
          captured: capturedUrls.length,
          urlCount: urls.length,
        });
      } else {
        await saveDocRecord(cfg, file, {
          status: 'failed',
          captured: capturedUrls.length,
          urlCount: urls.length,
          error: done?.status === 'cancelled' ? 'canceled' : (done ? 'no export file' : 'timeout'),
        });
      }

      const result = {
        file,
        urlCount: urls.length,
        captured: capturedUrls.length,
        capturedUrls,
        exportFile,
        combined,
        ok: capturedUrls.length > 0 && !!exportFile,
        note: done?.message || (done ? '' : 'timeout'),
      };
      results.push(result);
      onProgress({ phase: 'doc-done', doc: file, docIndex: d + 1, docTotal: jobs.length, current: urls.length, total: urls.length, result });
      await sleep(SETTLE_MS);
    }
  } finally {
    try { await fetchJSON(`${cfg.baseUrl}/json/close/${popupTab.id}`); } catch {}
    releaseTab(popupTab.id);
    cdp.close();
  }

  return { results, exports };
}

// Merge export files into one combined markdown (dedupe by URL).
// `label` (a source doc name) is folded into the output filename.
export async function mergeExports(cfg, exportFiles, { label = '' } = {}) {
  const dir = downloadDir();
  const parts = [];
  const seen = new Set();
  let duplicates = 0;

  for (const f of exportFiles) {
    const text = await fs.readFile(path.join(dir, f), 'utf8').catch(() => '');
    if (!text) continue;
    const idx = text.indexOf('\n---\n');
    const body = idx >= 0 ? text.slice(idx + 5) : text;
    const blocks = body.split(/\n---\n/).map((b) => b.trim()).filter(Boolean);
    for (const b of blocks) {
      const u = (b.match(/\*\*URL:\*\*\s*(\S+)/) || [])[1];
      if (u && seen.has(u)) { duplicates++; continue; }
      if (u) seen.add(u);
      parts.push(b);
    }
  }

  const stamp = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  const tag = label
    ? '-' + label.replace(/\.md$/i, '').replace(/^reddit-doc-/, 'doc')
    : '';
  let name = `reddit-threads-combined${tag}-${stamp.getFullYear()}-${pad(stamp.getMonth() + 1)}-${pad(stamp.getDate())}-${pad(stamp.getHours())}${pad(stamp.getMinutes())}${pad(stamp.getSeconds())}.md`;

  // avoid clobbering a same-second doc: probe for a free filename
  let n = 1;
  while (findReport(cfg, name)) {
    name = name.replace(/(-?\d+)?\.md$/, `-${n}.md`);
    n++;
    if (n > 99) break;
  }

  const out = [];
  out.push('# Reddit 帖子汇总（标题 + 评论）');
  out.push('');
  if (label) out.push(`- 来源文档：${label}`);
  out.push(`- 生成时间：${stamp.toLocaleString('zh-CN', { hour12: false })}`);
  out.push(`- 合并文件数：${exportFiles.length}`);
  out.push(`- 帖子数：${seen.size}`);
  out.push('');
  out.push('---');
  out.push('');
  out.push(parts.join('\n\n---\n\n'));
  out.push('');
  out.push('---');

  const filePath = await outPath(cfg, '', name);
  await fs.writeFile(filePath, out.join('\n'), 'utf8');

  return { name, path: filePath, posts: seen.size, duplicates, mergedFiles: exportFiles.length, urls: [...seen] };
}

export async function convertDocs(cfg, docNames, { onProgress = () => {} } = {}) {
  const all = await listUrlDocs(cfg);
  const target = docNames && docNames.length
    ? all.filter((d) => docNames.includes(d.name) || docNames.includes(String(d.index)))
    : all;
  if (!target.length) throw new Error('没有可转化的文档');

  // Only docs that still have unconverted URLs.
  const jobs = [];
  let skipped = 0;
  for (const d of target) {
    if (d.fresh === 0) { skipped += d.urls; continue; }
    const docPath = findReport(cfg, d.name);
    if (!docPath) { skipped += d.urls; continue; }
    const urls = await readDocUrls(docPath);
    const converted = await loadConverted(cfg);
    const fresh = urls.filter((u) => !converted.urls[u]);
    skipped += urls.length - fresh.length;
    if (fresh.length) jobs.push({ file: d.name, urls: fresh });
  }
  if (!jobs.length) throw new Error('所选文档的 URL 都已转化过，无需重复转化');

  onProgress({ phase: 'converting', message: `待转化 ${jobs.reduce((n, j) => n + j.urls.length, 0)} 个 URL（跳过已转化 ${skipped} 个）` });
  const { results } = await runPluginExport(cfg, jobs, { onProgress });

  // Each doc already produced its own summary doc inside runPluginExport.
  const produced = results.filter((r) => r.combined).map((r) => ({ source: r.file, name: r.combined }));
  const posts = results.reduce((n, r) => n + (r.captured || 0), 0);
  onProgress({ phase: 'done', message: `完成：${results.filter((r) => r.ok).length}/${results.length} 个文档，${posts} 个帖子` });

  const convertedTotal = Object.keys((await loadConverted(cfg)).urls).length;
  return { results, merged: { posts, name: produced.at(-1)?.name || '', docs: produced }, skipped, convertedTotal };
}

export { downloadDir };
