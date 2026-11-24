// 卖家精灵关键词数据：直接走 CDP，在已登录的卖家精灵页面里发 fetch。
//
// 为什么不用 8501 服务上的 /api/keyword_reverse 和 /api/keyword：
// 那两个接口内部 import playwright，而服务跑的那个 Python 没装 playwright，
// 调用一律 500。卖家精灵本身有个常驻 Chrome（9333）已登录，直接在里面发请求
// 更可靠，也不用去改别的项目的运行环境。
import { CDP, fetchJSON, sleep } from './cdp.mjs';

export const SS_CDP_BASE = process.env.SS_CDP_BASE || 'http://127.0.0.1:9333';
export const SS_ORIGIN = 'https://www.sellersprite.com';

const FETCH_JS = (url, body) => `(async () => {
    try {
        const r = await fetch(${JSON.stringify(url)}, {
            method: 'POST', credentials: 'include',
            headers: {'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest'},
            body: ${JSON.stringify(JSON.stringify(body))},
        });
        const text = await r.text();
        let parsed = null;
        try { parsed = JSON.parse(text); } catch (e) { parsed = {code: 'NON_JSON', raw: text.slice(0, 150)}; }
        return {status: r.status, parsed};
    } catch (e) { return {status: 0, parsed: {code: 'ERR', raw: String(e)}}; }
})()`;

let cached = null;

// 全局卖家精灵请求节流：所有接口共用一个串行队列，请求间隔默认 5 秒。
// 可通过 SS_MIN_REQUEST_INTERVAL_MS 调整；设置得过低会增加触发验证/封禁风险。
const MIN_REQUEST_INTERVAL_MS = Math.max(5000, Number(process.env.SS_MIN_REQUEST_INTERVAL_MS) || 5000);
let requestQueue = Promise.resolve();
let lastRequestAt = 0;
let blockedUntil = 0;
let blockedReason = '';

export function sellerspriteThrottleStatus() {
  return {
    minIntervalMs: MIN_REQUEST_INTERVAL_MS,
    blocked: blockedUntil > Date.now(),
    blockedUntil: blockedUntil || null,
    reason: blockedReason,
  };
}

// 只在用户明确登录后调用，用于解除频控保护；普通轮询/任务不会自动清除此状态。
export function clearSellerspriteThrottle() {
  blockedUntil = 0;
  blockedReason = '';
}

function rateLimitError(detail = '') {
  const e = new Error(`卖家精灵触发频控/验证，已暂停自动请求。${detail ? ` ${detail}` : ''}请稍后在卖家精灵页面完成验证，再点击「我已登录」继续。`);
  e.rateLimited = true;
  e.needsVerification = true;
  return e;
}

function detectRateLimit(parsed, status = 0) {
  const text = `${parsed?.code || ''} ${parsed?.message || ''} ${parsed?.msg || ''} ${parsed?.raw || ''}`;
  return status === 429 || status === 403 || /频繁|过于频繁|too many requests|rate.?limit|verify|verification|captcha|robot check|unusual traffic|访问过于频繁|请验证/i.test(text);
}

async function throttledSend(fn) {
  const task = requestQueue.then(async () => {
    if (blockedUntil > Date.now()) throw rateLimitError(blockedReason);
    const wait = MIN_REQUEST_INTERVAL_MS - (Date.now() - lastRequestAt);
    if (wait > 0) await sleep(wait);
    if (blockedUntil > Date.now()) throw rateLimitError(blockedReason);
    lastRequestAt = Date.now();
    let result;
    try {
      result = await fn();
    } catch (e) {
      const message = String(e?.message || e);
      if (/429|403|too many requests|rate.?limit|频繁|请验证/i.test(message)) {
        blockedReason = message.slice(0, 180);
        blockedUntil = Date.now() + 30 * 60 * 1000;
        throw rateLimitError(blockedReason);
      }
      throw e;
    }
    const parsed = result?.parsed || {};
    if (detectRateLimit(parsed, result?.status)) {
      blockedReason = String(parsed.message || parsed.msg || parsed.raw || parsed.code || `HTTP ${result.status}`).slice(0, 180);
      // 频控不是普通 429：停止后续请求，保持暂停直到用户手动恢复。
      blockedUntil = Date.now() + 30 * 60 * 1000;
      throw rateLimitError(blockedReason);
    }
    return result;
  });
  // 队列失败后仍允许下一个任务检查暂停状态，但不会并发发请求。
  requestQueue = task.catch(() => {});
  return task;
}


