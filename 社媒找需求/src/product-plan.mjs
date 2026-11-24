// 产品运营计划：把搜索趋势里的「非季节性商品」交给本地计划引擎，
// 组装完整运营计划（竞品群落 / 评论归因 / 场景人群 AI / 关键词反查 / 价格分位 /
// 四维需求验证 / AI Listing），再结合这条商品的创新点和 Reddit 原评论，
// 让模型总结「这个品还能怎么改良」。
//
// 以前要走 8501 服务的 /api/plan 接口；现在家居选品项目就在隔壁目录，
// 数据（markets.db、deepdive、ss_reviews、reverse_cache、scenario_ai、listing_ai、
// census_cache）全部直接共用，采集用本项目的卖家精灵 CDP 通道，
// AI 用面板配置的模型。一个外部 HTTP 服务都不依赖。
import fsp from 'node:fs/promises';
import fs from 'node:fs';
import path from 'node:path';
import { ssCdpAlive, ssLoggedIn, openLoginWindow, waitForLogin, isLoginError } from './sellersprite.mjs';
import { collectDeepdive, loadDeepdive, deepdiveBusy } from './deepdive.mjs';
import { buildReviewSummary } from './review-summary.mjs';
import { reverseKeywordAnalyze } from './keyword-reverse.mjs';
import {
  buildFactCard, analyzeScenario, writeListing,
  loadCachedScenario, saveCachedScenario, loadCachedListing, saveCachedListing,
  listingCacheFile, listingOwnCacheFile, readJsonSafe,
} from './scenario-ai.mjs';
import {
  lookupProduct, marketDistribution, marketMetricP50,
  marketDbHealthy, homeDataDir, homeDbPath,
} from './market-db.mjs';
import { findReport } from './paths.mjs';
import { extractJson, salvageTopLevel } from './model-json.mjs';
import { isExcludedProductRecord } from './ai.mjs';

const num = (v) => {
  if (v == null || v === '') return null;
  const n = Number(v);
  return Number.isNaN(n) ? null : n;
};

// 健康检查：能建计划就算健康——本地商品库有数据（种子可从本地兜底），
// 或卖家精灵常驻 Chrome 在线（可以现采）。
export async function planApiHealthy(cfg) {
  if (marketDbHealthy(cfg)) return true;
  return ssCdpAlive();
}

export const planSourceInfo = (cfg) => ({
  db: homeDbPath(cfg),
  dataDir: homeDataDir(cfg),
});

// ---- 卖家精灵登录（本地实现，不再依赖 8501）-----------------------------
// 登录态检查：9333 常驻 Chrome 在线且页面里发轻量请求能返回 JSON。
export async function checkSellerspriteLogin() {
  let cdp = false;
  try { cdp = await ssCdpAlive(); } catch {}
  // 只报告浏览器连接，不在健康轮询里发探测请求；避免轮询本身触发风控。
  return { cdp, logged_in: false, cookie_synced: false, probeSkipped: true };
}

// 弹出卖家精灵登录窗口并切到前台。已登录就不弹（免得开一个空窗口）。
export async function openSellerspriteLogin() {
  const st = await checkSellerspriteLogin();
  if (st.logged_in) {
    return { ok: true, skipped: true, reason: 'already-logged-in', cookie_synced: true };
  }
  const tabId = await openLoginWindow();
  return { ok: true, tab: tabId };
}

// 等用户登录：每 4 秒查一次，最多等 timeoutMs。返回 {logged_in} 或 null。
export async function waitForSellerspriteLogin({ timeoutMs = 10 * 60 * 1000, onTick = () => {} } = {}) {
  const ok = await waitForLogin({
    timeoutMs,
    onTick,
  });
  return ok ? { logged_in: true } : null;
}

// ---- 运营计划组装 ---------------------------------------------------------

// 单飞锁：同一时间只组装一个计划（采集部分本身也有锁），撞车报 busy。
let building = null;

export async function fetchPlan(cfg, ai, chatFn, asin, {
  collect = true, refreshAi = false, withListing = true, onProgress = () => {}, shouldStop = () => false,
} = {}) {
  if (building) {
    const e = new Error('正在生成其它运营计划，请稍后重试');
    e.busy = true;
    e.retryAfter = 30;
    throw e;
  }
  building = (async () => {
    try {
      return await buildPlanPayload(cfg, ai, chatFn, asin, {
        collect, refreshAi, withListing, onProgress, shouldStop,
      });
    } finally {
      building = null;
    }
  })();
  return building;
}

