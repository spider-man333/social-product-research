// 选后深挖：给定一个 ASIN，产出竞品群落、变体家族、销量趋势、评论归因。
// 这是「家居选品/deepdive.py」的 Node 移植版——以前要把采集请求发给 8501 服务，
// 现在直接用本项目已有的卖家精灵 CDP 通道（sellersprite.mjs）发同样的接口，
// 落盘路径也与家居选品共用（data/deepdive/<ASIN>.json），两个项目共享缓存。
//
// 数据来源（卖家精灵前端同款接口，在已登录页面里发 fetch，自带会话）：
//   POST /v3/api/product-research          竞品群落（按品牌 / 节点 / ASIN 检索）
//   GET  /v3/api/trends/amz-unit-trend/... 父子体月度销量与价格趋势
//   POST /v3/api/review-analysis/comment   评论原文（需要登录态）
// 群落/家族/趋势不依赖登录也能算；评论缺登录态时降级为「未采集」，不阻塞整个计划。
import fsp from 'node:fs/promises';
import fs from 'node:fs';
import path from 'node:path';
import { sleep } from './cdp.mjs';
import { ssPost, ssGet, assertLoggedIn, ssLoggedIn } from './sellersprite.mjs';
import { localSeed, localCommunity, homeDataDir } from './market-db.mjs';

const PRODUCT_URL = '/v3/api/product-research';
const TREND_URL = '/v3/api/trends/amz-unit-trend/{market}/{asin}';
const COMMENT_URL = '/v3/api/review-analysis/comment';

const MARKET_ID = 1;
export const COMMUNITY_SIZE = 40;
const REVIEW_PAGES = 3;
const REVIEW_PAGE_SIZE = 50;
const THROTTLE = 1200;

