// CLI: convert URL docs -> full thread docs via the extension, then merge.
//   node scripts/run-plugin-export.mjs           # all docs (only not-yet-converted URLs)
//   node scripts/run-plugin-export.mjs 1 2 3     # only these doc numbers
import { loadConfig, ensureDirs, log } from '../src/config.mjs';
import { ensureBrowser } from '../src/browser.mjs';
import { convertDocs, listUrlDocs } from '../src/plugin.mjs';

const cfg = loadConfig();
await ensureDirs(cfg);

const docs = process.argv.slice(2).filter((a) => /^\d+$/.test(a)).map(String);
await ensureBrowser(cfg);

const before = await listUrlDocs(cfg);
for (const d of before) {
  log(`  ${d.name}: ${d.urls} 个 URL · 待转化 ${d.fresh} · 已转化 ${d.done}`);
}

try {
  const { results, merged, skipped } = await convertDocs(cfg, docs, {
    onProgress: (p) => log(p.message || `${p.doc || ''} ${p.current || 0}/${p.total || 0}`),
  });
  log('');
  for (const r of results) log(`  ${r.file}: 提交 ${r.urlCount}，抓到 ${r.captured} ${r.ok ? 'OK' : 'FAIL'}`);
  log(`合并完成：${merged.posts} 条 -> reports/${merged.name}`);
  if (skipped) log(`跳过已转化：${skipped} 条`);
} catch (e) {
  log('失败：' + (e.message || e));
  process.exit(1);
}
process.exit(0);
