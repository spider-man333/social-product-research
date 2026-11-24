// 用 CDP 打开看板，检查关键面板是否渲染、收集控制台错误，并截图。
import fs from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';

const CDP = 'http://127.0.0.1:9333';
const URL = 'http://127.0.0.1:8501/';

// 新开一个标签页
const created = await (await fetch(`${CDP}/json/new?about:blank`, { method: 'PUT' })).json();
const ws = new WebSocket(created.webSocketDebuggerUrl);
let id = 0;
const pending = new Map();
const errors = [];
ws.addEventListener('message', ev => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') {
    errors.push((m.params.args || []).map(a => a.value ?? a.description ?? '').join(' '));
  }
  if (m.method === 'Runtime.exceptionThrown') {
    errors.push('EXCEPTION: ' + (m.params.exceptionDetails?.exception?.description || m.params.exceptionDetails?.text));
  }
});
await new Promise((r, j) => { ws.addEventListener('open', r, { once: true }); ws.addEventListener('error', j, { once: true }); });
const send = (method, params = {}) => new Promise(res => { const mid = ++id; pending.set(mid, res); ws.send(JSON.stringify({ id: mid, method, params })); });

await send('Runtime.enable');
await send('Page.enable');
await send('Emulation.setDeviceMetricsOverride', { width: 1400, height: 2200, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: URL });
await sleep(6000);

const probe = await send('Runtime.evaluate', {
  expression: `JSON.stringify({
    status: document.querySelector('#status')?.textContent,
    areaChips: document.querySelectorAll('#area-chips button[data-area]').length,
    areaTableRows: document.querySelectorAll('#areatable tr[data-area]').length,
    statRows: document.querySelectorAll('#statistics tbody tr').length,
    screenedRows: document.querySelectorAll('#statistics-screened tbody tr').length,
    scatterDots: document.querySelectorAll('#scatter .sc-pt').length,
    overview: [...document.querySelectorAll('#overview .summary')].map(e=>e.textContent.replace(/\\s+/g,' ').trim()),
    headers: [...document.querySelectorAll('section h2')].map(e=>e.textContent)
  })`,
  returnByValue: true,
});
console.log(probe.result?.result?.value);
console.log('ERRORS:', errors.length ? errors.slice(0, 10) : 'none');

const shot = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true });
fs.writeFileSync('data/_dash_area_check.png', Buffer.from(shot.result.data, 'base64'));
console.log('screenshot -> data/_dash_area_check.png');
ws.close();
