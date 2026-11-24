// 按当前品类排除规则清洗搜索趋势报告（.trend.json）与运营计划候选。
//
// 用法：
//   node scripts/clean-excluded-trends.mjs            预演
//   node scripts/clean-excluded-trends.mjs --apply    写盘（备份到 reports/_backup-excluded/）
//
// 做的事：
//   1. 趋势报告里命中排除品类的商品直接移除，并重算 summary
//   2. 已生成的运营计划（plan-<ASIN>.json）里如果商品属于排除品类，标为失效
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import { loadConfig } from '../src/config.mjs';
import { listKindFiles } from '../src/paths.mjs';
import { isExcludedProductRecord } from '../src/ai.mjs';
import { summarize } from '../src/search-trend.mjs';

const APPLY = process.argv.includes('--apply');
const cfg = loadConfig();
const backupDir = path.join(cfg.reportDir, '_backup-excluded');
const trendFiles = listKindFiles(cfg, 'amazon-products', (f) => f.endsWith('.trend.json'));

console.log(`趋势报告 ${trendFiles.length} 份${APPLY ? '（写盘）' : '（预演，不写盘）'}\n`);

let removed = 0;
let changedFiles = 0;
const removedList = [];

for (const file of trendFiles) {
  const raw = await fsp.readFile(file, 'utf8');
  const rep = JSON.parse(raw);
  const before = (rep.products || []).length;
  const kept = [];
  for (const p of rep.products || []) {
    if (isExcludedProductRecord(p)) {
      removed++;
      removedList.push({ asin: p.asin, title: String(p.title || '').slice(0, 50) });
      continue;
    }
    kept.push(p);
  }
  if (kept.length === before) continue;

  changedFiles++;
  rep.products = kept;
  if (typeof summarize === 'function') {
    try { rep.summary = summarize(rep.products); } catch {}
  }
  rep.cleanedAt = new Date().toLocaleString('zh-CN', { hour12: false });
  rep.cleanedRule = '排除衣服/裤子/鞋子/帽子/液体与蜡类制剂；配件与器具保留';
  console.log(`${path.basename(file)} 商品 ${before} -> ${kept.length}`);

  if (APPLY) {
    await fsp.mkdir(backupDir, { recursive: true });
    await fsp.writeFile(path.join(backupDir, path.basename(file)), raw, 'utf8');
    await fsp.writeFile(file, JSON.stringify(rep, null, 2), 'utf8');
  }
}

// 运营计划：记录里商品属于排除品类的，打上失效标记
const planFiles = listKindFiles(cfg, 'amazon-products', (f) => /^plan-[A-Z0-9]{10}\.json$/i.test(f));
let planInvalidated = 0;
for (const file of planFiles) {
  const raw = await fsp.readFile(file, 'utf8');
  let rec;
  try { rec = JSON.parse(raw); } catch { continue; }
  const prod = rec.plan?.product || {};
  if (rec.excluded) continue;
  if (!isExcludedProductRecord(prod)) continue;
  planInvalidated++;
  console.log(`计划失效 ${rec.asin} | ${String(prod.title || '').slice(0, 50)}`);
  if (APPLY) {
    rec.excluded = true;
    rec.excludedReason = '品类排除（衣服/裤子/鞋子/帽子/液体制剂等）';
    await fsp.mkdir(backupDir, { recursive: true });
    await fsp.writeFile(path.join(backupDir, path.basename(file)), raw, 'utf8');
    await fsp.writeFile(file, JSON.stringify(rec, null, 2), 'utf8');
  }
}

console.log(`\n移除趋势商品：${removed} 个`);
console.log(`修改趋势文件：${changedFiles} / ${trendFiles.length}`);
console.log(`失效运营计划：${planInvalidated} 份`);
if (removedList.length) {
  console.log('\n被移除的商品：');
  for (const r of removedList.slice(0, 40)) console.log(`  ${r.asin} | ${r.title}`);
}
if (!APPLY) console.log('\n预演结束。加 --apply 写盘（自动备份）。');
else console.log(`\n原文件已备份到 ${backupDir}`);
