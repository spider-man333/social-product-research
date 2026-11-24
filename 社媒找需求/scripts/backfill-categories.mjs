// 给历史数据补抓亚马逊真实面包屑类目。
// 旧版本只写了 model 推测出来的 marketQuery，没有 amazonCategory/categorySource，
// 所以页面上显示的是「查询：Hat Chin Straps」这种模型编的名字。
import fsp from 'node:fs/promises';
import { loadConfig } from '../src/config.mjs';
import { loadAiConfig, chat } from '../src/ai.mjs';
import { verifyMarkets } from '../src/market-verify.mjs';
import { findReport } from '../src/paths.mjs';
import path from 'node:path';

const cfg = loadConfig();
const ai = await loadAiConfig(cfg);
const dir = 'reports/2026-11/amazon-products';

const files = (await fsp.readdir(dir)).filter((f) => f.endsWith('.amazon.json'));
const todo = [];
for (const f of files) {
  const j = JSON.parse(await fsp.readFile(path.join(dir, f), 'utf8'));
  const missing = (j.needs || []).flatMap((n) => n.products || []).filter((p) => !p.amazonCategory);
  if (missing.length) todo.push({ file: f, count: missing.length });
}

console.log(`需要补抓类目的结果: ${todo.length} 份，共 ${todo.reduce((n, x) => n + x.count, 0)} 个商品`);
if (!todo.length) process.exit(0);

// 命令行可传一个文件名只跑那一份，方便先验证
const only = process.argv[2];
const targets = only ? todo.filter((t) => t.file.includes(only)) : todo;

for (let i = 0; i < targets.length; i++) {
  const { file, count } = targets[i];
  console.log(`\n[${i + 1}/${todo.length}] ${file} (${count} 个商品缺类目)`);
  const full = findReport(cfg, file, 'amazon-products');
  if (!full) { console.log('  找不到文件，跳过'); continue; }
  const result = JSON.parse(await fsp.readFile(full, 'utf8'));
  try {
    await verifyMarkets(cfg, ai, chat, result, {
      onProgress: (p) => { if (p.product) console.log('   ', String(p.product).slice(0, 60)); },
    });
    await fsp.writeFile(full, JSON.stringify(result, null, 2), 'utf8');
    const now = (result.needs || []).flatMap((n) => n.products || []).filter((p) => p.amazonCategory).length;
    console.log(`  完成：${now} 个商品有真实类目`);
  } catch (e) {
    console.log('  失败:', String(e.message || e).slice(0, 120));
  }
}
process.exit(0);
