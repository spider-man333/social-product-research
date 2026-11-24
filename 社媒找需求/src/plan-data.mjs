// 运营计划数据层：把家居选品看板运营计划页需要的所有数据聚合成一次响应。
//
// 老看板是前端并发拉十几个 /api/* 端点（family / products/stats / deepdive /
// sku / review_summary / keyword_reverse / region …）。这里在后端一次组装好，
// 前端只渲染。数据全部来自共用目录：markets.db + data/ 下的各种缓存。
//
// 之所以在后端聚合：① 减少请求往返；② 有些块要按「有没有数据」决定回退，
// 放前端会产生大量分支；③ 数据来源路径统一在 market-db.mjs 里维护。
import fsp from 'node:fs/promises';
import fs from 'node:fs';
import path from 'node:path';
import {
  homeDataDir, productLookup, familyRows, marketProductStats, marketProducts,
  productMarketId, marketAsins, marketName, lookupProduct,
} from './market-db.mjs';
import { loadDeepdive } from './deepdive.mjs';
import { buildReviewSummary } from './review-summary.mjs';
import { reverseKeywordAnalyze } from './keyword-reverse.mjs';
import { keywordVolume } from './sellersprite.mjs';

const readJson = async (file, fallback = null) => {
  try {
    return JSON.parse(await fsp.readFile(file, 'utf8'));
  } catch {
    return fallback;
  }
};

// SKU 输入（采购价/尺寸/售价），存 data/sku_inputs.json，键是 ASIN。
export async function getSkuInput(cfg, asin) {
  const file = path.join(homeDataDir(cfg), 'sku_inputs.json');
  const store = (await readJson(file, {})) || {};
  const key = String(asin).toUpperCase();
  const entry = store[key] || null;
  return { asin: key, sku: entry, skus: (entry && entry.skus) || [] };
}

export async function saveSkuInput(cfg, asin, payload) {
  const file = path.join(homeDataDir(cfg), 'sku_inputs.json');
  const store = (await readJson(file, {})) || {};
  store[String(asin).toUpperCase()] = payload;
  await fsp.mkdir(path.dirname(file), { recursive: true });
  await fsp.writeFile(file, JSON.stringify(store, null, 1), 'utf8');
  return { ok: true };
}

// 地域分层（region_tiers.json，由家居选品的 region_data.py 生成）。
export async function getRegionData(cfg) {
  const file = path.join(homeDataDir(cfg), 'region_tiers.json');
  return (await readJson(file)) || { error: '地域数据尚未生成' };
}