export async function ssCdpAlive() {
  try {
    const v = await fetchJSON(`${SS_CDP_BASE}/json/version`);
    return Boolean(v?.webSocketDebuggerUrl);
  } catch {
    return false;
  }
}

// 复用一个停在 sellersprite 的标签页；没有就新开一个。
async function getPage() {
  if (cached && !cached.cdp.closed) return cached;
  const list = await fetchJSON(`${SS_CDP_BASE}/json/list`);
  let tab = list.find((t) => t.type === 'page' && /sellersprite\.com/.test(t.url));
  if (!tab) {
    tab = await fetchJSON(
      `${SS_CDP_BASE}/json/new?${encodeURIComponent(`${SS_ORIGIN}/v3/keyword-reverse`)}`,
      { method: 'PUT' },
    );
    await sleep(4000);
  }
  const cdp = await CDP.connect(tab.webSocketDebuggerUrl);
  await cdp.send('Runtime.enable').catch(() => {});
  cached = { cdp, tab };
  return cached;
}

async function post(pathname, body) {
  return throttledSend(async () => {
    const { cdp } = await getPage();
    const r = await cdp.eval(FETCH_JS(SS_ORIGIN + pathname, body));
    return r || {};
  });
}

// 通用 POST/GET：给 deepdive（商品研究 / 评论）等模块复用同一登录页面发请求。
// 返回 {status, parsed}，parsed 是接口 JSON（NON_JSON = 被跳登录页或返回 HTML）。
export async function ssPost(pathname, body) {
  return throttledSend(async () => {
    const { cdp } = await getPage();
    const r = await cdp.eval(FETCH_JS(SS_ORIGIN + pathname, body));
    return r || {};
  });
}

const GET_JS = (url) => `(async () => {
    try {
        const r = await fetch(${JSON.stringify(url)}, {
            credentials: 'include',
            headers: {'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json, text/plain, */*'},
        });
        const text = await r.text();
        let parsed = null;
        try { parsed = JSON.parse(text); } catch (e) { parsed = {code: 'NON_JSON', raw: text.slice(0, 150)}; }
        return {status: r.status, parsed};
    } catch (e) { return {status: 0, parsed: {code: 'ERR', raw: String(e)}}; }
})()`;

export async function ssGet(url) {
  return throttledSend(async () => {
    const { cdp } = await getPage();
    const r = await cdp.eval(GET_JS(url));
    return r || {};
  });
}

// 接口层登录态判定：被跳登录页（NON_JSON）或明确的会话失效 code，都算登录失效。
// 抛出的错误带 needsLogin 标记，流水线的登录恢复流程据此弹窗。
export function assertLoggedIn(parsed, what = '接口') {
  const code = parsed?.code;
  if (code === 'NON_JSON' || code === 'ERR_GLOBAL_SESSION_EXPIRED' || code === 'ERR_LOGIN_REQUIRED') {
    const e = new Error(`卖家精灵未登录或会话已失效（${what} 返回 ${code}）`);
    e.needsLogin = true;
    throw e;
  }
}

// ---- 登录态 ---------------------------------------------------------------
// 卖家精灵的登录 cookie 是会话级的，浏览器进程一关就没了。接口返回
// NON_JSON（被跳登录页）或明确的未登录 code 时，就认为登录态失效。

export function isLoginError(err) {
  const msg = String(err?.message || err || '');
  return /未登录|登录态|登录.*失效|NON_JSON|MissingSession|Unauthorized|401/i.test(msg);
}

