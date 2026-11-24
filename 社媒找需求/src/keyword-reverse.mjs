// ASIN 反查全部流量词 + 分析：汇总搜索量、筛选核心词/广告词/长尾词、算每个词的 ACOS。
// 「家居选品/keyword_reverse.py」的 Node 移植版：抓取走本项目已有的卖家精灵 CDP
// 通道（sellersprite.mjs），分析逻辑与缓存位置（data/reverse_cache）都与 Python 版一致。
import fsp from 'node:fs/promises';
import fs from 'node:fs';
import path from 'node:path';
import { ssPost, assertLoggedIn } from './sellersprite.mjs';
import { homeDataDir } from './market-db.mjs';

const REVERSING_URL = '/v3/api/relation/reversing?market=COM';
const CACHE_MAX_AGE_MS = 24 * 3600 * 1000;

function cachePath(cfg, asin) {
  return path.join(homeDataDir(cfg), 'reverse_cache', `${String(asin).toUpperCase()}.json`);
}

async function fetchRaw(cfg, asin, limit = 200) {
  const body = {
    asin: asin.toUpperCase(), limit, skip: 0, month: '', badges: [],
    conversionKeywordTypes: [], trafficKeywordTypes: [],
    order: 12, desc: true, exactly: false, ac: false,
    keywordBidMatchType: 'exact', filterDeletedKeywords: false,
  };
  let r;
  try {
    r = await ssPost(REVERSING_URL, body);
  } catch (e) {
    // 9333 没开或页面不可用：当成「暂时取不到」而不是致命错误，
    // 运营计划里关键词块降级，其余板块照常出。
    const err = new Error(`卖家精灵浏览器未连接（${String(e.message || e).slice(0, 60)}）`);
    err.needsBrowser = true;
    throw err;
  }
  const parsed = r?.parsed || {};
  assertLoggedIn(parsed, '关键词反查接口');
  if (parsed.code !== 'OK') {
    return { error: parsed.code || '接口失败', message: parsed.message || JSON.stringify(parsed).slice(0, 120) };
  }
  return parsed.data || {};
}

const KW_STOP = new Set(('for with and the a an of to in on by set pack cover covers large small heavy duty ' +
  'waterproof outdoor outside inside universal inch inches black grey white beige brown').split(' '));

// 把 ac/a/c/airconditioner 统一成 air conditioner（空调罩类目的种子词归一）
function normAcText(text) {
  let t = String(text || '').toLowerCase();
  t = t.replace(/\ba\s*\/\s*c\b/g, 'air conditioner');
  t = t.replace(/\bairconditioner\b/g, 'air conditioner');
  t = t.replace(/\bhvac\b/g, 'air conditioner');
  t = t.replace(/(?<![a-z])ac(?![a-z])/g, 'air conditioner');
  return t;
}

// 单复数归一：travel pillows → travel pillow
function singular(w) {
  if (w.length <= 4) return w;
  if (w.endsWith('ies') && w.length > 5) return w.slice(0, -3) + 'y';
  if (/(?:ches|shes|sses|xes|zes)$/.test(w)) return w.slice(0, -2);
  if (w.endsWith('ss')) return w;
  if (w.endsWith('s')) return w.slice(0, -1);
  return w;
}

function bigrams(text) {
  const ws = (normAcText(text).match(/[a-z]{3,}/g) || []).filter((w) => !KW_STOP.has(w)).map(singular);
  const out = new Set();
  for (let i = 0; i < ws.length - 1; i++) out.add(`${ws[i]} ${ws[i + 1]}`);
  return out;
}

// 按品类核心词过滤掉无关关键词：关键词与种子标题的二元组有交集才算同品类。
function filterRelevant(rows, asinTitle) {
  if (!asinTitle) return { kept: rows, dropped: [] };
  const titleLower = String(asinTitle).toLowerCase();
  const isAc = ['air conditioner', 'airconditioner', 'ac ', 'hvac'].some((t) => titleLower.includes(t));
  const seedBg = bigrams(asinTitle);
  if (!seedBg.size && !isAc) return { kept: rows, dropped: [] };
  const kept = [];
  const dropped = [];
  for (const r of rows) {
    const kw = r.keyword || '';
    const kwNorm = normAcText(kw);
    const kwBg = bigrams(kw);
    // 规则1：二元组有交集
    let shared = false;
    for (const bg of kwBg) {
      if (seedBg.has(bg)) { shared = true; break; }
    }
    if (shared) { kept.push(r); continue; }
    // 规则2：空调类关键词，含 air conditioner 且含 cover
    if (isAc && kwNorm.includes('air conditioner') && /covers?/.test(kwNorm)) { kept.push(r); continue; }
    dropped.push(r);
  }
  return { kept, dropped };
}

function median(arr) {
  if (!arr.length) return 0;
  const s = [...arr].sort((a, b) => a - b);
  const mid = Math.floor(s.length / 2);
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
}

