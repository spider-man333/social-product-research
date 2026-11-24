// 一次性回填：给 sourcing-*.json 记录补亚马逊原商品主图（按 ASIN 从选品结果里查）。
import fsp from 'node:fs/promises';
import path from 'node:path';
import { findReport, listKindFiles } from '../src/paths.mjs';
import { listAmazonDocs } from '../src/amazon-pick.mjs';
import { loadConfig } from '../src/config.mjs';

const cfg = loadConfig();
// 1) ASIN -> 主图 映射
const imgMap = new Map();
for (const doc of await listAmazonDocs(cfg)) {
  const file = findReport(cfg, doc.jsonName, 'amazon-products');
  if (!file) continue;
  let data;
  try { data = JSON.parse(await fsp.readFile(file, 'utf8')); } catch { continue; }
  for (const n of data.needs || []) {
    for (const p of n.products || []) {
      if (p.asin && p.img && !imgMap.has(p.asin.toUpperCase())) imgMap.set(p.asin.toUpperCase(), p.img);
    }
  }
}
console.log('IMG_MAP_SIZE=' + imgMap.size);

// 2) 回填
let patched = 0, missing = 0, total = 0;
for (const file of listKindFiles(cfg, 'sourcing', (f) => /^sourcing-[A-Z0-9]{10}\.json$/i.test(f))) {
  total++;
  let d;
  try { d = JSON.parse(await fsp.readFile(file, 'utf8')); } catch { continue; }
  if (d.image) continue;
  const img = imgMap.get(String(d.asin || '').toUpperCase());
  if (!img) { missing++; continue; }
  d.image = img;
  await fsp.writeFile(file, JSON.stringify(d, null, 2), 'utf8');
  patched++;
}
console.log(`TOTAL=${total} PATCHED=${patched} NO_IMG_IN_AMAZON=${missing}`);