async function buildPlanPayload(cfg, ai, chatFn, asinArg, {
  collect, refreshAi, withListing, onProgress, shouldStop = () => false,
}) {
  const asin = String(asinArg).trim().toUpperCase();
  const dataDir = homeDataDir(cfg);

  // ---- 1) 深挖数据（缓存优先，缺了自动采集）----
  let dd = await loadDeepdive(cfg, asin);
  let collectedNow = false;
  let collectError = null;
  if ((!dd || !(dd.seed || {}).asin) && collect) {
    if (deepdiveBusy()) {
      const e = new Error('深挖采集正在进行别的 ASIN，请稍后重试');
      e.busy = true;
      e.retryAfter = 30;
      throw e;
    }
    onProgress({ message: `采集 ${asin} 的竞品群落与评论（首次 3-10 分钟）` });
    try {
      const result = await collectDeepdive(cfg, asin, {
        withReviews: true,
        onProgress: (p) => onProgress({ message: p.message || '' }),
      });
      if (result.error) collectError = result.error;
      else { dd = result; collectedNow = true; }
    } catch (e) {
      collectError = String(e.message || e);
    }
  }
  const seed = (dd && dd.seed) || {};
  if (!seed.asin) {
    const err = new Error(`无法获取 ${asin} 的数据${collectError ? `：${collectError}` : ''}`);
    err.hint = '采集需要卖家精灵常驻 Chrome（9333）在线并已登录，或该 ASIN 在本地商品库（家居选品已采集的市场）里';
    throw err;
  }

  // ---- 2) 商品：优先本地商品库，新商品用深挖 seed ----
  let product = null;
  let marketMeta = null;
  product = lookupProduct(cfg, asin) || null;
  if (product) marketMeta = product.market_meta || null;
  const productOut = product ? {
    asin,
    title: product.title, brand: product.brand,
    price: num(product.price), rating: num(product.rating),
    review_count: num(product.review_count),
    monthly_sales: num(product.monthly_sales),
    revenue: num(product.revenue), profit_margin_pct: num(product.profit),
    bsr_rank: num(product.bsr_rank),
    available_days: num(product.available_days),
    variations: num(product.variations),
    seller_type: product.seller_type,
    source: 'local_db',
  } : {
    asin,
    title: seed.title, brand: seed.brand,
    price: num(seed.price), rating: num(seed.rating),
    review_count: num(seed.reviews), monthly_sales: num(seed.sales),
    revenue: num(seed.revenue), profit_margin_pct: num(seed.profit),
    bsr_rank: num(seed.bsr), available_days: num(seed.available_days),
    variations: num(seed.variations), seller_type: seed.seller_type,
    source: 'deepdive_seed',
  };

  // ---- 3) 市场与竞品群落 ----
  const community = (dd && dd.community) || [];
  const competitors = community
    .filter((c) => c.asin && c.asin !== asin)
    .sort((a, b) => (num(b.sales) || 0) - (num(a.sales) || 0));
  const st = (dd && dd.stats) || {};
  const marketOut = {
    node_id_path: seed.nodeIdPath ?? null,
    node_label: seed.node_label ?? null,
    node_label_cn: seed.node_label_cn ?? null,
    market_name: product ? product.market_name : null,
    market_locale_path: product ? product.market_locale_path : null,
    area_name: product ? product.area_name : null,
    community_size: st.community_size ?? community.length,
    community_sales: st.community_sales ?? null,
    seed_share_pct: st.seed_share ?? null,
    price_min: st.price_min ?? null,
    price_max: st.price_max ?? null,
    leader: st.leader ?? null,
  };
  const competitorList = competitors.slice(0, 20).map((c) => ({
    asin: c.asin, title: c.title, brand: c.brand,
    price: num(c.price), rating: num(c.rating),
    reviews: num(c.reviews), monthly_sales: num(c.sales),
    available_days: num(c.available_days), fba_fee: num(c.fba),
    image: c.image,
    profit_margin_pct: num(c.profit),
    variant_count: c.variant_count,
  }));

  // ---- 4) 评论：本品 + 有评论数据的同款竞品合并归纳 ----
  onProgress({ message: '归纳本品与同款竞品的评论' });
  let reviewsOut = null;
  try {
    const peers = [];
    for (const c of competitors) {
      const a = String(c.asin || '').toUpperCase();
      if (a && fs.existsSync(path.join(dataDir, 'ss_reviews', `${a}.json`))) peers.push(a);
      if (peers.length >= 6) break;
    }
    const titleHint = productOut.title || '';
    reviewsOut = await buildReviewSummary(cfg, [asin, ...peers], { titleHint });
    if (!reviewsOut || !reviewsOut.total) reviewsOut = reviewsOut || null;
  } catch (e) {
    reviewsOut = { error: String(e.message || e) };
  }

  // ---- 5) 关键词反查（需要卖家精灵登录态；失败不阻断整个计划）----
  onProgress({ message: '反查该 ASIN 的流量关键词' });
  let keywordsOut = null;
  try {
    keywordsOut = await reverseKeywordAnalyze(cfg, asin, { asinTitle: productOut.title || '' });
  } catch (e) {
    keywordsOut = { error: String(e.message || e) };
  }
  const kwNeedsLogin = Boolean(keywordsOut && keywordsOut.error);
  if (keywordsOut?.rate_limited) {
    const err = new Error(keywordsOut.error || '卖家精灵触发风控，已暂停计划。');
    err.rateLimited = true;
    throw err;
  }

  // ---- 6) 场景 / 人群 / 定向（AI，结果缓存）----
  onProgress({ message: '场景与人群 AI 分析' });
  let scenarioOut = null;
  if (!refreshAi) scenarioOut = await loadCachedScenario(cfg, asin);
  if (!scenarioOut) {
    try {
      const card = await buildFactCard(cfg, asin);
      scenarioOut = await analyzeScenario(cfg, ai, chatFn, card);
      scenarioOut.asin = asin;
      scenarioOut.fact_card = card;
      scenarioOut.generated_at = new Date().toISOString();
      // 面板渲染兼容：关键词方向来自 search_terms
      scenarioOut.keyword_directions = (scenarioOut.search_terms || [])
        .map((s) => ({ keyword: s.term, type: s.intent }));
      await saveCachedScenario(cfg, asin, scenarioOut);
    } catch (e) {
      scenarioOut = { error: String(e.message || e) };
    }
  }

  // ---- 7) 定价参考：市场分位优先，缺失时用竞品群落价格分位 ----
  let priceBand = null;
  try {
    if (product && product.market_id) {
      const dist = marketDistribution(cfg, product.market_id);
      const p = dist.price;
      if (p && p.p25 != null) {
        priceBand = { p25: p.p25, p50: p.p50, p75: p.p75, source: 'market_product_stats' };
      }
    }
    if (!priceBand) {
      const prices = community.map((c) => num(c.price)).filter((p) => p != null).sort((a, b) => a - b);
      if (prices.length) {
        const pct = (p) => {
          const k = (prices.length - 1) * p / 100;
          const lo = Math.floor(k);
          const hi = Math.min(lo + 1, prices.length - 1);
          return prices[lo] + (prices[hi] - prices[lo]) * (k - lo);
        };
        priceBand = {
          p25: Math.round(pct(25) * 100) / 100,
          p50: Math.round(pct(50) * 100) / 100,
          p75: Math.round(pct(75) * 100) / 100,
          source: 'community_prices',
        };
      }
    }
  } catch { /* ignore */ }
  const pricingOut = {
    price_band: priceBand,
    list_price: productOut.price,
    suggested_range: null,
  };
  if (priceBand && priceBand.p25 != null) {
    pricingOut.suggested_range = {
      floor: priceBand.p25, median: priceBand.p50, ceiling: priceBand.p75,
      note: '新品建议落在 P25-P50 之间起步，有差异化卖点可上探 P75',
    };
  }
  // 价格带分布（按月销量加权）：竞品落在哪些价格区间、各占多少销量
  if (community.length) {
    const pts = community
      .map((c) => [num(c.price), num(c.sales) || 0])
      .filter(([p]) => p != null && p > 0);
    if (pts.length) {
      const lo = Math.min(...pts.map(([p]) => p));
      const hi = Math.max(...pts.map(([p]) => p));
      const rawW = Math.max((hi - lo) / 4, 1);
      const width = [1, 2, 3, 5, 10, 20, 25, 50, 100].find((x) => x >= rawW) ?? Math.ceil(rawW);
      const start = Math.floor(lo / width) * width;
      const totalS = pts.reduce((n, [, s]) => n + s, 0) || 1;
      const bands = [];
      let a = start;
      while (a < hi) {
        const inB = pts.filter(([p]) => p >= a && p < a + width);
        if (inB.length) {
          const bSales = inB.reduce((n, [, s]) => n + s, 0);
          bands.push({
            range: `$${a}-$${a + width}`,
            count: inB.length,
            sales: Math.round(bSales),
            sales_pct: Math.round((bSales * 100 / totalS)),
          });
        }
        a += width;
      }
      pricingOut.price_bands_weighted = bands;
    }
  }

  // ---- 8) 渠道决策：四维需求验证 + 平台特征 ----
  const unitPrice = productOut.price || (priceBand || {}).p50 || 0;
  const marginPct = productOut.profit_margin_pct;
  let margin = (marginPct && marginPct > 3) ? marginPct / 100 : null;
  let marginNote = null;
  if (margin == null) {
    margin = 0.25;
    marginNote = '本地没有该商品毛利率，按类目常见 25% 估算';
  }
  const titleLower = `${productOut.title || ''} ${marketOut.node_label || ''}`.toLowerCase();
  const feats = {
    standard: /cover|罩|rack|架|organizer|收纳|storage|holder|tool|滤|filter|配件/.test(titleLower),
    visual: /装饰|摆件|花瓶|挂饰|ornament|decor|vase|wreath|art|画|灯|light/.test(titleLower),
    high_price: unitPrice >= 60,
    low_price: unitPrice > 0 && unitPrice < 25,
    bulky: /furniture|家具|sofa|沙发|table|桌|chair|椅|bed|床|mat|垫|cabinet|柜/.test(titleLower),
    seasonal: /圣诞|christmas|halloween|万圣|节日|holiday|party|派对|礼物|gift/.test(titleLower),
  };
  const rev = keywordsOut && !keywordsOut.error ? keywordsOut : null;
  const d1Search = rev ? rev.total_search_sum : null;
  // 社区去重（同品牌 + 同销量 + 同评分数视为一个变体家族）
  const dedup = [];
  const seenFp = new Set();
  for (const c of community) {
    const fp = `${c.brand || ''}|${c.reviews}|${c.variant_count}`;
    if (seenFp.has(fp)) continue;
    seenFp.add(fp);
    dedup.push(c);
  }
  const top20 = [...dedup].sort((a, b) => (num(b.sales) || 0) - (num(a.sales) || 0)).slice(0, 20);
  const top20Sales = top20.reduce((n, c) => n + (num(c.sales) || 0), 0);
  const d2Pass = top20Sales >= 5000;
  const allSales = dedup.reduce((n, c) => n + (num(c.sales) || 0), 0);
  const top3 = [...dedup].sort((a, b) => (num(b.sales) || 0) - (num(a.sales) || 0)).slice(0, 3);
  let cr3Brand = 0;
  if (allSales > 0) {
    const brandSales = {};
    for (const c of dedup) {
      const b = c.brand || '?';
      brandSales[b] = (brandSales[b] || 0) + (num(c.sales) || 0);
    }
    cr3Brand = Object.values(brandSales).sort((a, b) => b - a).slice(0, 3).reduce((n, v) => n + v, 0) * 100 / allSales;
  }
  const withBsr = dedup.filter((c) => num(c.bsr) != null)
    .sort((a, b) => num(a.bsr) - num(b.bsr))
    .slice(0, 100);
  const newInTop = withBsr.filter((c) => (num(c.available_days) ?? 9999) <= 183).length;
  const d3Pass = cr3Brand <= 60 && newInTop >= 3;
  const kwAcos = rev ? rev.kw_acos_data : null;
  let d4Pass = null;
  let okWords = 0;
  if (kwAcos && margin) {
    let rowsOk = 0;
    for (const k of kwAcos) {
      const cvr = (num(k.cvr) || 0) / 100;
      const bid = num(k.bid);
      const acos = (bid && cvr && unitPrice) ? bid / (cvr * unitPrice) : null;
      if (acos != null && acos <= margin * 0.8) rowsOk++;
    }
    okWords = rowsOk;
    d4Pass = rowsOk > 0;
  } else if (margin && unitPrice) {
    d4Pass = null;
  }
  const gates = {
    d1_search_volume: {
      value: d1Search,
      pass: d1Search ? d1Search >= 20000 : null,
      threshold: '月搜索量合计 ≥ 20000（反查全部词加总）',
    },
    d2_market_size: {
      value: Math.round(top20Sales), pass: d2Pass,
      threshold: '同节点 Top20 竞品月销合计 ≥ 5000',
    },
    d3_concentration: {
      cr3_brand_pct: Math.round(cr3Brand * 10) / 10, new_in_bsr_top100: newInTop,
      pass: d3Pass, threshold: '品牌 CR3 ≤ 60% 且 BSR 前 100 里新品 ≥ 3 个',
    },
    d4_ads_cost: {
      investable_words: okWords || null, pass: d4Pass,
      threshold: '存在 ACOS ≤ 毛利率×80% 的可投关键词',
    },
  };
  const passed = Object.values(gates).filter((g) => g.pass === true).length;
  const demandOk = Object.values(gates).every((g) => g.pass === true);
  const demandMarginal = passed >= 2;
  const canDirectSell = Boolean(feats.standard && demandOk);
  const testFirst = !canDirectSell && demandMarginal;
  let mP50Sales = null;
  try {
    if (product && product.market_id) {
      mP50Sales = marketMetricP50(cfg, product.market_id, 'monthly_sales');
    }
  } catch {}
  if (mP50Sales == null && community.length) {
    const salesSorted = community.map((c) => num(c.sales) || 0).sort((a, b) => a - b);
    mP50Sales = salesSorted.length ? salesSorted[Math.floor(salesSorted.length / 2)] : 0;
  }
  const estDaily = (mP50Sales || 0) * 0.05 / 30;
  const testQty = Math.max(20, Math.ceil(estDaily * 30 * 1.2 / 10) * 10);
  const directQty = Math.max(50, Math.ceil(estDaily * 60 * 1.2 / 50) * 50);
  const recommendation = canDirectSell
    ? '平台直接卖（亚马逊）'
    : testFirst
      ? '小批量测试（先测试需求再放大）'
      : '暂不建议进场（四维验证通过不足，需求或竞争结构不支持）';
  const decisionOut = {
    unit_price: unitPrice, margin_ratio: margin, margin_note: marginNote,
    product_features: feats,
    gates, gates_passed: passed,
    recommendation,
    can_direct_sell: canDirectSell, test_first: testFirst,
    test_quantity: testQty, direct_quantity: directQty,
    note: '首批量为按市场 P50 销量 5% 新品份额的估算；第六步手动填 SKU 成本后得到精确利润',
  };

  // ---- 9) AI 写 Listing（标题 + 五点 + 后台搜索词）----
  onProgress({ message: 'AI 写 Listing' });
  let listingOut = null;
  if (withListing) {
    listingOut = await buildListingResult(cfg, ai, chatFn, asin, { refresh: refreshAi });
  }

  return {
    asin,
    generated_at: new Date().toISOString(),
    data_source: {
      product: productOut.source,
      deepdive_fetched_at: dd?.fetched_at ?? null,
      collected_now: collectedNow,
      collect_error: collectError,
      keyword_needs_login: kwNeedsLogin,
    },
    product: productOut,
    market: marketOut,
    competitors: competitorList,
    reviews: reviewsOut,
    keywords: keywordsOut,
    scenario: scenarioOut,
    pricing: pricingOut,
    listing: listingOut,
    decision: decisionOut,
  };
}

