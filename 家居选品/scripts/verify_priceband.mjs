// 截图验证竞品分析里的价格带分布
import fs from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';

const CDP = 'http://127.0.0.1:9444';
const created = await (await fetch(`${CDP}/json/new?about:blank`, { method: 'PUT' })).json();
const ws = new WebSocket(created.webSocketDebuggerUrl);
let id = 0;
const pending = new Map();
const errors = [];
ws.addEventListener('message', ev => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Runtime.exceptionThrown') {
    errors.push('EXCEPTION: ' + (m.params.exceptionDetails?.exception?.description || m.params.exceptionDetails?.text || '').slice(0, 200));
  }
});
await new Promise((r, j) => { ws.addEventListener('open', r, { once: true }); ws.addEventListener('error', j, { once: true }); });
const send = (method, params = {}) => new Promise(res => { const i = ++id; pending.set(i, res); ws.send(JSON.stringify({ id: i, method, params })); });
const ev = async expr => (await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true })).result?.result?.value;

await send('Runtime.enable');
await send('Page.enable');
await send('Emulation.setDeviceMetricsOverride', { width: 1400, height: 1200, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: 'http://127.0.0.1:8501/' });
await sleep(8000);

await ev(`openPlanForAsin('B0HGQH3L3L','1055398:1063252:1199122:3732121')`);
let done=false;
for(let i=0;i<50;i++){
  await sleep(5000);
  const p=JSON.parse(await ev(`JSON.stringify({
    title: document.querySelector('#plan h2')?.textContent||null,
    err: document.querySelector('#plan .alert.danger')?.textContent?.slice(0,100)||null
  })`));
  if(p.title||p.err){ done=true; console.log('plan ready after',(i+1)*5+'s'); break; }
  if(i%6===0) console.log('waiting',(i+1)*5+'s',p.loading||'');
}
console.log('PRICE BANDS:', await ev(`JSON.stringify({
  header: [...document.querySelectorAll('#plan div')].find(e=>e.textContent.trim().startsWith('价格带分布'))?.textContent.replace(/\\s+/g,' ').slice(0,50)||null,
  rows: [...document.querySelectorAll('#plan table')].map(t=>t).filter(t=>t.textContent.includes('$')).length,
  bandRows: (()=>{ const hd=[...document.querySelectorAll('#plan div')].find(e=>e.textContent.trim().startsWith('价格带分布')); if(!hd) return null; let tbl=hd.nextElementSibling; return tbl?tbl.textContent.replace(/\\s+/g,' ').slice(0,300):null; })()
})`));
console.log('ERRORS:', errors.length?errors.slice(0,6):'none');

await ev(`(()=>{ const hd=[...document.querySelectorAll('#plan div')].find(e=>e.textContent.trim().startsWith('价格带分布')); if(hd) hd.scrollIntoView({block:'center'}); })()`);
await sleep(1000);
const rect = JSON.parse(await ev(`(function(){ const hd=[...document.querySelectorAll('#plan div')].find(e=>e.textContent.trim().startsWith('价格带分布')); if(!hd) return null; const r=hd.getBoundingClientRect(); return JSON.stringify({x:Math.round(r.x)-20,y:Math.round(r.y+window.scrollY)-10,w:Math.round(r.width)+40,h:Math.min(Math.round(r.height)+220,2000)}); })()`));
console.log('rect',rect);
if(rect){
  const shot=await send('Page.captureScreenshot',{format:'png',clip:{x:rect.x,y:rect.y,width:rect.w,height:rect.h,scale:1},captureBeyondViewport:true});
  fs.writeFileSync('data/_priceband.png',Buffer.from(shot.result.data,'base64'));
  console.log('screenshot saved');
}
ws.close();
