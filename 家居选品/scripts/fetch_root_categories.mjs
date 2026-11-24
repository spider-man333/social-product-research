// 拉卖家精灵的完整类目树，输出一级类目（深度 0），写入 data/root_categories.json
import fs from 'node:fs';

const url = 'https://www.sellersprite.com/v2/competitor-lookup/nodes?marketId=1&table=bsr_sales_nearly';
const cookie = fs.readFileSync('data/_sellersprite_cookie.txt', 'utf8').trim();

const r = await fetch(url, {
  headers: {
    Accept: 'application/json, text/plain, */*',
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36',
    Cookie: cookie,
    Referer: 'https://www.sellersprite.com/v2/market-research',
    'X-Requested-With': 'XMLHttpRequest',
  },
});
const text = await r.text();
let j;
try { j = JSON.parse(text); } catch { console.error('非 JSON:', text.slice(0, 300)); process.exit(1); }

const items = j.items || [];
const roots = items.map(x => ({
  id: String(x.id),
  name: x.label || x.nodeLabel || String(x.id),
  locale_name: x.nodeLabelLocale || '',
  products: x.products ?? null,
  children: Array.isArray(x.children) ? x.children.length : x.children ?? null,
}));

fs.writeFileSync('data/root_categories.json', JSON.stringify({
  fetched_at: new Date().toISOString(), market: 'US', items: roots,
}, null, 1), 'utf8');

console.log(`一级类目 ${roots.length} 个：`);
roots.forEach((x, i) => console.log(`${String(i + 1).padStart(2)}. ${x.name} / ${x.locale_name}  [${x.id}]  ${x.products ?? '?'} 个商品`));