// 组装 Listing AI 的 brief 并调用模型；失败返回 {error}（不阻断整个计划）。
// 只生成 AI Listing，不触发 SellerSprite 网络请求；只用共享目录中的本地缓存数据。
export async function generateListingAi(cfg, ai, chatFn, asin, { refresh = false } = {}) {
  return buildListingResult(cfg, ai, chatFn, String(asin).toUpperCase(), { refresh, allowSellerFetch: false });
}

async function buildListingResult(cfg, ai, chatFn, asin, { refresh = false, allowSellerFetch = true } = {}) {
  if (!refresh) {
    const cached = await loadCachedListing(cfg, asin);
    if (cached) return cached;
  }
  try {
    const dd = (await loadDeepdive(cfg, asin)) || {};
    const seed = dd.seed || {};
    const row = lookupProduct(cfg, asin);
    let ownTitle; let ownPrice; let ownRating; let ownReviews; let marketName; let marketLocale;
    if (row) {
      ownTitle = row.title; ownPrice = row.price; ownRating = row.rating;
      ownReviews = row.review_count; marketName = row.market_name; marketLocale = row.market_locale_path;
    } else {
      ownTitle = seed.title; ownPrice = seed.price; ownRating = seed.rating;
      ownReviews = seed.reviews;
      marketName = String(seed.node_label || '').split(':').pop() || null;
      marketLocale = seed.node_label_cn ?? null;
    }
    const compTitles = [];
    for (const c of [...(dd.community || [])].sort((a, b) => (Number(b.sales) || 0) - (Number(a.sales) || 0))) {
      const t = String(c.title || '').trim();
      if (t && c.asin !== asin) {
        compTitles.push({ title: t.slice(0, 200), price: c.price, sales: c.sales });
      }
      if (compTitles.length >= 15) break;
    }
    let ownListing = null;
    const lst = await readJsonSafe(listingOwnCacheFile(cfg, asin));
    if (lst) {
      ownListing = {
        title: String(lst.title || '').slice(0, 250),
        bullets: (lst.bullets || []).slice(0, 7).map((b) => String(b).slice(0, 300)),
      };
    }
    let reviewThemes = null;
    try {
      const dataDir = homeDataDir(cfg);
      const peers = [];
      for (const c of dd.community || []) {
        const a = String(c.asin || '').toUpperCase();
        if (a && a !== asin && fs.existsSync(path.join(dataDir, 'ss_reviews', `${a}.json`))) peers.push(a);
        if (peers.length >= 6) break;
      }
      reviewThemes = await buildReviewSummary(cfg, [asin, ...peers], { titleHint: ownTitle || '' });
    } catch (e) {
      reviewThemes = { error: String(e.message || e) };
    }
    let keywords = null;
    try {
      if (allowSellerFetch) {
        keywords = await reverseKeywordAnalyze(cfg, asin, { asinTitle: ownTitle || '' });
      } else {
        const cacheFile = path.join(homeDataDir(cfg), 'reverse_cache', `${asin}.json`);
        keywords = await readJsonSafe(cacheFile) || { error: '没有本地反查缓存；请在关键词区点击手动反查' };
      }
    } catch (e) {
      keywords = { error: String(e.message || e) };
    }
    const kwCore = keywords && !keywords.error
      ? (keywords.core_keywords || []).slice(0, 10).map((k) => ({
        keyword: k.keyword,
        searches: k.searches ?? k.monthly_search,
      }))
      : [];
    const brief = {
      product: {
        asin, title: ownTitle, price: ownPrice, rating: ownRating,
        review_count: ownReviews, market_name: marketName, market_locale_path: marketLocale,
      },
      competitor_titles: compTitles,
      own_listing_current: ownListing,
      review_themes: {
        neg_rate: reviewThemes && !reviewThemes.error ? reviewThemes.negative_rate : null,
        pains: reviewThemes && !reviewThemes.error ? (reviewThemes.pains || []).slice(0, 5) : [],
        gains: reviewThemes && !reviewThemes.error ? (reviewThemes.gains || []).slice(0, 5) : [],
      },
      keywords: {
        total_search_sum: keywords ? keywords.total_search_sum : null,
        core: kwCore,
      },
    };
    const result = await writeListing(ai, chatFn, brief);
    result.asin = asin;
    result.brief = brief;
    result.generated_at = new Date().toISOString();
    await saveCachedListing(cfg, asin, result);
    return result;
  } catch (e) {
    return { error: String(e.message || e) };
  }
}