// 评论 peers：同一市场里已抓过评论的其它 ASIN。
export function reviewPeers(cfg, asin) {
  const key = String(asin).toUpperCase();
  const marketId = productMarketId(cfg, key);
  const sameMarket = marketId ? marketAsins(cfg, marketId) : new Set();
  const dir = path.join(homeDataDir(cfg), 'ss_reviews');
  const peers = [];
  let files = [];
  try { files = fs.readdirSync(dir).filter((f) => f.toLowerCase().endsWith('.json')); } catch { return { asin: key, asins: [], counts: {} }; }
  for (const f of files.sort()) {
    const stem = f.replace(/\.json$/i, '').toUpperCase();
    if (!stem || stem.endsWith('_LIST') || stem.endsWith('_STAR')) continue;
    if (stem === key) continue;
    // 只收同市场的；拿不到市场信息时退化为不收，宁可少不要错
    if (sameMarket.size && !sameMarket.has(stem)) continue;
    let data;
    try { data = JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8')); } catch { continue; }
    const n = (data.reviews || []).length;
    if (n) peers.push([stem, n]);
  }
  peers.sort((a, b) => b[1] - a[1]);
  return {
    asin: key,
    asins: peers.map(([a]) => a),
    counts: Object.fromEntries(peers),
    same_market_size: sameMarket.size,
  };
}

// 单 ASIN 的评论原始数据（/api/ss_reviews 的等价物）
export async function getSsReviews(cfg, asin) {
  const file = path.join(homeDataDir(cfg), 'ss_reviews', `${String(asin).toUpperCase()}.json`);
  if (!fs.existsSync(file)) return null;
  const data = await readJson(file);
  if (!data) return null;
  const reviews = data.reviews || [];
  const dist = { 5: 0, 4: 0, 3: 0, 2: 0, 1: 0 };
  for (const r of reviews) {
    const s = Math.round(Number(r.star) || 0);
    if (dist[s] != null) dist[s]++;
  }
  return {
    asin: String(asin).toUpperCase(),
    count: reviews.length,
    reviews: reviews.slice(0, 200),
    stats: data.stats || { total: reviews.length, star_dist: { 5: dist[5], 4: dist[4], 3: dist[3], 2: dist[2], 1: dist[1] } },
    fetched_at: data.fetched_at || '',
    source: data.source || '',
  };
}

// Listing（自己抓的亚马逊详情页缓存 data/listing_cache）
export async function getListing(cfg, asin) {
  const file = path.join(homeDataDir(cfg), 'listing_cache', `${String(asin).toUpperCase()}.json`);
  if (!fs.existsSync(file)) return null;
  return await readJson(file);
}

// AI 写 Listing 缓存（data/listing_ai）
export async function getListingAi(cfg, asin) {
  const file = path.join(homeDataDir(cfg), 'listing_ai', `${String(asin).toUpperCase()}.json`);
  if (!fs.existsSync(file)) return null;
  return await readJson(file);
}

// 场景 AI 缓存（data/scenario_ai）
export async function getScenarioAi(cfg, asin) {
  const file = path.join(homeDataDir(cfg), 'scenario_ai', `${String(asin).toUpperCase()}.json`);
  if (!fs.existsSync(file)) return null;
  return await readJson(file);
}

// 单关键词数据（关键词查量缓存 data/keyword_cache/<词>.json）
export async function getKeywordCached(cfg, keyword) {
  const safe = String(keyword || '').replace(/[<>:"/\\|?*]/g, '_').trim();
  const file = path.join(homeDataDir(cfg), 'keyword_cache', `${safe}.json`);
  if (!fs.existsSync(file)) return null;
  return await readJson(file);
}

export async function fetchKeywordData(cfg, keyword) {
  const data = await keywordVolume(keyword);
  const safe = String(keyword || '').replace(/[<>:"/\\|?*]/g, '_').trim();
  const file = path.join(homeDataDir(cfg), 'keyword_cache', `${safe}.json`);
  await fsp.mkdir(path.dirname(file), { recursive: true });
  await fsp.writeFile(file, JSON.stringify(data, null, 1), 'utf8');
  return data;
}

// 竞品广告历史（西柚 CDP 抓的 data/xiyou_cdp / xiyou_ads）
export async function getXiyouAds(cfg) {
  const dir = path.join(homeDataDir(cfg), 'xiyou_cache');
  let files=[]; try { files=fs.readdirSync(dir).filter(f=>/^ad_.*\.json$/i.test(f)); } catch {}
  const items=[];
  for(const f of files){const d=await readJson(path.join(dir,f));if(!d||d.error||!d.asin)continue;
    const kws=d.keywords||[],num=v=>{const n=parseFloat(String(v??'').replace(/,/g,''));return Number.isFinite(n)?n:0;};
    const pct=v=>{const n=parseFloat(String(v??'').replace(/[%,]/g,''));return Number.isFinite(n)?n:0;};
    const tiers={head:0,mid:0,tail:0};
    for(const k of kws){const ws=num(k.weekly_searches),t=ws>=50000?'head':ws>=5000?'mid':'tail';tiers[t]+=pct(k.traffic_share);}
    const total=Object.values(tiers).reduce((a,b)=>a+b,0)||1,sp=num(d.summary?.sp_count);
    items.push({asin:d.asin,zone:d.zone,brand:d.brand,available_days:d.available_days,monthly_sales:d.monthly_sales,sp_count:sp,ad_traffic_score:num(d.summary?.ad_traffic_score),keyword_count:kws.length,kw_incomplete:sp>0&&!kws.length,no_ad_keywords:d.no_ad_keywords===true,tier_mix:kws.length?Object.fromEntries(Object.entries(tiers).map(([k,v])=>[k,Math.round(v*100/total)])):null,all_keywords:kws.slice().sort((a,b)=>pct(b.traffic_share)-pct(a.traffic_share)).map(k=>({keyword:k.keyword,keyword_cn:k.keyword_cn,weekly_searches:num(k.weekly_searches),traffic_share:pct(k.traffic_share)})),top_keywords:kws.slice().sort((a,b)=>pct(b.traffic_share)-pct(a.traffic_share)).slice(0,5).map(k=>({keyword:k.keyword,keyword_cn:k.keyword_cn,weekly_searches:num(k.weekly_searches),traffic_share:pct(k.traffic_share)}))});
  }
  return {items,total:items.length};
}

export async function getXiyouHistory(cfg) {
  const base=homeDataDir(cfg), stagesFile=path.join(base,'xiyou_stages','stages.json');
  const stageData=await readJson(stagesFile);
  if(stageData?.stages?.length)return {stages:stageData.stages,source:'cdp'};
  const byAsin=new Map();
  for(const dname of ['xiyou_history_v2','xiyou_history']){
    const dir=path.join(base,dname);let files=[];try{files=fs.readdirSync(dir).filter(f=>f.endsWith('.json')).sort();}catch{}
    for(const f of files){const d=await readJson(path.join(dir,f));if(!d?.asin)continue;const n=(d.stages||[]).filter(s=>s.count).length,prev=byAsin.get(d.asin);if(!prev||n>(prev.stages||[]).filter(s=>s.count).length)byAsin.set(d.asin,d);}
  }
  const order=['s0_30','s30_90','s90_180','late'];
  const labels={s0_30:'0-30 天（启动期）',s30_90:'30-90 天（前期）',s90_180:'90-180 天（中期）',late:'后期（成熟期）'};
  const agg=new Map();
  const num=v=>{const n=parseFloat(String(v??'').replace(/,/g,''));return Number.isFinite(n)?n:0;};
  const pct=v=>{const n=parseFloat(String(v??'').replace(/[%,]/g,''));return Number.isFinite(n)?n:0;};
  for(const d of byAsin.values())for(const st of d.stages||[]){if(!labels[st.key])continue;let slot=agg.get(st.key);if(!slot){slot={key:st.key,label:labels[st.key],samples:0,total:0,tier_sum:{head:0,mid:0,tail:0},keywords:new Map()};agg.set(st.key,slot);}slot.total++;const kws=st.keywords||[];if(!kws.length)continue;slot.samples++;const tiers={head:0,mid:0,tail:0};for(const k of kws){const ws=num(k.weekly_searches),sh=pct(k.traffic_share),tier=ws>=50000?'head':ws>=5000?'mid':'tail';tiers[tier]+=sh;let hit=slot.keywords.get(k.keyword);if(!hit){hit={keyword:k.keyword,keyword_cn:k.keyword_cn||'',weekly_searches:ws,traffic_share:0,count:0};slot.keywords.set(k.keyword,hit);}hit.traffic_share+=sh;hit.count++;}const sum=Object.values(tiers).reduce((a,b)=>a+b,0)||1;for(const t of Object.keys(tiers))slot.tier_sum[t]+=tiers[t]*100/sum;}
  return {stages:order.map(key=>{const s=agg.get(key);if(!s)return{key,label:labels[key],samples:0,total:0,tier_mix:null,top_keywords:[]};const n=s.samples||1;return{key,label:s.label,samples:s.samples,total:s.total,tier_mix:Object.fromEntries(Object.entries(s.tier_sum).map(([k,v])=>[k,Math.round(v/n)])),top_keywords:[...s.keywords.values()].sort((a,b)=>b.traffic_share-a.traffic_share).slice(0,30)};}),asins:[...byAsin.values()].map(d=>({asin:d.asin,days_listed:d.days_listed})),count:byAsin.size};
}

// ============ 运营计划主入口：一次返回页面需要的全部数据 ============

// 老看板 openPlanForAsin() 里那一串并发请求，这里一次组装完。
export async function buildPlanBundle(cfg, asinArg, { marketId: mktArg = null, enableSellerFetch = false } = {}) {
  const asin = String(asinArg || '').trim().toUpperCase();
  if (!asin) throw new Error('缺少 asin');

  const product = lookupProduct(cfg, asin);
  const marketId = mktArg || product?.market_id || null;

  // 家族：本品所在父体的全部子体。本地库没有 parent 字段，
  // 退回「品牌 + 月销量 + 评分数」指纹识别同父体（和 deepdive 的合并逻辑一致）。
  let family = { items: [], count: 0 };
  if (product) {
    family = familyRows(cfg, [asin]);
    if (family.items.length <= 1 && product.market_id && product.brand) {
      const pool = marketProducts(cfg, product.market_id, { limit: 2000 }).items.filter(
        (x) => x.brand === product.brand
          && x.review_count === product.review_count
          && x.monthly_sales === product.monthly_sales,
      );
      if (pool.length > 1) family = { items: pool, count: pool.length, requested: [asin] };
    }
  }

  const [marketStats, marketItems, deepdive, sku, peers, listing, region, xiyouAds, xyHist] = await Promise.all([
    marketId ? Promise.resolve(marketProductStats(cfg, marketId)) : null,
    marketId ? Promise.resolve(marketProducts(cfg, marketId, { limit: 2000 })) : Promise.resolve({ items: [] }),
    loadDeepdive(cfg, asin),
    getSkuInput(cfg, asin),
    Promise.resolve(reviewPeers(cfg, asin)),
    getListing(cfg, asin).catch(() => null),
    getRegionData(cfg).catch(() => null),
    getXiyouAds(cfg).catch(() => ({ items: [] })),
    getXiyouHistory(cfg).catch(() => ({ stages: [] })),
  ]);
  // 深挖接口识别的真实父体变体优先于数据库指纹估算。
  const siblingAsins = (deepdive?.siblings || []).map(x => x.asin).filter(Boolean);
  if (siblingAsins.length > 1) {
    const exactFamily = familyRows(cfg, siblingAsins);
    if (exactFamily.items.length > family.items.length) family = exactFamily;
  }

  // 评论汇总：本品 + 同市场同款竞品
  let reviewSummary = null;
  try {
    const targets = [asin, ...(peers.asins || [])];
    const titleHint = product?.title || '';
    reviewSummary = await buildReviewSummary(cfg, targets, { titleHint });
    if (reviewSummary && !reviewSummary.total) reviewSummary = null;
  } catch (e) {
    reviewSummary = { error: String(e.message || e) };
  }

  // 默认只读缓存，页面加载不发 Sellersprite 请求。用户点「重新反查」后再显式请求。
  let reverseData = null;
  try {
    const reverseFile = path.join(homeDataDir(cfg), 'reverse_cache', `${asin}.json`);
    const cached = await readJson(reverseFile);
    if (cached) reverseData = cached;
    else if (enableSellerFetch) reverseData = await reverseKeywordAnalyze(cfg, asin, { asinTitle: product?.title || '' });
  } catch (e) {
    reverseData = { error: String(e.message || e), rateLimited: !!e.rateLimited };
  }
  const keywordLoginNeeded = !reverseData || !!reverseData.error;

  // 单关键词（补 clicks / CPC / 转化率）：优先用反查的核心词，其次用市场名
  let keywordData = null;
  let keywordQuery = null;
  const core = (reverseData && reverseData.core_keywords) || [];
  let kwName = core.length ? core[0].keyword : null;
  if (!kwName) {
    const mn = String((marketStats && marketStats.market && marketStats.market.market_name) || '').trim();
    if (mn && !/^(accessories|supplies|parts|sets|kits|misc)$/i.test(mn)) kwName = mn;
  }
  if (kwName) {
    keywordQuery = kwName;
    keywordData = await getKeywordCached(cfg, kwName).catch(() => null);
  }

  const [scenario, listingAi, ssReviews] = await Promise.all([
    getScenarioAi(cfg, asin).catch(() => null),
    getListingAi(cfg, asin).catch(() => null),
    getSsReviews(cfg, asin).catch(() => null),
  ]);

  return {
    asin,
    marketId,
    product: product || null,
    family,
    marketStats,
    marketItems,
    region,
    deepdive,
    sku,
    ssReviews,
    reviewSummary,
    listing,
    listingAi,
    scenario,
    reverseData,
    keywordLoginNeeded,
    keywordData,
    keywordQuery,
    xiyouAds,
    xiyouHistory: xyHist,
    peers,
  };
}