// 检查登录态：在卖家精灵页面里发一个轻量请求，看返回是不是 JSON。
export async function ssLoggedIn() {
  try {
    const r = await post('/v3/api/keyword-miner', {
      keyword: 'test', market: 1, pageNum: 1, pageSize: 1,
      historyDate: '', orderBy: 21, desc: true,
      filterRootWord: 0, matchType: 0, amazonChoice: false, keywordBidMatchType: 'exact',
    });
    const parsed = r.parsed || {};
    return parsed.code === 'OK' || parsed.code === 'FAIL' || Boolean(parsed.data);
  } catch {
    return false;
  }
}

// 弹出一个卖家精灵登录页并切到前台，让用户直接在里面登录。
// 返回该标签页 id，方便后续轮询登录是否完成。
export async function openLoginWindow() {
  const url = `${SS_ORIGIN}/v3/keyword-miner`;
  let tab;
  try {
    tab = await fetchJSON(`${SS_CDP_BASE}/json/new?${encodeURIComponent(url)}`, { method: 'PUT' });
  } catch {
    // 老版本 Chrome 的 /json/new 只接受 GET
    tab = await fetchJSON(`${SS_CDP_BASE}/json/new?${encodeURIComponent(url)}`);
  }
  await sleep(2500);
  // 把窗口切到前台，否则用户看不到登录页
  try {
    const cdp = await CDP.connect(tab.webSocketDebuggerUrl);
    await cdp.send('Page.enable');
    await cdp.send('Page.bringToFront');
    cdp.close();
  } catch {}
  // 让接下来所有请求都落在这个标签页上
  cached = null;
  return tab.id;
}

// 等用户登录：每 4 秒查一次，最多等 timeoutMs。
export async function waitForLogin({ timeoutMs = 10 * 60 * 1000, onTick = () => {} } = {}) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    await sleep(4000);
    if (await ssLoggedIn()) {
      cached = null; // 重新取页面，让请求走新标签页
      return true;
    }
    onTick(Math.ceil((deadline - Date.now()) / 1000));
  }
  return false;
}

// ---- 关键词反查 -----------------------------------------------------------

export async function reverseKeywords(asin) {
  const body = {
    asin: String(asin).toUpperCase(), limit: 200, skip: 0, month: '', badges: [],
    conversionKeywordTypes: [], trafficKeywordTypes: [],
    order: 12, desc: true, exactly: false, ac: false,
    keywordBidMatchType: 'exact', filterDeletedKeywords: false,
  };
  const r = await post('/v3/api/relation/reversing?market=COM', body);
  const parsed = r.parsed || {};
  if (parsed.code !== 'OK') {
    throw new Error(parsed.code === 'NON_JSON'
      ? `未登录或页面已失效（${String(parsed.raw || '').slice(0, 60)}）`
      : String(parsed.message || parsed.code || '反查失败'));
  }
  const items = parsed.data?.items || parsed.data?.list || [];
  const rows = [];
  for (const it of items) {
    const kw = it.keywords || it.keyword || it.kw || '';
    const vol = it.searches ?? it.searchVolume ?? it.monthSearch;
    if (!kw || vol == null) continue;
    rows.push({
      keyword: kw,
      keyword_cn: it.keywordCn || '',
      searches: vol,
      purchases: it.purchases ?? null,
      traffic_pct: it.trafficPercentage ?? it.trafficPct ?? null,
      conversion_pct: it.conversionShareRate ?? null,
      bid: it.bid ?? null,
    });
  }
  rows.sort((a, b) => (b.searches || 0) - (a.searches || 0));
  return {
    asin: String(asin).toUpperCase(),
    keyword_count: rows.length,
    core_keywords: rows.filter((x) => (x.searches || 0) >= 5000).slice(0, 10),
    all_keywords: rows.slice(0, 100),
  };
}

// ---- 单词查量 -------------------------------------------------------------