function analyze(rawData, asin, asinTitle = '') {
  const items = rawData.items || rawData.list || [];
  if (!items.length) return { error: '接口返回 0 个关键词', asin };

  const g = (it, ...keys) => {
    for (const k of keys) {
      if (it[k] != null && it[k] !== '') return it[k];
    }
    return null;
  };
  const rows = [];
  for (const it of items) {
    const vol = g(it, 'searches', 'searchVolume', 'monthSearch');
    if (vol == null) continue;
    const rankPos = it.rankPosition || {};
    const adPos = it.adPosition || {};
    rows.push({
      keyword: g(it, 'keywords', 'keyword', 'kw') ?? '',
      keyword_cn: g(it, 'keywordCn') ?? '',
      searches: vol,
      purchases: g(it, 'purchases', 'purchaseCount'),
      clicks: g(it, 'clicks', 'clickCount'),
      impressions: g(it, 'impressions'),
      purchase_rate: g(it, 'purchaseRate', 'buyRate'),
      traffic_pct: g(it, 'trafficPercentage', 'trafficPct'),
      conversion_pct: g(it, 'conversionShareRate', 'conversionPct'),
      natural_rank: rankPos && typeof rankPos === 'object' ? rankPos.position : null,
      ad_rank: adPos && typeof adPos === 'object' ? adPos.position : null,
      natural_ratio: g(it, 'naturalRatio'),
      ad_ratio: g(it, 'adRatio'),
      title_density: g(it, 'titleDensityExact', 'titleDensity'),
      cpr: g(it, 'cprExact', 'spr'),
      products: g(it, 'products', 'productCount'),
      bid: g(it, 'bid', 'suggestBid'),
      bid_max: g(it, 'bidMax'),
      bid_min: g(it, 'bidMin'),
      growth: g(it, 'searchesGrowth', 'yearlyGrowthRate'),
      positions: g(it, 'position') ?? '',
      badges: g(it, 'badges') ?? [],
    });
  }
  if (!rows.length) return { error: '关键词列表为空', asin };

  // 过滤掉无关品类（如空调罩 ASIN 带出的 patio furniture covers）
  let dropped = [];
  let filtered = rows;
  if (asinTitle) ({ kept: filtered, dropped } = filterRelevant(rows, asinTitle));

  const totalSearch = filtered.reduce((n, r) => n + (r.searches || 0), 0);
  // 用「流量占比」归一化估算真实总曝光，没有就用加总
  const withTraffic = filtered.filter((r) => r.traffic_pct);
  const estTotal = withTraffic.length
    ? withTraffic.reduce((n, r) => n + r.searches, 0)
    : totalSearch;

  filtered.sort((a, b) => (b.searches || 0) - (a.searches || 0));

  // 每个关键词的独立 ACOS（clicks/purchases 是类目级数据，点击 < 50 的词样本太小不可靠）
  const kwAcos = [];
  for (const r of filtered) {
    const bid = r.bid;
    const clicks = r.clicks;
    const purchases = r.purchases;
    if (!bid || !clicks || !purchases) continue;
    if (clicks < 50) continue;
    const cvr = purchases / clicks;
    kwAcos.push({
      ...r,
      cvr: Math.round(cvr * 10000) / 100,
      ctr: r.searches ? Math.round((clicks / r.searches) * 1000) / 10 : null,
    });
  }
  kwAcos.sort((a, b) => (b.cvr || 0) - (a.cvr || 0));

  const core = filtered.filter((r) => (r.searches || 0) >= 5000).slice(0, 10);
  const adWords = filtered
    .filter((r) => r.ad_rank || (r.bid && r.bid > 0))
    .sort((a, b) => ((b.searches || 0) * (b.conversion_pct || 0.01)) - ((a.searches || 0) * (a.conversion_pct || 0.01)))
    .slice(0, 15);
  const longTail = filtered.filter((r) => (r.searches || 0) >= 500 && (r.searches || 0) < 5000).slice(0, 15);

  const searchesList = filtered.map((r) => r.searches).filter(Boolean);
  const bids = filtered.map((r) => r.bid).filter(Boolean);
  const round2 = (v) => Math.round(v * 100) / 100;

  return {
    asin,
    asin_title: asinTitle,
    keyword_count: filtered.length,
    dropped_count: dropped.length,
    dropped_keywords: dropped.slice(0, 10).map((r) => ({ keyword: r.keyword, searches: r.searches })),
    total_search_sum: totalSearch,
    est_total_search: estTotal,
    median_search: Math.round(median(searchesList)),
    avg_bid: bids.length ? round2(bids.reduce((a, b) => a + b, 0) / bids.length) : null,
    bid_min: bids.length ? Math.min(...bids) : null,
    bid_max: bids.length ? Math.max(...bids) : null,
    core_keywords: core,
    ad_keywords: adWords,
    long_tail: longTail,
    kw_acos_data: kwAcos.slice(0, 60),
    all_keywords: filtered.slice(0, 100),
  };
}

// 对外入口：带 24h 缓存。needsLogin 标记登录失效，上层据此走登录恢复流程。
export async function reverseKeywordAnalyze(cfg, asin, { asinTitle = '', refresh = false } = {}) {
  const file = cachePath(cfg, asin);
  if (!refresh && fs.existsSync(file)) {
    try {
      const st = await fsp.stat(file);
      if (Date.now() - st.mtimeMs < CACHE_MAX_AGE_MS) {
        return JSON.parse(await fsp.readFile(file, 'utf8'));
      }
    } catch {}
  }
  let raw;
  try {
    raw = await fetchRaw(cfg, asin);
  } catch (e) {
    // 浏览器没连上 / 登录态失效：返回结构化的失败对象，不抛给调用方
    return {
      asin: String(asin).toUpperCase(),
      error: String(e.message || e),
      needs_login: Boolean(e.needsLogin),
      needs_browser: Boolean(e.needsBrowser),
      rate_limited: Boolean(e.rateLimited || e.needsVerification),
    };
  }
  if (raw.error) {
    return { ...raw, asin: String(asin).toUpperCase(), needs_login: true };
  }
  const result = analyze(raw, String(asin).toUpperCase(), asinTitle);
  if (!result.error) {
    result.fetched_at = new Date().toISOString().slice(0, 19);
    try {
      await fsp.mkdir(path.dirname(file), { recursive: true });
      await fsp.writeFile(file, JSON.stringify(result, null, 1), 'utf8');
    } catch {}
  }
  return result;
}
