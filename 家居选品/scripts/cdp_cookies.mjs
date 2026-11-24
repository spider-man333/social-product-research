// 从已登录的常驻 Chrome（CDP）导出 sellersprite 的 Cookie 头，并可选执行一段页面内 fetch。
// 用法：node scripts/cdp_cookies.mjs            -> 打印 Cookie 头
//       node scripts/cdp_cookies.mjs --test     -> 额外验证市场列表接口
import fs from 'node:fs';

const CDP = 'http://127.0.0.1:9333';
const target = 'https://www.sellersprite.com';

const list = await (await fetch(`${CDP}/json/list`)).json();
const page = list.find(x => x.type === 'page' && x.url.startsWith(target));
if (!page) {
  console.error('没有找到 sellersprite 页面，请确认浏览器已打开并登录');
  process.exit(1);
}

const ws = new WebSocket(page.webSocketDebuggerUrl);
let id = 0;
const pending = new Map();
ws.addEventListener('message', ev => {
  const msg = JSON.parse(ev.data);
  if (msg.id && pending.has(msg.id)) {
    pending.get(msg.id)(msg);
    pending.delete(msg.id);
  }
});
await new Promise((res, rej) => {
  ws.addEventListener('open', res, { once: true });
  ws.addEventListener('error', rej, { once: true });
});

const send = (method, params = {}) => new Promise(resolve => {
  const mid = ++id;
  pending.set(mid, resolve);
  ws.send(JSON.stringify({ id: mid, method, params }));
});

const cookies = await send('Network.getCookies', { urls: [target, `${target}/v3/market-research`] });
const header = (cookies.result?.cookies || []).map(c => `${c.name}=${c.value}`).join('; ');

if (process.argv.includes('--test')) {
  const r = await send('Runtime.evaluate', {
    expression: `(async () => {
      const body = ${JSON.stringify({
        marketId: 1, page: 1, size: 3, monthName: 'bsr_sales_nearly', selectType: '2', filterSub: false,
        weightUnit: 'g', subCategoryCode: '', subCategoryDesc: '', order: { field: 'total_sales', desc: true },
        sampleCount: 100, sampleNum: '', op: '', topn: 10, newReleaseNum: 6, symbolFlag: '', video: '',
        productTags: [], nodeIdPaths: ['1055398'], nodeIdPath: '1055398', sellerTypes: [], eligibility: [],
        pkgDimensionTypeList: [], sellerNationList: [], minAvgSales: '', maxAvgSales: '', minAvgRevenue: '',
        maxAvgRevenue: '', minAvgBsr: '', maxAvgBsr: '', minAvgPrice: '', maxAvgPrice: '', minAvgWeight: '',
        maxAvgWeight: '', minAvgVolume: '', maxAvgVolume: '', minHeadListingAvgBsr: '', maxHeadListingAvgBsr: '',
        minHeadListingAvgSales: '', maxHeadListingAvgSales: ''
      })};
      const r = await fetch('/v3/api/market-summary/monthly-list', {
        method: 'POST', credentials: 'include',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
        body: JSON.stringify(body)
      });
      const t = await r.text();
      return JSON.stringify({ status: r.status, head: t.slice(0, 300) });
    })()`,
    awaitPromise: true,
    returnByValue: true,
  });
  console.log('TEST:', r.result?.result?.value);
}

fs.writeFileSync('data/_sellersprite_cookie.txt', header, 'utf8');
console.log(`cookie 长度 ${header.length}，已写入 data/_sellersprite_cookie.txt`);
ws.close();
