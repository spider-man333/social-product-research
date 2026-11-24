// 按当前品类排除规则清洗已生成的选品结果（.amazon.json）。
//
// 用法：
//   node scripts/clean-excluded-products.mjs            预演，只打印不改文件
//   node scripts/clean-excluded-products.mjs --apply    写盘（自动备份到 reports/_backup-excluded/）
//
// 规则：
//   1. 逐个商品判断 title / keyword / amazonCategory / categoryPath，命中排除类别的删掉
//   2. 若某个需求的商品被删空，该需求标记为「品类排除」，不再参与后续阶段
//   3. 同步重算 matchedNeeds / regions / novelty
//   4. 被删商品记进 need.excludedProducts，可追溯
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import { loadConfig } from '../src/config.mjs';
import { listKindFiles } from '../src/paths.mjs';
import { isExcludedCategory } from '../src/ai.mjs';

const APPLY = process.argv.includes('--apply');
const cfg = loadConfig();
const files = listKindFiles(cfg, 'amazon-products', (f) => /\.amazon\.json$/i.test(f));
const backupDir = path.join(cfg.reportDir, '_backup-excluded');

console.log(`选品结果 ${files.length} 份${APPLY ? '（写盘）' : '（预演，不写盘）'}\n`);

let totalRemoved = 0;
let totalEmptiedNeeds = 0;
let changedFiles = 0;

for (const file of files) {
  const raw = await fsp.readFile(file, 'utf8');
  const data = JSON.parse(raw);
  let changed = false;

  for (const need of data.needs || []) {
    const products = need.products || [];
    if (!products.length) continue;
    const kept = [];
    for (const p of products) {
      const text = [p.title, p.keyword, p.amazonCategory, p.categoryPath].filter(Boolean).join(' ');
      if (isExcludedCategory(text)) {
        need.excludedProducts = need.excludedProducts || [];
        need.excludedProducts.push({
          asin: p.asin, title: p.title, category: p.amazonCategory || '',
          reason: '品类排除（衣服/裤子/鞋子/帽子/液体制剂/服装等）',
        });
        totalRemoved++;
        changed = true;
      } else {
        kept.push(p);
      }
    }
    if (kept.length !== products.length) {
      need.products = kept;
      if (!kept.length && !need.verdictExcluded) {
        // 该需求原本有商品，现在全被排除 → 整条需求按品类排除
        need.verdict = 'excluded';
        need.reason = '该需求指向的全部商品属于排除品类（衣服/裤子/鞋子/帽子/液体制剂）';
        need.verdictExcluded = true;
        totalEmptiedNeeds++;
      }
    }
  }

  if (changed) {
    changedFiles++;
    // 重算统计
    const needs = data.needs || [];
    data.matchedNeeds = needs.filter((n) => (n.products || []).length > 0).length;
    if (data.regions?.matched) {
      const all = needs.flatMap((n) => n.products || []);
      const innovative = all.filter((p) => p.novelty?.innovative === true).length;
      data.regions.matched = { total: all.length, innovative, ordinary: all.length - innovative };
    }
    data.cleanedAt = new Date().toLocaleString('zh-CN', { hour12: false });
    data.cleanedRule = '排除衣服/裤子/鞋子/帽子/液体与蜡类制剂；配件与器具保留';

    const base = path.basename(file);
    console.log(`${base} 剩余商品 ${(data.needs || []).reduce((n, x) => n + (x.products || []).length, 0)}`);

    if (APPLY) {
      await fsp.mkdir(backupDir, { recursive: true });
      await fsp.writeFile(path.join(backupDir, base), raw, 'utf8');
      // 面板服务可能正持有文件句柄，直接覆盖写比 rename 稳。
      await fsp.writeFile(file, JSON.stringify(data, null, 2), 'utf8');
    }
  }
}

console.log(`\n删除商品：${totalRemoved} 个`);
console.log(`整条需求被排除：${totalEmptiedNeeds} 条`);
console.log(`修改文件：${changedFiles} / ${files.length}`);
if (!APPLY) console.log('\n预演结束。加 --apply 写盘（会自动备份原文件）。');
else console.log(`\n原文件已备份到 ${backupDir}`);