// ---- 可创新处分析 ---------------------------------------------------------
// 输入三样东西：这个品的创新点（来自分区分析）、Reddit 原评论、运营计划里的评论归纳。
// 让模型回答「这个品类还有什么没被满足的，做成什么能赢」。

const IMPROVE_PROMPT = `你是资深产品经理兼工业设计师。给你一个正在亚马逊上卖的商品，以及四类证据：

1. **它的创新点**：别人判定这个商品「有创新」的理由（可能为空，说明它只是普通通货）
2. **Reddit 原评论**：真实用户当初为什么提出这条需求、抱怨了什么
3. **运营计划里的评论分析**：亚马逊上这个商品和竞品的差评主题、好评驱动、差评率
4. **AI Listing 的可优化点**（可能为空）：文案专家从「竞品普遍缺什么 + 评论反复抱怨什么」总结的清单

你的任务：**找出这个品还能怎么改良/创新**，给出可执行的方向，不要空话。

要求：
- 只基于给出的证据推理，不要凭空编造市场数据
- 区分「已经有创新」和「还没做到」两类改良点
- 优先级按「用户抱怨频率 × 实现难度」排，抱怨高频但改起来简单的排前面
- 如果是法规/认证/安全限制导致做不了，要明确说出来
- 每个方向都要能落到具体的规格、结构、材质或配件上
- 如果 Listing 可优化点里已经有明确的产品级问题（不是文案问题），优先采纳并给出结构改法

严格输出 JSON，不要 markdown 代码块，不要解释文字：
{
  "verdict": "一句话结论：这个品值不值得做改良版",
  "gaps": [
    {
      "need": "用户没说出口/没被满足的需求（一句话）",
      "evidence": "支撑这个判断的证据：引用评论原文或差评主题",
      "improvement": "具体怎么改：结构/材质/规格/配件",
      "difficulty": "低 | 中 | 高",
      "impact": "低 | 中 | 高",
      "priority": "P0 | P1 | P2"
    }
  ],
  "alreadyGood": ["这个品已经做得好的地方，改良时不要丢掉的"],
  "risks": ["做这个改良版的风险，包括法规、供应链、成本"],
  "nextStep": "下一步最该做的一件具体事"
}`;

