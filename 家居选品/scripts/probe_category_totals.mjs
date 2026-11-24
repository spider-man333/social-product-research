// 探测每个一级类目在 monthly-list 里的市场总数（只取第 1 页 size=1）
import fs from 'node:fs';

const roots = JSON.parse(fs.readFileSync('data/root_categories.json', 'utf8')).items;
const cookie = fs.readFileSync('data/_sellersprite_cookie.txt', 'utf8').trim();
const API = 'https://www.sellersprite.com/v3/api/market-summary/monthly-list';

const BASE = {
  marketId: 1, page: 1, size: 1, monthName: 'bsr_sales_nearly', selectType: '2', filterSub: false,
  weightUnit: 'g', subCategoryCode: '', subCategoryDesc: '', order: { field: 'total_sales', desc: true },
  sampleCount: 100, sampleNum: '', op: '', topn: 10, newReleaseNum: 6, symbolFlag: '', video: '',
  productTags: [], sellerTypes: [], eligibility: [], pkgDimensionTypeList: [], sellerNationList: [],
  minAvgSales: '', maxAvgSales: '', minAvgRevenue: '', maxAvgRevenue: '', minAvgBsr: '', maxAvgBsr: '',
  minAvgPrice: '', maxAvgPrice: '', minAvgWeight: '', maxAvgWeight: '', minAvgVolume: '', maxAvgVolume: '',
  minHeadListingAvgBsr: '', maxHeadListingAvgBsr: '', minHeadListingAvgSales: '', maxHeadListingAvgSales: '',
};

const one = async (id) => {
  const r = await fetch(API, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest',
      Cookie: cookie, Origin: 'https://www.sellersprite.com',
      Referer: 'https://www.sellersprite.com/v2/market-research',
      'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36',
    },
    body: JSON.stringify({ ...BASE, nodeIdPaths: [id], nodeIdPath: id }),
  });
  const j = await r.json().catch(() => null);
  if (!j || j.code !== 'OK') return { total: null, code: j?.code || r.status };
  return { total: j.data?.total ?? null, pages: j.data?.pages ?? null };
};

const out = [];
for (const root of roots) {
  const res = await one(root.id);
  out.push({ ...root, ...res });
  console.log(`${String(out.length).padStart(2)}. ${root.name.padEnd(38)} total=${res.total} pages=${res.pages}`);
  await new Promise(r => setTimeout(r, 1200 + Math.random() * 900));
}
fs.writeFileSync('data/root_category_totals.json', JSON.stringify(out, null, 1), 'utf8');

const sum = out.reduce((a, x) => a + (x.total || 0), 0);
const pages = out.reduce((a, x) => a + (x.pages || 0), 0);
console.log(`\n合计 ${sum} 个市场，${pages} 页，预计 ${Math.round(pages * 4 / 60)} 分钟`);