// 按日历月聚合算季节性（口径同 D:\家居选品\keyword_volume.py，避免单月毛刺放大倍数）
function seasonStats(trends) {
  const byMonth = {};
  for (const t of trends || []) {
    const m = String(t.month || '').slice(4);
    const v = t.search;
    if (m.length === 2 && /^\d+$/.test(m) && v) (byMonth[m] ||= []).push(v);
  }
  const months = Object.keys(byMonth);
  if (months.length < 8) {
    return { seasonality: null, season_strength: 'unknown', peak_month_label: '数据不足', month_index: [], peak_months: [], trough_months: [], peak_month: null };
  }
  const avg = {};
  for (const m of months) avg[m] = byMonth[m].reduce((a, b) => a + b, 0) / byMonth[m].length;
  const overall = months.reduce((n, m) => n + avg[m], 0) / months.length;
  const hi = Math.max(...months.map((m) => avg[m]));
  const lo = Math.min(...months.map((m) => avg[m]).filter((v) => v > 0));
  const seasonality = lo > 0 ? Math.round((hi / lo) * 10) / 10 : null;
  const peakMonths = months.filter((m) => avg[m] / overall >= 1.3).sort();
  const troughMonths = months.filter((m) => avg[m] / overall <= 0.6).sort();
  const strength = seasonality == null ? 'unknown' : seasonality >= 5 ? 'strong' : seasonality >= 2 ? 'medium' : 'flat';
  return {
    seasonality,
    season_strength: strength,
    peak_month: months.sort((a, b) => avg[b] - avg[a])[0] || null,
    peak_month_label: peakMonths.length ? peakMonths.map((m) => `${Number(m)}月`).join('、') : '',
    peak_months: peakMonths,
    trough_months: troughMonths,
    month_index: [...months].sort().map((m) => ({ month: m, index: Math.round((avg[m] / overall) * 100) / 100, avg_search: Math.round(avg[m]) })),
    months_covered: months.length,
  };
}

export async function keywordVolume(keyword) {
  const body = {
    keyword, market: 1, pageNum: 1, pageSize: 20,
    historyDate: '', orderBy: 21, desc: true,
    filterRootWord: 0, matchType: 0,
    amazonChoice: false, keywordBidMatchType: 'exact',
  };
  const r = await post('/v3/api/keyword-miner', body);
  const parsed = r.parsed || {};
  if (parsed.code !== 'OK') {
    throw new Error(parsed.code === 'NON_JSON'
      ? `未登录或页面已失效（${String(parsed.raw || '').slice(0, 60)}）`
      : String(parsed.message || parsed.code || '查量失败'));
  }
  const items = parsed.data?.items || [];
  const exact = items.find((it) => String(it.keyword || '').toLowerCase() === String(keyword).toLowerCase());
  const main = exact || items[0] || {};
  const trends = (main.trends || []).map((t) => ({ month: t.month, search: t.search })).slice(-24);
  const season = seasonStats(trends);

  const recent = trends.slice(-12).map((t) => t.search || 0);
  const prev = trends.slice(-24, -12).map((t) => t.search || 0);
  const avgRecent = recent.length ? recent.reduce((a, b) => a + b, 0) / recent.length : 0;
  const avgPrev = prev.length ? prev.reduce((a, b) => a + b, 0) / prev.length : 0;
  const yoy = avgPrev > 0 ? Math.round(((avgRecent - avgPrev) / avgPrev) * 1000) / 10 : null;

  return {
    keyword: main.keyword || keyword,
    keyword_cn: main.keywordCn || '',
    monthly_search: main.searches ?? null,
    monthly_purchase: main.purchases ?? null,
    purchase_rate: main.purchaseRate ?? null,
    products: main.products ?? null,
    supply_demand_ratio: main.supplyDemandRatio ?? null,
    bid: main.bid ?? null,
    trend_yoy: yoy,
    trend_direction: yoy == null ? 'unknown' : yoy > 15 ? 'up' : yoy < -15 ? 'down' : 'flat',
    ...season,
    trends,
  };
}