function trimPlanForPrompt(plan) {
  // 只取模型需要的字段，避免浪费 token
  const p = plan.product || {};
  const m = plan.market || {};
  const r = plan.reviews || {};
  const d = plan.decision || {};
  return {
    product: {
      title: p.title, price: p.price, rating: p.rating, reviewCount: p.review_count ?? p.reviews,
      monthlySales: p.monthly_sales ?? p.sales, marginPct: p.profit_margin_pct,
    },
    market: { node: m.node_label, salesTotal: m.community_sales_total ?? m.monthly_sales_total, share: m.share_pct },
    reviews: {
      negativeRate: r.negative_rate ?? r.bad_rate,
      negativeThemes: (r.negative_themes || r.bad_themes || []).slice(0, 8),
      positiveThemes: (r.positive_themes || r.good_themes || []).slice(0, 6),
      samples: (r.negative_samples || r.bad_samples || []).slice(0, 5).map((s) => (typeof s === 'string' ? s : s.text || s.content || '')),
    },
    decision: {
      recommendation: d.recommendation, gatesPassed: d.gates_passed,
      gates: d.gates, features: d.product_features,
    },
  };
}

// 模型输出的 JSON 常带未转义字符（引号、换行、制表符）导致解析失败，
// 统一由 model-json.mjs 兜住；主体解析失败时再按顶层字段逐个救回。

