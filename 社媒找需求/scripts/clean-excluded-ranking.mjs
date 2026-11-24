// 按当前品类排除规则清洗历史全局榜单（global-ranking.json）。
//
// 用法：
//   node scripts/clean-excluded-ranking.mjs            预演
//   node scripts/clean-excluded-ranking.mjs --apply    写盘（备份到 reports/_backup-excluded/）
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import { loadConfig } from '../src/config.mjs';
import { listRootFiles } from '../src/paths.mjs';
import { isExcludedCategory, dedupeRanking } from '../src/ai.mjs';

const APPLY = process.argv.includes('--apply');
const cfg = loadConfig();
const files = listRootFiles(cfg, (f) => /^global-ranking\.json$/i.test(f));
const backupDir = path.join(cfg.reportDir, '_backup-excluded');

function bucketExcluded(r) {
  const parts = [
    r.category, r.keywords, r.insight,
    ...(r.needRefs || []).map((n) => (typeof n === 'string' ? n : n?.need || '')),
  ].filter(Boolean).join(' ');
  return isExcludedCategory(parts);
}

console.log(`榜单文件 ${files.length} 份${APPLY ? '（写盘）' : '（预演）'}\n`);
let removedTotal = 0;
for (const file of files) {
  const raw = await fsp.readFile(file, 'utf8');
  const data = JSON.parse(raw);
  const before = (data.ranking || []).length;
  const kept = (data.ranking || []).filter((r) => {
    if (!bucketExcluded(r)) return true;
    removedTotal++;
    console.log(`  移除 #${r.rank} ${r.category}（${r.times} 条需求）`);
    return false;
  });
  if (kept.length === before) continue;
  data.ranking = dedupeRanking(kept);
  data.totalItems = data.ranking.length;
  data.cleanedAt = new Date().toLocaleString('zh-CN', { hour12: false });
  data.cleanedRule = '排除衣服/裤子/鞋子/帽子/液体与蜡类制剂；配件与器具保留';
  console.log(`${path.basename(file)} 类别 ${before} -> ${data.ranking.length}`);
  if (APPLY) {
    await fsp.mkdir(backupDir, { recursive: true });
    await fsp.writeFile(path.join(backupDir, path.basename(file)), raw, 'utf8');
    await fsp.writeFile(file, JSON.stringify(data, null, 2), 'utf8');
  }
}
console.log(`\n移除榜单类别：${removedTotal} 个`);
if (!APPLY) console.log('预演结束。加 --apply 写盘。');
else console.log(`原文件已备份到 ${backupDir}`);
