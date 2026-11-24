import { CDP, sleep, fetchJSON } from '../src/cdp.mjs';

const created = await fetchJSON('http://127.0.0.1:9222/json/new?about:blank', { method: 'PUT' });
await sleep(1200);
const cdp = await CDP.connect(created.webSocketDebuggerUrl);
await cdp.send('Page.enable');
await cdp.send('Runtime.enable');
const errors = [];
cdp.on('Runtime.exceptionThrown', (p) => errors.push((p.exceptionDetails?.exception?.description || p.exceptionDetails?.text || '').slice(0, 180)));
await cdp.send('Page.navigate', { url: 'http://127.0.0.1:8787/?t=' + Date.now() });
await sleep(5000);
await cdp.eval(`document.querySelector('.tabs button[data-page="plan"]')?.click()`);
await sleep(5000);
const state = await cdp.eval(`JSON.stringify({
  tab: !!document.querySelector('.tabs button[data-page="plan"]'),
  page: !!document.querySelector('#page-plan'),
  candidates: document.querySelectorAll('#planResult .pl-card').length,
  planButton: document.querySelector('#planRunAll')?.textContent,
  api: document.querySelector('#planApiState')?.textContent,
  stageNames: [...document.querySelectorAll('#livebar .nm')].map(x=>x.textContent).join(','),
  pageError: (document.querySelector('#planResult')?.innerText || '').includes('加载失败')
})`);
console.log(state);
console.log('js errors:', JSON.stringify(errors.slice(0, 5)));
cdp.close();
try { await fetch('http://127.0.0.1:9222/json/close/' + created.id); } catch {}
process.exit(0);