export async function analyzeImprovement(ai, chatFn, { product, need, quotes, plan }) {
  const quoteText = (quotes || []).slice(0, 5).map((q) => `- "${q.text || ''}"${q.zh ? `\n  （中文：${q.zh}）` : ''}`).join('\n') || '（无原评论）';
  const nv = product.novelty || {};
  const innovation = nv.innovation || '（无，这个商品被判为普通商品）';
  const trimmed = trimPlanForPrompt(plan);
  const reviewBlock = JSON.stringify(trimmed.reviews, null, 1);

  // Listing 的可优化点：只取产品层面的，文案层面的（比如"标题太长"）对改良分析没用
  const listing = plan.listing && !plan.listing.error ? plan.listing : null;
  const optBlock = listing?.optimizations?.length
    ? listing.optimizations
      .map((o) => `- 【问题】${o.point || ''}\n  依据：${o.source || ''}\n  文案怎么解决：${o.how || ''}`)
      .join('\n')
    : '（无）';
  const currentListing = listing
    ? `\n## 这个商品现在的 Listing（参考，不用改它）
标题：${(listing.titles?.[0]?.title || product.title || '').slice(0, 200)}
${(listing.bullets || []).slice(0, 5).map((b, i) => `${i + 1}. ${b.lead || ''}: ${(b.text || '').slice(0, 160)}`).join('\n')}`
    : '';

  const user = `## 商品
${product.title}
价格：${product.price || '未知'} · 评分：${product.rating || '未知'}
ASIN：${product.asin}

## 这个商品被判定的创新点
${innovation}
${nv.reason ? `判定理由：${nv.reason}` : ''}

## 它来自的 Reddit 需求
${need || '（未知）'}

## 同需求下的 Reddit 原评论
${quoteText}

## 亚马逊评论分析（来自运营计划）
${reviewBlock}

## AI Listing 的可优化点（竞品普遍缺什么 + 评论反复抱怨什么）
${optBlock}

## 运营计划的关键判断
${JSON.stringify(trimmed.decision, null, 1)}
${trimmed.market?.node ? `\n所在节点：${trimmed.market.node}` : ''}${currentListing}`;

  const { content } = await chatFn(ai, [
    { role: 'system', content: IMPROVE_PROMPT },
    { role: 'user', content: user },
  ]);
  const s = String(content || '').trim();
  const fenced = /```(?:json)?\s*([\s\S]*?)```/.exec(s);
  const body = fenced ? fenced[1] : s;
  const start = body.indexOf('{');
  const end = body.lastIndexOf('}');
  if (start < 0 || end <= start) throw new Error('模型没有返回 JSON');
  const raw = body.slice(start, end + 1);
  try {
    return extractJson(raw);
  } catch (e) {
    // 主体解析失败：逐个字段救回来，别把整份分析丢掉
    const salvaged = salvageTopLevel(raw, ['verdict', 'gaps', 'alreadyGood', 'risks', 'nextStep']);
    if (salvaged.gaps?.length || salvaged.verdict || salvaged.nextStep) return salvaged;
    throw e;
  }
}