// 差评痛点词典：一条评论命中任一正则即计入该痛点。词根按家居/家居用品通用场景设计。
export const PAIN_RULES = {
  '质量差·易坏': /(broke|broken|broke after|fell apart|cheaply made|flimsy|poor quality|defective|stopped working|quit working)/,
  '尺寸不符': /(too small|too large|smaller than|bigger than|doesn't fit|didn't fit|not the size|wrong size|dimensions)/,
  '缺件·发错': /(missing|not included|wrong item|wrong color|incomplete|only received|didn't come with|arrived without)/,
  '破损·包装': /(damaged|broken in shipping|dented|scratched|cracked|arrived broken|poorly packaged|packaging)/,
  '气味·异味': /(smell|smells|odor|odour|stinks|chemical smell|off-gassing|fumes)/,
  '安装困难': /(hard to install|difficult to install|instructions|confusing|no instructions|assembly|install)/,
  '使用不便': /(hard to use|difficult to use|awkward|cumbersome|annoying to|takes forever|inconvenient)/,
  '清洁麻烦': /(hard to clean|difficult to clean|can't clean|cannot clean|stains|washing|dishwasher|rust)/,
  '不稳固': /(wobbl|unstable|tips over|tipped over|falls over|not sturdy|not stable|shaky)/,
  '色差·实物不符': /(color is|colour is|different than|not as pictured|looks different|picture|photo doesn't)/,
  '性价比低': /(overpriced|not worth|waste of money|too expensive|rip off|for the price)/,
  '粘性失效': /(not sticky|doesn't stick|won't stick|peeled off|fell off|adhesive|sticker)/,
};

export const POS_RULES = {
  '质量好·结实': /(well made|sturdy|solid|durable|high quality|great quality|heavy duty|built well)/,
  '颜值高·好看': /(beautiful|gorgeous|pretty|cute|looks great|looks nice|elegant|lovely|adorable)/,
  '超值·实惠': /(great value|worth the price|good price|affordable|bargain|cheap but|price is right)/,
  '好安装·好用': /(easy to install|easy to assemble|easy to use|super easy|simple to|quick to set up)/,
  '尺寸合适': /(perfect size|great size|fits perfectly|just right|right size|exactly what)/,
  '包装好': /(well packaged|packaged well|arrived in perfect|protected)/,
  '送礼合适': /(bought as a gift|gift for|gave as a gift|present for)/,
};

const STOPWORDS = new Set(('the and for with this that but was are have has had not you your they them their there here ' +
  'from would could should very just like get got one two all any can will what when where which who how why because ' +
  'about into out more most some such than then these those its it is be been being do does did doing a an of to in on ' +
  'at as by or if no so up we us my me i am were also even only really still much made make makes use used using item ' +
  'product products one thing things good great bad nice bought buy purchase purchased ordered order review received go ' +
  'went well back after before first time times day days way ' +
  'work works worked working want wanted need needed think thought know knew sure please thanks thank sorry unfortunately ' +
  'however disappointed disappointing return returned refund money star stars amazon seller customer service take took ' +
  'takes put putting').split(' '));

// 品类自适应痛点的触发门槛：至少出现这么多条差评，且覆盖至少这么多比例
const ADAPTIVE_MIN_COUNT = 3;
const ADAPTIVE_MIN_RATIO = 0.04;

export function deepdiveFile(cfg, asin) {
  return path.join(homeDataDir(cfg), 'deepdive', `${String(asin).toUpperCase()}.json`);
}

export async function loadDeepdive(cfg, asin) {
  const file = deepdiveFile(cfg, asin);
  try {
    return JSON.parse(await fsp.readFile(file, 'utf8'));
  } catch {
    return null;
  }
}

const nowIso = () => new Date().toISOString().replace(/\.\d{3}Z$/, '+00:00');
const num = (v) => {
  if (v == null || v === '') return null;
  const n = Number(v);
  return Number.isNaN(n) ? null : n;
};

function productBody(extra = {}) {
  return {
    market: 'us',
    symbolFlag: false,
    monthName: 'bsr_sales_nearly',
    selectType: '2',
    filterSub: false,
    weightUnit: 'g',
    order: { field: 'amz_unit', desc: true },
    productTags: [],
    sellerTypes: [],
    eligibility: [],
    pkgDimensionTypeList: [],
    sellerNationList: [],
    lowPrice: 'N',
    salesGrowthType: '30d',
    page: 1,
    size: 60,
    marketId: MARKET_ID,
    ...extra,
  };
}

function apiItems(payload) {
  const data = payload?.parsed?.data ?? payload?.data;
  if (!data || typeof data !== 'object' || Array.isArray(data)) return [];
  return Array.isArray(data.items) ? data.items : [];
}

// 接口失败时 data 可能是字符串，parsed.code 拿出来给上层判断
function apiCode(payload) {
  return payload?.parsed?.code ?? payload?.code ?? '';
}

// ---------- 抓取 ----------

// 取种子 ASIN 自身的完整商品行。size 必须给 20：卖家精灵对未登录/受限会话
// 强制每页 20 条，请求更小的 size 会直接返回空列表。
export async function fetchSeed(asin) {
  const payload = await ssPost(PRODUCT_URL, productBody({ asin: asin.toUpperCase(), size: 20 }));
  assertLoggedIn(payload?.parsed, '商品接口');
  const items = apiItems(payload);
  for (const item of items) {
    if (String(item.asin || '').toUpperCase() === asin.toUpperCase()) return item;
  }
  return items[0] || null;
}

// 同父体（变体家族）全部子体。product-research 的 parent 过滤无效，按品牌取回后本地筛。
export async function fetchSiblings(seedRaw) {
  const brand = String(seedRaw?.brand || '').trim();
  const parent = String(seedRaw?.parent || '').trim();
  if (!brand || !parent) return [seedRaw];
  const payload = await ssPost(PRODUCT_URL, productBody({ brand, size: 100 }));
  assertLoggedIn(payload?.parsed, '商品接口');
  const items = apiItems(payload);
  let siblings = items.filter((i) => String(i.parent || '') === parent);
  if (!siblings.length) siblings = [seedRaw];
  if (!siblings.some((i) => String(i.asin || '') === String(seedRaw.asin || ''))) {
    siblings.unshift(seedRaw);
  }
  return siblings;
}

// 竞品群落：同节点下按销量排序，取种子价格带 ±60% 内的头部商品，剔除自身家族。
// 卖家精灵对未登录会话强制每页 20 条，所以固定按 20 条一页翻页凑量。
export async function fetchCommunity(seedRaw, size = COMMUNITY_SIZE) {
  const nodePath = String(seedRaw?.nodeIdPath || '').trim();
  const parent = String(seedRaw?.parent || '').trim();
  const seedPrice = num(seedRaw?.price) || 0;
  const wanted = size * 6;
  const items = [];
  const seen = new Set();
  const perPage = 20;
  const maxPages = Math.max(1, Math.ceil(wanted / perPage));

  const bodyFor = (page) => {
    const body = productBody({ size: perPage, page });
    if (nodePath) {
      body.nodeIdPaths = [nodePath];
      body.nodeIdPath = nodePath;
    } else if (seedRaw?.nodeId) {
      body.nodeIdPaths = [String(seedRaw.nodeId)];
      body.nodeIdPath = String(seedRaw.nodeId);
    } else {
      return null;
    }
    return body;
  };

  for (let page = 1; page <= Math.min(maxPages, 10); page++) {
    const body = bodyFor(page);
    if (!body) break;
    const payload = await ssPost(PRODUCT_URL, body);
    assertLoggedIn(payload?.parsed, '商品接口');
    const pageItems = apiItems(payload);
    for (const item of pageItems) {
      const asin = String(item.asin || '').toUpperCase();
      if (asin && !seen.has(asin)) {
        seen.add(asin);
        items.push(item);
      }
    }
    if (pageItems.length < perPage || items.length >= wanted) break;
    await sleep(THROTTLE);
  }
  if (!items.length) {
    // 登录态有效时不受每页 20 条限制，按原方式一次拉足
    const body = bodyFor(1);
    if (body) {
      body.size = Math.min(wanted, 200);
      body.page = 1;
      const payload = await ssPost(PRODUCT_URL, body);
      assertLoggedIn(payload?.parsed, '商品接口');
      items.push(...apiItems(payload));
    }
  }

  const picked = [];
  for (const item of items) {
    if (parent && String(item.parent || '') === parent) continue;
    const price = num(item.price);
    if (seedPrice && price != null) {
      if (price < seedPrice * 0.4 || price > seedPrice * 2.5) continue;
    }
    picked.push(item);
    if (picked.length >= size * 6) break;
  }
  return picked;
}

export async function fetchTrend(asin) {
  const url = TREND_URL.replace('{market}', String(MARKET_ID)).replace('{asin}', encodeURIComponent(asin));
  const payload = await ssGet('https://www.sellersprite.com' + url);
  const parsed = payload?.parsed || {};
  if (parsed.code !== 'OK') return [];
  return parsed.data?.trend || [];
}

// 全星级拉评论。子体维度，父体本身通常无评论。
export async function fetchComments(asin, market = 'US') {
  const collected = [];
  for (let page = 1; page <= REVIEW_PAGES; page++) {
    const body = {
      asin, keyword: '', market,
      pageNum: page, pageSize: REVIEW_PAGE_SIZE,
      reviewEndTime: null, reviewStartTime: null,
      order: { fieldName: 'date', sort: 1 },
      starList: [], typeList: [], variations: [],
    };
    const payload = await ssPost(COMMENT_URL, body);
    const parsed = payload?.parsed || {};
    assertLoggedIn(parsed, '评论接口');
    if (parsed.code !== 'OK') {
      return { error: parsed.code, message: parsed.message, items: collected };
    }
    const items = apiItems(payload);
    collected.push(...items);
    if (items.length < REVIEW_PAGE_SIZE) break;
    await sleep(THROTTLE);
  }
  return { items: collected };
}

// ---------- 归一化与结构化 ----------

export function compactProduct(item) {
  return {
    asin: item.asin,
    title: String(item.title || '').slice(0, 120),
    brand: item.brand || '',
    parent: item.parent || '',
    price: num(item.price),
    rating: num(item.rating),
    reviews: num(item.reviews),
    sales: num(item.amzUnit),
    total_units: num(item.totalUnits),
    revenue: num(item.totalAmount),
    profit: num(item.profit),
    fba: num(item.fba),
    variations: num(item.variations),
    available_days: num(item.availableDays),
    available_date: item.availableDate,
    bsr: num(item.bsrRank),
    sellers: num(item.sellers),
    seller_name: item.sellerName || '',
    seller_nation: item.sellerNation || '',
    seller_type: item.sellerType || '',
    image: item.imageUrl || item.bigImageUrl || '',
    big_image: item.bigImageUrl || item.imageUrl || '',
    sku: item.sku || '',
    dimensions: item.dimensions || '',
    weight: item.weight || '',
    node_label: item.nodeLabelPath || '',
    node_label_cn: item.nodeLabelPathLocale || '',
    video: item.video === 'Y',
    ebc: item.ebc === 'Y',
    amazon_choice: item.amazonChoice || '',
    best_seller: item.bestSeller || '',
    new_release: item.newRelease || '',
    lqs: num(item.lqs),
    review_rate: num(item.reviewsRate),
    review_inc: num(item.reviewsIncreasement),
    sales_trend: item.amzUnitTrend || item.amzUnitTrends || [],
    subcategories: item.subcategories || [],
  };
}

export function normalizeReview(raw, asin = '') {
  const ts = raw.date || raw.reviewTime || raw.reviewDate;
  let period = '';
  if ((typeof ts === 'number' || typeof ts === 'bigint') && ts > 0) {
    period = new Date(Number(ts)).toISOString().slice(0, 7);
  } else if (typeof ts === 'string' && ts.length >= 7) {
    period = ts.slice(0, 7);
  }
  return {
    star: raw.star || raw.starNum || raw.rating || 0,
    title: String(raw.title || raw.t || '').slice(0, 120),
    content: String(raw.content || raw.c || '').slice(0, 500),
    period,
    variant: raw.variant || raw.attributes || '',
    _asin: asin,
  };
}

function titleTokens(title) {
  const stop = new Set(('for with and the a an of to in on by set pack inch inches cm size new up out from your you this ' +
    'that all one two 3 2 1 4 5 6 8 10 12').split(' '));
  const words = String(title || '').toLowerCase().match(/[a-z]{3,}/g) || [];
  return new Set(words.filter((w) => !stop.has(w)));
}

// 标题词重合率低于阈值即视为不同品类，剔除掉节点下混进来的无关商品。
export function sameCategory(seedTitle, title, threshold = 0.34) {
  const a = titleTokens(seedTitle);
  const b = titleTokens(title);
  if (!a.size || !b.size) return true;
  let hits = 0;
  for (const w of a) if (b.has(w)) hits++;
  return hits / Math.min(a.size, b.size) >= threshold;
}

// 同一变体家族合并成一行：有 parent 用 parent；否则用「品牌+销量+评分数」指纹。
export function collapseCommunity(community) {
  const groups = new Map();
  const order = [];
  for (const item of community) {
    const parent = String(item.parent || '').trim();
    let key;
    if (parent) {
      key = 'p:' + parent;
    } else {
      const brand = String(item.brand || '').trim().toLowerCase();
      key = `f:${brand}|${item.sales}|${item.reviews}`;
    }
    if (!groups.has(key)) {
      groups.set(key, []);
      order.push(key);
    }
    groups.get(key).push(item);
  }
  const collapsed = [];
  for (const key of order) {
    const members = groups.get(key);
    const best = [...members].sort((x, y) => (y.sales || 0) - (x.sales || 0))[0];
    const rep = { ...best };
    if (members.length > 1) {
      const prices = members.map((m) => m.price).filter((p) => p != null);
      rep.variant_count = members.length;
      rep.price_range = prices.length ? [Math.min(...prices), Math.max(...prices)] : null;
      rep.variant_asins = members.map((m) => m.asin).slice(0, 12);
    }
    collapsed.push(rep);
  }
  collapsed.sort((a, b) => (b.sales || 0) - (a.sales || 0));
  return collapsed;
}

function hitRate(reviews, rules) {
  // 按「命中的评论数 / 该组评论总数」算提及率。分母必须是传入的这一组。
  const total = reviews.length || 1;
  const counts = new Map();
  for (const review of reviews) {
    const text = `${review.title} ${review.content}`.toLowerCase();
    for (const [key, pattern] of Object.entries(rules)) {
      if (pattern.test(text)) counts.set(key, (counts.get(key) || 0) + 1);
    }
  }
  return [...counts.entries()]
    .sort((a, b) => b[1] - a[1])
    .map(([key, count]) => ({ k: key, v: Math.round((count * 100 / total) * 10) / 10, n: count }))
    .filter((e) => e.n);
}

function wordStem(word) {
  for (const suffix of ['ies', 'es', 's', 'ing', 'ed']) {
    if (word.length > suffix.length + 3 && word.endsWith(suffix)) return word.slice(0, -suffix.length);
  }
  return word;
}

// 品类自适应痛点识别：先跑通用词典，再用「差评里的高频实词」补品类特有问题。
export function detectPains(reviews, negatives, rules, topN = 8) {
  const base = hitRate(negatives?.length ? negatives : reviews, rules);
  const total = negatives.length || 1;
  const covered = negatives.filter((review) =>
    Object.values(rules).some((p) => p.test(`${review.title || ''} ${review.content || ''}`.toLowerCase()))).length;
  if (covered / total >= 0.5 && base.length >= topN) return base.slice(0, topN);

  const wordDocs = new Map();
  for (const review of negatives) {
    const text = `${review.title || ''} ${review.content || ''}`.toLowerCase();
    const words = new Set((text.match(/[a-z]{4,}/g) || []).filter((w) => !STOPWORDS.has(w)).map(wordStem));
    for (const w of words) wordDocs.set(w, (wordDocs.get(w) || 0) + 1);
  }
  const threshold = Math.max(ADAPTIVE_MIN_COUNT, Math.floor(total * ADAPTIVE_MIN_RATIO));
  const known = new Set(base.map((e) => e.k));
  const adaptive = [];
  const sorted = [...wordDocs.entries()].sort((a, b) => b[1] - a[1]).slice(0, 60);
  for (const [word, count] of sorted) {
    if (count < threshold) break;
    const label = `高频问题词：${word}`;
    if (known.has(label)) continue;
    const pattern = new RegExp(`\\b${word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}[a-z]*\\b`);
    const hits = negatives.filter((review) =>
      pattern.test(`${review.title || ''} ${review.content || ''}`.toLowerCase())).length;
    if (!hits) continue;
    adaptive.push({ k: label, v: Math.round((hits * 100 / total) * 10) / 10, n: hits });
    known.add(label);
    if (adaptive.length >= 3) break;
  }
  return [...base, ...adaptive].sort((a, b) => b.v - a.v).slice(0, topN);
}

// 亚马逊官网评论缓存（amazon_reviews.py 抓的）优先，凑全语料
export function loadAmazonReviews(cfg, asin, extraAsins = []) {
  const folder = path.join(homeDataDir(cfg), 'amazon-reviews');
  const targets = [String(asin).toUpperCase(), ...extraAsins.map((a) => String(a).toUpperCase())];
  const out = [];
  const seen = new Set();
  for (const target of targets) {
    const file = path.join(folder, `${target}.json`);
    if (!fs.existsSync(file)) continue;
    let payload;
    try { payload = JSON.parse(fs.readFileSync(file, 'utf8')); } catch { continue; }
    for (const raw of payload.reviews || []) {
      const review = normalizeReview(raw, target);
      const key = `${review.title.slice(0, 60)}|${review.content.slice(0, 80)}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(review);
    }
  }
  return out;
}

export function loadAmazonInsights(cfg, asin) {
  const file = path.join(homeDataDir(cfg), 'amazon-reviews', `${String(asin).toUpperCase()}.json`);
  if (!fs.existsSync(file)) return null;
  let payload;
  try { payload = JSON.parse(fs.readFileSync(file, 'utf8')); } catch { return null; }
  const insights = payload.insights || {};
  if (!insights.summary && !insights.likes) return null;
  const likes = insights.likes || [];
  const dislikes = insights.dislikes || [];
  const total = likes.reduce((n, item) => n + (item.n || 0), 0) || 1;
  const starDist = insights.star_dist || {};
  const totalRatings = insights.total_ratings || 0;
  let negShare = null;
  let negCount = null;
  if (Object.keys(starDist).length) {
    const negPct = [1, 2, 3].reduce((n, s) => n + Number(starDist[String(s)] || 0), 0);
    negShare = Math.round(negPct * 10) / 10;
    if (totalRatings) negCount = Math.round(totalRatings * negPct / 100);
  }
  return {
    summary: insights.summary || '',
    likes: likes.map((item) => ({ ...item, pct: Math.round(((item.n || 0) * 100 / total) * 10) / 10 })),
    dislikes,
    star_dist: starDist,
    total_ratings: totalRatings,
    neg_share: negShare,
    neg_count: negCount,
    total_text: payload.total_text || '',
  };
}

export function loadCompetitorInsights(cfg, asins, limit = 5) {
  const folder = path.join(homeDataDir(cfg), 'amazon-reviews');
  const out = [];
  for (const asin of asins) {
    const file = path.join(folder, `${String(asin).toUpperCase()}.json`);
    if (!fs.existsSync(file)) continue;
    let payload;
    try { payload = JSON.parse(fs.readFileSync(file, 'utf8')); } catch { continue; }
    const insights = payload.insights || {};
    if (!Object.keys(insights).length) continue;
    const starDist = insights.star_dist || {};
    const negShare = Object.keys(starDist).length
      ? Math.round([1, 2, 3].reduce((n, s) => n + Number(starDist[String(s)] || 0), 0) * 10) / 10
      : null;
    const reviews = payload.reviews || [];
    out.push({
      asin: String(asin).toUpperCase(),
      role: payload.role || 'competitor',
      total_ratings: insights.total_ratings || 0,
      neg_share: negShare,
      summary: (insights.summary || '').slice(0, 400),
      likes: (insights.likes || []).slice(0, 8),
      dislikes: insights.dislikes || [],
      review_count: reviews.length,
      avg_star: Math.round((reviews.reduce((n, r) => n + (r.star || 0), 0) / Math.max(reviews.length, 1)) * 100) / 100,
    });
    if (out.length >= limit) break;
  }
  return out;
}

export function analyzeReviews(reviews, { brandOf = null, amazonInsights = null } = {}) {
  if (!reviews.length) return { available: false, reason: '无评论语料' };
  const negatives = reviews.filter((r) => (r.star || 5) <= 3);
  const positives = reviews.filter((r) => (r.star || 5) >= 4);
  let negRate = Math.round((negatives.length * 100 / reviews.length) * 10) / 10;

  // 全量差评率以亚马逊官方星级分布为准（3 星及以下算差评）
  const official = amazonInsights || {};
  if (official.neg_share != null) negRate = official.neg_share;

  // 痛点必须只从差评里算：没有差评就是没有痛点
  const pains = negatives.length ? detectPains(negatives, negatives, PAIN_RULES).slice(0, 8) : [];
  const positivesHit = positives.length ? hitRate(positives, POS_RULES).slice(0, 8) : [];

  const painPatterns = {};
  for (const entry of pains) {
    const key = entry.k;
    if (PAIN_RULES[key]) {
      painPatterns[key] = PAIN_RULES[key];
    } else if (key.startsWith('高频问题词：')) {
      const w = key.split('：').slice(1).join('：').replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      painPatterns[key] = new RegExp(`\\b${w}[a-z]*\\b`);
    } else {
      painPatterns[key] = new RegExp(key.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
    }
  }

  // 差评率按半年
  const half = new Map();
  for (const review of reviews) {
    const period = review.period || '';
    if (period.length < 7) continue;
    const year = period.slice(0, 4);
    const month = Number(period.slice(5, 7));
    const bucket = `${year}H${month <= 6 ? 1 : 2}`;
    if (!half.has(bucket)) half.set(bucket, [0, 0]);
    const rec = half.get(bucket);
    rec[0]++;
    if ((review.star || 5) <= 3) rec[1]++;
  }
  const trend = [...half.entries()]
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([key, value]) => ({
      p: key, t: value[0],
      r: value[0] ? Math.round((value[1] * 100 / value[0]) * 10) / 10 : 0.0,
    }));

  // 痛点按年（每 100 条评论提及率）
  const yearTotal = new Map();
  const yearHits = new Map();
  for (const review of reviews) {
    const period = review.period || '';
    if (period.length < 4) continue;
    const year = period.slice(0, 4);
    yearTotal.set(year, (yearTotal.get(year) || 0) + 1);
    if (!yearHits.has(year)) yearHits.set(year, new Map());
    const text = `${review.title} ${review.content}`.toLowerCase();
    for (const entry of pains.slice(0, 4)) {
      if (painPatterns[entry.k].test(text)) {
        const m = yearHits.get(year);
        m.set(entry.k, (m.get(entry.k) || 0) + 1);
      }
    }
  }
  const painByYear = [...yearTotal.keys()].sort().map((year) => {
    const perYear = {};
    for (const entry of pains.slice(0, 4)) {
      const hits = (yearHits.get(year) || new Map()).get(entry.k) || 0;
      perYear[entry.k] = Math.round((hits * 100 / yearTotal.get(year)) * 10) / 10;
    }
    return { y: year, t: yearTotal.get(year), r: perYear };
  });

  // 近期差评：最近 18 个月
  const cutoff = new Date(Date.now() - 548 * 86400000).toISOString().slice(0, 7);
  const recent = negatives.filter((r) => (r.period || '') >= cutoff).length
    ? negatives.filter((r) => (r.period || '') >= cutoff)
    : negatives;
  const recentNegs = [...recent]
    .sort((a, b) => (b.period || '').localeCompare(a.period || ''))
    .slice(0, 20);

  // 品牌差评率对照：跨品牌看哪些痛点是品类级、哪些是某家自己的执行问题
  const brandCompare = [];
  if (brandOf) {
    const perBrand = new Map();
    for (const review of reviews) {
      const brand = String(brandOf[review._asin || ''] || '').trim();
      if (!brand) continue;
      if (!perBrand.has(brand)) perBrand.set(brand, []);
      perBrand.get(brand).push(review);
    }
    for (const [brand, group] of perBrand) {
      if (group.length < 3) continue;
      const neg = group.filter((r) => (r.star || 5) <= 3);
      const entry = {
        b: brand,
        n: group.length,
        neg: Math.round((neg.length * 100 / group.length) * 10) / 10,
        p: {},
      };
      const base = neg.length ? neg : group;
      for (const pain of pains.slice(0, 4)) {
        const hits = base.filter((r) =>
          painPatterns[pain.k].test(`${r.title} ${r.content}`.toLowerCase())).length;
        entry.p[pain.k] = Math.round((hits * 100 / base.length) * 10) / 10;
      }
      brandCompare.push(entry);
    }
    brandCompare.sort((a, b) => b.n - a.n);
  }

  const starDist = {};
  for (let s = 1; s <= 5; s++) starDist[s] = reviews.filter((r) => (r.star || 0) === s).length;

  return {
    available: true,
    total: reviews.length,
    neg_rate: negRate,
    neg_rate_source: official.neg_share != null ? 'amazon_star_dist' : 'visible_sample',
    amazon_aspects: amazonInsights,
    sample_warning: reviews.length <= 20
      ? `本页可见的评论原文只有 ${reviews.length} 条，占比统计基于这些原文；维度热度来自亚马逊基于全部评分的聚合统计，更有代表性。`
      : null,
    star_dist: starDist,
    pains,
    positives: positivesHit,
    trend,
    pain_by_year: painByYear,
    brand_compare: brandCompare,
    recent_negs: recentNegs,
  };
}

function familyOf(siblingsRaw, trends) {
  if (siblingsRaw.length < 2) return null;
  const children = [];
  for (const item of siblingsRaw) {
    const series = trends[item.asin || ''] || [];
    const units = series.map((e) => e.unit).filter((u) => u != null);
    const recent6 = units.slice(-6);
    const prev6 = units.slice(-12, -6);
    const r6 = recent6.length ? recent6.reduce((a, b) => a + b, 0) / recent6.length : 0;
    const p6 = prev6.length ? prev6.reduce((a, b) => a + b, 0) / prev6.length : 0;
    let direction;
    if (!prev6.length) direction = '新';
    else if (r6 > p6 * 1.1) direction = '涨';
    else if (r6 < p6 * 0.9) direction = '跌';
    else direction = '平';
    const compact = compactProduct(item);
    children.push({
      color: String(item.sku || '').split(':').slice(1).join(':').trim() || item.asin || '',
      asin: item.asin,
      last: units.length ? units[units.length - 1] : (num(item.amzUnit) || 0),
      price: num(item.price),
      tr: direction,
      image: compact.image,
      months: series.slice(-12).map((e) => ({ date: e.date, unit: e.unit, price: e.price })),
    });
  }
  const total = children.reduce((n, c) => n + (c.last || 0), 0) || 1;
  for (const c of children) {
    c.share = Math.round(((c.last || 0) * 100 / total) * 10) / 10;
  }
  children.sort((a, b) => (b.last || 0) - (a.last || 0));
  return {
    children,
    total: Math.round(total),
    main: children[0],
    note: `${children.length} 个子体合计最近月销 ${Math.round(total)}，主力 ${children[0].color} 占 ${children[0].share}%`,
  };
}

function statsOf(seed, siblings, community) {
  const prices = community.map((c) => c.price).filter((p) => p != null);
  const sales = community.map((c) => c.sales).filter((s) => s != null);
  const totalSales = sales.reduce((a, b) => a + b, 0);
  const top = [...community].sort((a, b) => (b.sales || 0) - (a.sales || 0))[0] || null;
  return {
    community_size: community.length,
    price_min: prices.length ? Math.min(...prices) : null,
    price_max: prices.length ? Math.max(...prices) : null,
    community_sales: Math.round(totalSales),
    seed_share: totalSales ? Math.round(((seed.sales || 0) * 100 / totalSales) * 10) / 10 : null,
    leader: top ? { asin: top.asin, brand: top.brand, sales: top.sales } : null,
    sibling_count: siblings.length,
    new_count: community.filter((c) => (c.available_days ?? 9999) <= 183).length,
    cn_count: community.filter((c) => String(c.seller_nation || '').toUpperCase() === 'CN').length,
  };
}

function insightsOf(seed, siblings, community, family, analysis) {
  const out = [];
  const prices = community.map((c) => c.price).filter((p) => p != null);
  if (prices.length) {
    const lo = Math.min(...prices);
    const hi = Math.max(...prices);
    const seedPrice = seed.price || 0;
    const share = hi > lo ? ((seedPrice - lo) * 100 / (hi - lo)) : 0;
    const position = seedPrice < lo ? '低于群落最低价'
      : seedPrice > hi ? '高于群落最高价'
        : `落在区间 ${Math.min(Math.max(share, 0), 100).toFixed(0)}% 分位`;
    out.push(`群落价格带 $${lo.toFixed(2)}-$${hi.toFixed(2)}，种子 $${Number(seedPrice).toFixed(2)} ${position}。`);
  }
  const newItems = community.filter((c) => (c.available_days ?? 9999) <= 183 && (c.sales || 0) > 0);
  if (newItems.length) {
    const best = [...newItems].sort((a, b) => (b.sales || 0) - (a.sales || 0))[0];
    out.push(`近半年上架且有销量的竞品 ${newItems.length} 个，最强一个是 ${best.asin}（${best.sales} 件/月，上架 ${best.available_days} 天）。`);
  } else {
    out.push('近半年上架且有销量的竞品为 0 —— 该价格带新品通路不畅，入场难度偏高。');
  }
  const cn = community.filter((c) => String(c.seller_nation || '').toUpperCase() === 'CN').length;
  if (community.length) {
    if (cn) {
      out.push(`群落中国卖家 ${cn}/${community.length} 个（${Math.round(cn * 100 / community.length)}%），定价竞争主要来自中国供应链。`);
    } else {
      out.push(`群落 ${community.length} 个竞品中未识别到中国卖家（本地库不含卖家国籍字段，联网采集可补齐）。`);
    }
  }
  if (family && (family.children || []).length > 1) {
    const children = family.children;
    const main = family.main || children[0];
    let share = main.share;
    if (share == null) {
      const total = family.total || children.reduce((n, c) => n + (c.last || 0), 0) || 1;
      share = Math.round(((main.last || 0) * 100 / total) * 10) / 10;
    }
    out.push(`种子属于 ${children.length} 子体家族，主力子体占家族销量 ${share}% —— 单看一个子体会低估家族整体份额。`);
  }
  if (analysis.available) {
    const pains = analysis.pains || [];
    if (pains.length) {
      const top = pains[0];
      out.push(`差评第一痛点「${top.k}」提及率 ${top.v}%（${analysis.total} 条语料中 ${top.n} 条），是差异化最直接的切入点。`);
    }
    out.push(`样本差评率 ${analysis.neg_rate}%，低于 8% 属于品控健康，高于 15% 说明类目普遍存在问题。`);
  } else {
    out.push('评论语料未采集到（需要卖家精灵登录态），痛点归因暂缺。');
  }
  return out;
}

function decisionOf(seed, siblings, community, family, analysis) {
  const prices = community.map((c) => c.price).filter((p) => p != null).sort((a, b) => a - b);
  const title = prices.length
    ? `入场价格建议 $${prices[Math.floor(prices.length * 0.25)].toFixed(2)}-$${prices[Math.floor(prices.length * 0.75)].toFixed(2)}（群落 P25-P75）`
    : '价格带数据不足';
  const points = [];
  if (analysis.available) {
    for (const pain of (analysis.pains || []).slice(0, 3)) {
      points.push(`针对「${pain.k}」（提及 ${pain.v}%）做结构改良，直接吃竞品差评。`);
    }
    for (const pos of (analysis.positives || []).slice(0, 2)) {
      points.push(`「${pos.k}」是被验证的卖点（提及 ${pos.v}%），必须继承。`);
    }
  }
  if (family) {
    const children = family.children || [];
    if (children.length) {
      const main = family.main || children[0];
      let share = main.share;
      if (share == null) {
        const total = family.total || children.reduce((n, c) => n + (c.last || 0), 0) || 1;
        share = Math.round(((main.last || 0) * 100 / total) * 10) / 10;
      }
      const color = main.color || main.asin || '主力';
      points.push(`家族结构：主力 ${color} 占 ${share}%，新品应优先抢这个规格的份额。`);
    }
  }
  const margin = seed.profit;
  if (margin != null) {
    points.push(`种子毛利率 ${Number(margin).toFixed(1)}%，新品定价需保证不低于此水平才能覆盖广告成本。`);
  }
  if (!points.length) points.push('数据不足，无法给出决策建议。');
  return { title, points };
}

// 把深挖抓到的评论写穿成 ss_reviews 文件，让评论分析与同款合并直接可用。
// 只在该 ASIN 还没有 ss_reviews 文件时写入，避免覆盖手动抓的全量数据。
async function writeSsReviews(cfg, asin, reviews) {
  const out = path.join(homeDataDir(cfg), 'ss_reviews', `${String(asin).toUpperCase()}.json`);
  if (fs.existsSync(out)) return null;
  const rows = reviews.map((r) => ({
    star: Number(r.star) || 0,
    title: r.title || '',
    content: r.content || '',
    period: r.period || '',
    variant: r.variant || r.skus || '',
    asin: String(r._asin || r.asin || asin).toUpperCase(),
  }));
  const dist = { 1: 0, 2: 0, 3: 0, 4: 0, 5: 0 };
  for (const r of rows) {
    const s = Math.round(Number(r.star) || 0);
    if (dist[s] != null) dist[s]++;
  }
  const neg = dist[1] + dist[2] + dist[3];
  const payload = {
    asin: String(asin).toUpperCase(),
    total: rows.length,
    count: rows.length,
    reviews: rows,
    stats: {
      total: rows.length,
      star_dist: { 5: dist[5], 4: dist[4], 3: dist[3], 2: dist[2], 1: dist[1] },
      neg_count: neg,
      neg_rate: Math.round((neg * 100 / Math.max(rows.length, 1)) * 100) / 100,
      star1: dist[1],
      star2: dist[2],
    },
    fetched_at: nowIso(),
    source: 'deepdive-node',
  };
  await fsp.mkdir(path.dirname(out), { recursive: true });
  await fsp.writeFile(out, JSON.stringify(payload), 'utf8');
  return out;
}

// ---------- 登录态 ----------
// 评论接口需要登录态；商品/趋势接口游客态也能用。采集前先查一次登录，
// 未登录时照样采（评论块降级），由上层根据 needsLogin 提示弹窗。
export async function deepdiveLoginOk() {
  try {
    return await ssLoggedIn();
  } catch {
    return false;
  }
}

// ---------- 采集主流程 ----------

// 采集锁：同一时间只跑一个采集，撞车时上层返回 busy。
const collectState = { running: false, asin: null };
export function deepdiveBusy() {
  return collectState.running;
}

export async function collectDeepdive(cfg, asin, { withReviews = true, refresh = false, onProgress = () => {} } = {}) {
  if (collectState.running) {
    const e = new Error(`正在采集 ${collectState.asin}，请稍后重试`);
    e.busy = true;
    e.retryAfter = 30;
    throw e;
  }
  collectState.running = true;
  collectState.asin = String(asin).toUpperCase();
  try {
    return await _collectDeepdive(cfg, asin, { withReviews, refresh, onProgress });
  } finally {
    collectState.running = false;
    collectState.asin = null;
  }
}

async function _collectDeepdive(cfg, asinArg, { withReviews, refresh, onProgress }) {
  const asin = String(asinArg).trim().toUpperCase();

  // 默认复用深挖缓存；用户显式刷新时才重新进入卖家精灵请求队列。
  const cached = await loadDeepdive(cfg, asin);
  if (!refresh && cached && (cached.seed || {}).asin) return cached;

  onProgress({ message: `拉取种子商品 ${asin}` });
  let seedRaw = null;
  let source = 'sellersprite';
  let lastErr = '';
  try {
    seedRaw = await fetchSeed(asin);
  } catch (e) {
    lastErr = String(e.message || e);
    if (e.rateLimited || e.needsVerification) throw e;
    if (e.needsLogin) {
      onProgress({ message: '卖家精灵未登录，商品接口降级为本地库' });
    } else {
      onProgress({ message: `商品接口失败：${lastErr.slice(0, 80)}，尝试本地库` });
    }
  }
  if (!seedRaw) {
    seedRaw = localSeed(cfg, asin);
    if (seedRaw) source = 'local';
  }
  if (!seedRaw) {
    const browserDown = /fetch failed|ECONNREFUSED|socket hang up|Cannot connect|CDP socket closed/i.test(lastErr);
    return {
      asin,
      error: `找不到 ${asin} 的数据。`
        + (browserDown
          ? '卖家精灵常驻 Chrome（9333）没有连上，请先打开它并登录。'
          : '卖家精灵商品接口需要登录态，')
        + `且该 ASIN 不在已采集的商品库（${homeDataDir(cfg)}）里。`,
    };
  }

  const seed = compactProduct(seedRaw);
  onProgress({ message: `种子就绪：${(seed.title || '').slice(0, 40)}，拉取变体家族` });

  let siblingsRaw = [seedRaw];
  try {
    siblingsRaw = seedRaw.parent ? await fetchSiblings(seedRaw) : [seedRaw];
  } catch (e) {
    if (e.rateLimited || e.needsVerification) throw e;
    if (e.needsLogin) onProgress({ message: '家族接口需要登录，跳过（不影响群落）' });
  }
  const siblings = siblingsRaw.map(compactProduct);

  onProgress({ message: '拉取竞品群落' });
  let communityRaw = [];
  let communitySource = 'sellersprite';
  try {
    communityRaw = await fetchCommunity(seedRaw);
  } catch (e) {
    if (e.rateLimited || e.needsVerification) throw e;
    if (!e.needsLogin) onProgress({ message: `群落接口失败：${String(e.message || e).slice(0, 60)}` });
  }
  if (!communityRaw.length) {
    communityRaw = localCommunity(cfg, seedRaw);
    communitySource = communityRaw.length ? 'local' : communitySource;
  }
  let community = collapseCommunity(communityRaw.map(compactProduct)).slice(0, COMMUNITY_SIZE);
  // 相关性过滤：剔除节点里混进来的别品类商品
  const seedTitle = seed.title || '';
  community = community.filter((c) => sameCategory(seedTitle, c.title || ''));

  onProgress({ message: `群落 ${community.length} 个竞品，拉取销量趋势` });
  const trends = {};
  for (const item of siblingsRaw) {
    const siblingAsin = item.asin;
    if (!siblingAsin) continue;
    try {
      trends[siblingAsin] = await fetchTrend(siblingAsin);
    } catch { trends[siblingAsin] = []; }
    await sleep(THROTTLE);
  }
  if (seed.asin && !(seed.asin in trends)) {
    try { trends[seed.asin] = await fetchTrend(seed.asin); } catch { trends[seed.asin] = []; }
  }

  const family = siblingsRaw.length > 1 ? familyOf(siblingsRaw, trends) : null;
  const seedTrend = trends[seed.asin || ''] || [];

  // ---- 评论：优先亚马逊官网缓存，缺了再走卖家精灵评论接口 ----
  let reviewsPayload = { items: [] };
  let reviewError = null;
  let reviewSource = null;
  const siblingAsins = siblingsRaw.map((i) => i.asin || '').filter(Boolean);

  if (withReviews) {
    const cachedReviews = loadAmazonReviews(cfg, seed.asin || asin, siblingAsins);
    if (cachedReviews.length) {
      reviewsPayload = { items: cachedReviews };
      reviewSource = 'amazon';
      onProgress({ message: `使用亚马逊官网评论缓存：${cachedReviews.length} 条` });
    }
  }
  if (withReviews && reviewSource == null) {
    onProgress({ message: '拉取卖家精灵评论' });
    try {
      reviewsPayload = await fetchComments(seed.asin || asin);
      for (const item of reviewsPayload.items || []) item._asin = seed.asin || asin;
      if (reviewsPayload.error) reviewError = reviewsPayload.error;
      else reviewSource = 'sellersprite';
      // 家族其它子体也拉一遍，凑全语料
      for (const item of siblingsRaw) {
        const siblingAsin = item.asin;
        if (!siblingAsin || siblingAsin === seed.asin) continue;
        let extra;
        try { extra = await fetchComments(siblingAsin); } catch (err) {
          if (err.rateLimited || err.needsVerification) throw err;
          if (err.needsLogin) reviewError = reviewError || 'ERR_GLOBAL_SESSION_EXPIRED';
          break;
        }
        if (extra.error) break;
        for (const review of extra.items || []) review._asin = siblingAsin;
        reviewsPayload.items = (reviewsPayload.items || []).concat(extra.items || []);
        await sleep(THROTTLE);
      }
    } catch (e) {
      if (e.rateLimited || e.needsVerification) throw e;
      if (e.needsLogin) {
        reviewError = reviewError || 'ERR_GLOBAL_SESSION_EXPIRED';
        onProgress({ message: '评论接口需要卖家精灵登录态，已降级为「未采集」' });
      } else {
        reviewError = reviewError || String(e.message || e).slice(0, 120);
      }
    }
  }

  const seen = new Set();
  const reviews = [];
  for (const raw of reviewsPayload.items || []) {
    let review;
    if (raw.title != null && raw.content != null && raw._asin) {
      review = raw; // 亚马逊缓存路径，已是归一化结构
    } else {
      review = normalizeReview(raw, raw._asin || seed.asin || '');
    }
    const key = `${review.title.slice(0, 60)}|${review.content.slice(0, 80)}`;
    if (seen.has(key)) continue;
    seen.add(key);
    reviews.push(review);
  }

  const brandOf = {};
  for (const item of siblingsRaw) brandOf[item.asin || ''] = item.brand || '';
  brandOf[seed.asin || ''] = seed.brand || '';
  const amazonInsights = loadAmazonInsights(cfg, seed.asin || asin);
  const competitorInsights = loadCompetitorInsights(
    cfg,
    community.map((c) => c.asin || '').filter(Boolean),
    5,
  );
  const analysis = reviews.length
    ? analyzeReviews(reviews, { brandOf, amazonInsights })
    : { available: false, reason: reviewError || '无评论语料' };
  analysis.competitors = competitorInsights;

  const result = {
    asin,
    fetched_at: nowIso(),
    source: { seed: source, community: communitySource },
    seed,
    siblings,
    community,
    family,
    trend: seedTrend,
    trends,
    reviews,
    review_error: reviewError,
    review_source: reviewSource,
    review_analysis: analysis,
    stats: statsOf(seed, siblings, community),
    insights: insightsOf(seed, siblings, community, family, analysis),
    decision: decisionOf(seed, siblings, community, family, analysis),
  };
  const outFile = deepdiveFile(cfg, asin);
  await fsp.mkdir(path.dirname(outFile), { recursive: true });
  await fsp.writeFile(outFile, JSON.stringify(result), 'utf8');
  // 写穿：深挖的评论同步成 ss_reviews 文件
  if (reviews.length) {
    try { await writeSsReviews(cfg, asin, reviews); } catch {}
  }
  return result;
}
