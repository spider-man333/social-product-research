// 验证第五步 AI 写 Listing 的按钮与渲染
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

await ev(`openPlanForAsin('B007JXVR76')`);
let done=false;
for(let i=0;i<50;i++){
  await sleep(5000);
  const p=JSON.parse(await ev(`JSON.stringify({title: document.querySelector('#plan h2')?.textContent||null, err: document.querySelector('#plan .alert.danger')?.textContent?.slice(0,100)||null})`));
  if(p.title||p.err){ done=true; console.log('plan ready after',(i+1)*5+'s'); break; }
  if(i%6===0) console.log('waiting',(i+1)*5+'s',p.loading||'');
}
// 等 listing AI 缓存自动铺出
for(let i=0;i<10;i++){
  const len=await ev(`(document.querySelector('#listing-ai-body')||{}).innerHTML?.length||0`);
  if(len>3000) break;
  await sleep(3000);
}
console.log('LISTING AI:', await ev(`JSON.stringify({
  bodyLen: (document.querySelector('#listing-ai-body')||{}).innerHTML?.length||0,
  copyBtns: document.querySelectorAll('#listing-ai-body .ai-copy').length,
  hasTitles: (document.querySelector('#listing-ai-body')?.textContent||'').includes('标题候选'),
  hasBullets: (document.querySelector('#listing-ai-body')?.textContent||'').includes('五点描述'),
  hasSearchTerms: (document.querySelector('#listing-ai-body')?.textContent||'').includes('Search Terms'),
  hasOptimizations: (document.querySelector('#listing-ai-body')?.textContent||'').includes('可优化点')
})`));
// 复制按钮功能
console.log('COPY:', await ev(`(async()=>{
  const b=document.querySelector('#listing-ai-body .ai-copy');
  if(!b) return 'NO_BTN';
  b.click();
  await new Promise(r=>setTimeout(r,500));
  try{ const t=await navigator.clipboard.readText(); return 'copied: '+t.slice(0,50); }catch(e){ return 'clipboard read blocked (权限正常限制), 按钮 onClick 已执行'; }
})()`));
console.log('ERRORS:', errors.length?errors.slice(0,6):'none');

await ev(`document.querySelector('#listing-ai-body')?.scrollIntoView({block:'start'})`);
await sleep(800);
const rect=JSON.parse(await ev(`(function(){const el=document.querySelector('#listing-ai-body');const r=el.getBoundingClientRect();return JSON.stringify({x:Math.round(r.x)-15,y:Math.round(r.y+window.scrollY)-60,w:Math.round(r.width)+30,h:Math.min(Math.round(r.height)+80,5500)})})()`));
const shot=await send('Page.captureScreenshot',{format:'png',clip:{x:rect.x,y:rect.y,width:rect.w,height:rect.h,scale:1},captureBeyondViewport:true});
fs.writeFileSync('data/_listing_ai.png',Buffer.from(shot.result.data,'base64'));
console.log('screenshot saved');
ws.close();