// ---- 收集要处理的商品 -----------------------------------------------------
// 读取所有趋势报告，找出「非季节性商品」（seasonClass === 'non_seasonal'），
// 并带上它在 amazon 结果里的原评论和创新点。
export async function listPlanCandidates(cfg) {
  const { listKindFiles } = await import('./paths.mjs');
  const trendFiles = listKindFiles(cfg, 'amazon-products', (f) => f.endsWith('.trend.json'));
  const seen = new Set();
  const out = [];

  for (const tf of trendFiles) {
    let rep;
    try { rep = JSON.parse(await fsp.readFile(tf, 'utf8')); } catch { continue; }
    const base = path.basename(tf).replace(/\.trend\.json$/i, '');
    const amazonFile = findReport(cfg, `${base}.amazon.json`, 'amazon-products');
    let amazon = null;
    if (amazonFile) {
      try { amazon = JSON.parse(await fsp.readFile(amazonFile, 'utf8')); } catch {}
    }

    for (const p of rep.products || []) {
      if (p.seasonClass !== 'non_seasonal') continue; // 只要非季节性
      if (!p.asin || seen.has(p.asin)) continue;
      // 已排除品类（衣服/裤子/鞋子/帽子/液体制剂等）不生成运营计划
      if (isExcludedProductRecord(p)) continue;
      seen.add(p.asin);

      // 从 amazon 结果里找这个 ASIN 对应的那条需求，带出原评论和创新点
      let need = '';
      let quotes = [];
      let novelty = null;
      if (amazon) {
        for (const n of amazon.needs || []) {
          const hit = (n.products || []).find((x) => x.asin === p.asin);
          if (!hit) continue;
          need = n.need || '';
          quotes = n.quotes || [];
          novelty = hit.novelty || null;
          break;
        }
      }
      out.push({
        asin: p.asin,
        title: p.title,
        img: p.img,
        href: p.href,
        price: p.price,
        rating: p.rating,
        markets: p.markets || [],
        keywords: (p.keywords || []).slice(0, 8).map((k) => ({
          keyword: k.keyword, keyword_cn: k.keyword_cn, monthly_search: k.monthly_search,
          purchase_rate: k.purchase_rate, trend_yoy: k.trend_yoy,
        })),
        totalMonthlySearch: p.totalMonthlySearch || 0,
        seasonClass: p.seasonClass,
        need,
        quotes,
        novelty,
        sourceDoc: base,
      });
    }
  }
  return out;
}

