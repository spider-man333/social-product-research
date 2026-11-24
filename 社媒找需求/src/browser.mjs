import fs from 'node:fs';
import { spawn } from 'node:child_process';
import { sleep, fetchJSON } from './cdp.mjs';
import { log } from './config.mjs';

// The profile directory is created ONCE by start-reddit-cdp.ps1 (login lives
// there). Every task only reuses it — we never delete or recreate it, so the
// Reddit session survives.

export async function isDebugPortUp(cfg) {
  try {
    const v = await fetchJSON(`${cfg.baseUrl}/json/version`, { signal: AbortSignal.timeout(2500) });
    return v;
  } catch {
    return null;
  }
}

function profileIsInitialized(cfg) {
  try {
    const profilePath = `${cfg.profileName}`;
    return fs.existsSync(`${cfg.profileDir}/${profilePath}/Network/Cookies`);
  } catch {
    return false;
  }
}

export async function ensureBrowser(cfg, { headless = false } = {}) {
  const up = await isDebugPortUp(cfg);
  if (up) {
    log('复用已开启调试端口的 Chrome。');
    return { launched: false, version: up };
  }

  if (!fs.existsSync(cfg.profileDir)) {
    // Do not create the directory here: an empty dir would make the next run
    // take the "exists but no cookies" branch and give a misleading message.
    throw new Error(
      `配置目录 ${cfg.profileDir} 不存在，里面还没有登录状态。\n` +
      `请先运行一次 start-reddit-cdp.ps1 建立配置并登录 Reddit，之后每次任务都会复用这份配置。`
    );
  }
  if (!profileIsInitialized(cfg)) {
    throw new Error(
      `配置目录 ${cfg.profileDir} 已存在但没有找到登录 cookie（Network/Cookies）。\n` +
      `请确认 profileName（当前 "${cfg.profileName}"）正确，或重新执行登录流程。`
    );
  }

  const args = [
    `--remote-debugging-port=${cfg.port}`,
    `--user-data-dir=${cfg.profileDir}`,
    `--profile-directory=${cfg.profileName}`,
    '--no-first-run',
    '--no-default-browser-check',
    cfg.sourceUrl,
  ];
  if (headless) args.push('--headless=new');

  log(`启动带调试端口的 Chrome（复用配置目录: ${cfg.profileDir}）...`);
  const child = spawn(cfg.chromePath, args, { detached: true, stdio: 'ignore' });
  child.unref();

  for (let i = 0; i < 80; i++) {
    await sleep(400);
    const v = await isDebugPortUp(cfg);
    if (v) {
      log('调试端口已就绪。');
      return { launched: true, version: v };
    }
  }
  throw new Error('启动后调试端口仍不可用。Chrome 可能拒绝了调试参数，请检查是否使用了默认用户目录。');
}

export async function listPages(cfg) {
  return fetchJSON(`${cfg.baseUrl}/json/list`);
}

// Tabs owned by a running stage. Stages share one Chrome, so cleanup must
// never close a tab another stage is mid-way through using.
const OWNED = new Map(); // tabId -> { stage, since }

export function claimTab(tabId, stage) {
  OWNED.set(tabId, { stage, since: Date.now() });
}
export function releaseTab(tabId) {
  OWNED.delete(tabId);
}
export function ownedTabIds() {
  return new Set(OWNED.keys());
}

// Close tabs that are stuck mid-navigation (chrome-error, about:blank, or a
// hung reddit tab), so the next stage gets a clean target. Returns count closed.
// Tabs claimed by a live stage are skipped — closing one would break that stage.
export async function cleanupBadTabs(cfg) {
  const pages = await listPages(cfg).catch(() => []);
  const claimed = ownedTabIds();
  let closed = 0;
  for (const p of pages.filter((x) => x.type === 'page')) {
    if (claimed.has(p.id)) continue;
    const bad = /^chrome-error:/.test(p.url) || p.url === 'about:blank' || !/^https?:/.test(p.url);
    if (!bad) continue;
    try {
      await fetchJSON(`${cfg.baseUrl}/json/close/${p.id}`);
      closed++;
    } catch {
      // tab may already be gone or hung; try opening a fresh one below
    }
  }
  return closed;
}

// Guarantee a responsive reddit tab exists; returns the tab or throws.
// Prefers a tab this stage already owns, then an unclaimed one.
export async function ensureHealthyTab(cfg, stage = 'collect') {
  const pages = await listPages(cfg);
  const claimed = ownedTabIds();
  const mine = pages.find((p) => claimed.has(p.id) && OWNED.get(p.id)?.stage === stage && /reddit\.com/.test(p.url));
  const free = pages.find((p) => !claimed.has(p.id) && p.type === 'page' && /reddit\.com/.test(p.url));
  const candidates = [mine, free].filter(Boolean);

  for (const tab of candidates) {
    const { CDP } = await import('./cdp.mjs');
    try {
      const cdp = await withTimeout(CDP.connect(tab.webSocketDebuggerUrl), 8000, 'healthy-tab connect');
      const ok = await withTimeout(cdp.eval(`document.readyState === 'complete'`), 8000, 'healthy-tab ready');
      cdp.close();
      if (ok) { claimTab(tab.id, stage); return tab; }
    } catch {
      try { await fetchJSON(`${cfg.baseUrl}/json/close/${tab.id}`); } catch {}
    }
  }
  // no usable tab: open one and claim it
  const fresh = await fetchJSON(`${cfg.baseUrl}/json/new?${encodeURIComponent(cfg.sourceUrl)}`, { method: 'PUT' })
    .catch(() => fetchJSON(`${cfg.baseUrl}/json/new?${encodeURIComponent(cfg.sourceUrl)}`));
  claimTab(fresh.id, stage);
  return fresh;
}
function withTimeout(promise, ms, label) {
  let timer;
  return Promise.race([
    promise,
    new Promise((_, rej) => { timer = setTimeout(() => rej(new Error(`${label} timeout ${ms}ms`)), ms); }),
  ]).finally(() => clearTimeout(timer));
}

export async function checkLogin(cfg) {
  const pages = await listPages(cfg);
  const reddit = pages.find((p) => p.type === 'page' && /reddit\.com/.test(p.url));
  if (!reddit) return { loggedIn: false, reason: 'no reddit tab open' };
  const { CDP } = await import('./cdp.mjs');

  let cdp;
  try {
    cdp = await withTimeout(CDP.connect(reddit.webSocketDebuggerUrl), 10000, 'checkLogin connect');
    const r = await withTimeout(cdp.eval(`fetch('/api/me.json',{credentials:'include',cache:'no-store'}).then(async r=>{
      if(r.status!==200) return {ok:false,status:r.status};
      const j=await r.json(); let name=null;
      try { name = JSON.parse(atob(j.data)).name; } catch {}
      return {ok:true,name};
    })`), 20000, 'checkLogin eval');
    return { loggedIn: !!r?.ok, name: r?.name || null, raw: r };
  } catch (e) {
    // a hung tab is not a login verdict — report it so callers can react
    return { loggedIn: false, reason: String(e.message || e) };
  } finally {
    try { cdp?.close(); } catch {}
  }
}
