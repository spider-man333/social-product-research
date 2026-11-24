// 端到端验证：加载看板 -> 检查市场区切换 -> 切到另一个市场区 -> 校验所有面板重算
import fs from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';

const CDP = 'http://127.0.0.1:9333';
const created = await (await fetch(`${CDP}/json/new?about:blank`, { method: 'PUT' })).json();
const ws = new WebSocket(created.webSocketDebuggerUrl);
let id = 0;
const pending = new Map();
const errors = [];
ws.addEventListener('message', ev => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Runtime.exceptionThrown') errors.push('EXCEPTION: ' + (m.params.exceptionDetails?.exception?.description || m.params.exceptionDetails?.text));
});
await new Promise((r, j) => { ws.addEventListener('open', r, { once: true }); ws.addEventListener('error', j, { once: true }); });
const send = (method, params = {}) => new Promise(res => { const i = ++id; pending.set(i, res); ws.send(JSON.stringify({ id: i, method, params })); });
const evaluate = async expr => {
  const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
  return r.result?.result?.value;
};

await send('Runtime.enable');
await send('Page.enable');
await send('Emulation.setDeviceMetricsOverride', { width: 1400, height: 2400, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: 'http://127.0.0.1:8501/' });
await sleep(9000);

const snap = () => `JSON.stringify({
  status: document.querySelector('#status')?.textContent,
  chips: [...document.querySelectorAll('#area-chips button[data-area]')].map(b=>b.dataset.area),
  activeChip: document.querySelector('#area-chips button[data-area][data-active="1"]')?.dataset.area,
  tableRows: document.querySelectorAll('#areatable tr[data-area]').length,
  statTitle: document.querySelector('#statistics h2')?.textContent,
  statRows: document.querySelectorAll('#statistics tbody tr').length,
  rulesCount: [...document.querySelectorAll('#rules tbody tr')].map(tr=>tr.children[3]?.textContent.trim()),
  dots: document.querySelectorAll('#scatter .sc-pt').length,
  scatterTitle: document.querySelector('#scatter h2')?.textContent,
  criticTitle: document.querySelector('#critic h2')?.textContent,
  overview: [...document.querySelectorAll('#overview .summary-value')].map(e=>e.textContent.trim()),
  screeningTitle: document.querySelector('#screening h2')?.textContent,
  screenedRows: document.querySelectorAll('#screening tbody tr').length
})`;

console.log('--- 初始（默认家居）');
console.log(await evaluate(snap()));

// 切到第二个市场区
console.log('--- 点击第二个市场区 chip');
const switched = await evaluate(`(async()=>{
  const btns=[...document.querySelectorAll('#area-chips button[data-area]')];
  const target=btns.find(b=>b.dataset.area!==state.areaKey);
  if(!target) return 'NO_OTHER_AREA';
  const key=target.dataset.area; target.click();
  await new Promise(r=>setTimeout(r,2500));
  return key;
})()`);
console.log('switched to:', switched);
await sleep(1500);
console.log(await evaluate(snap()));

// 点一行总览表，验证联动
console.log('--- 总览表点击行');
console.log(await evaluate(`(async()=>{
  const tr=document.querySelector('#areatable tr[data-area]');
  if(!tr) return 'NO_ROW';
  const key=tr.dataset.area; tr.click();
  await new Promise(r=>setTimeout(r,2500));
  return 'clicked '+key+' -> now '+state.areaKey;
})()`));
console.log(await evaluate(snap()));
console.log('ERRORS:', errors.length ? errors.slice(0, 8) : 'none');

const shot = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true });
fs.writeFileSync('data/_dash_multi_area.png', Buffer.from(shot.result.data, 'base64'));
console.log('screenshot -> data/_dash_multi_area.png');
ws.close();