// 计划存到 amazon-products 下的 <asin>.plan.json
export async function savePlan(cfg, outPathFn, asin, data) {
  const file = await outPathFn(cfg, 'amazon-products', `plan-${asin}.json`);
  await fsp.writeFile(file, JSON.stringify(data, null, 2), 'utf8');
  return file;
}

export async function loadPlan(cfg, asin) {
  const file = findReport(cfg, `plan-${asin}.json`, 'amazon-products');
  if (!file) return null;
  try { return JSON.parse(await fsp.readFile(file, 'utf8')); } catch { return null; }
}

export async function listPlans(cfg, asins) {
  const out = {};
  for (const a of asins) {
    const p = await loadPlan(cfg, a);
    if (p) out[a] = p;
  }
  return out;
}

export async function listSavedPlanRecords(cfg) {
  const { listKindFiles } = await import('./paths.mjs');
  const files = listKindFiles(cfg, 'amazon-products', f => /^plan-[A-Z0-9]{10}\.json$/i.test(f));
  const records = [];
  const seen = new Set();
  for (const f of files) {
    try {
      const rec = JSON.parse(await fsp.readFile(f, 'utf8'));
      const asin = String(rec.asin || '').toUpperCase();
      if (!/^[A-Z0-9]{10}$/.test(asin) || seen.has(asin)) continue;
      if (rec.excluded) continue; // 已按品类排除标记失效的计划不再列出
      seen.add(asin);
      records.push({ asin, generatedAt: rec.generatedAt || '', plan: rec });
    } catch {}
  }
  return records;
}

// 供登录恢复流程使用：把 needsLogin / 登录相关的错误统一暴露
export { isLoginError };
