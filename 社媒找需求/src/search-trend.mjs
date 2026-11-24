// 搜索趋势：从市场验证结果里挑出「值得追」的商品，拿到它的关键词，
// 逐个查卖家精灵的关键词数据（搜索量 / 购买率 / 需供比 / 竞价 / 25 个月趋势），
// 再汇总成一张跨关键词的搜索趋势图，并按季节性把商品分成两类。
//
// 挑商品的口径（用户指定）：
//   蓝海区、利基区，或红海区里带「高毛利 / 新品友好 / 流量分散」标签的商品
import fsp from 'node:fs/promises';
import { reverseKeywords, keywordVolume, ssCdpAlive, SS_CDP_BASE } from './sellersprite.mjs';
import { isExcludedProductRecord } from './ai.mjs';

export { reverseKeywords, keywordVolume };

// 关键词数据来自卖家精灵，需要它那个已登录的常驻 Chrome（9333）。
export async function keywordApiHealthy() {
  return ssCdpAlive();
}

export const TREND_SOURCE_BASE = SS_CDP_BASE;

// ---- 关键词相关性 ---------------------------------------------------------
// 反查会把别的东西混进来，分两类：
//   1. 泛流量词（gifts for men / christmas gifts）——搜索量大但与商品无关，季节性极强
//   2. 同品类但不同形态/品牌的词——例如手动辅食研磨器的反查结果里出现
//      「baby food blender / baby food processor / momcozy baby food maker」这类电动辅食机的词。
//      它们带量，但看它们的趋势会把别家商品的季节曲线算到这个商品头上。
//
// 判定不能只看「标题词重合度」：标题常常很短（"Skechers"、"Nikwax"），
// 好词（skechers non slip work shoes for women）重合度反而低。所以用多信号：
//   标题重合度 + 品牌/型号命中 + 反查自身给出的流量占比 + 商品形态词。

const GENERIC_WORDS = new Set([
  'gift', 'gifts', 'present', 'presents', 'christmas', 'xmas', 'holiday', 'birthday',
  'stocking', 'stuffer', 'stuffers', 'anniversary', 'valentine', 'valentines',
  'fathers', 'father', 'dad', 'husband', 'boyfriend', 'men', 'mens', 'man', 'women', 'womens',
  'for', 'him', 'her',
]);

const STOP_WORDS = new Set([
  'for', 'with', 'and', 'the', 'a', 'an', 'of', 'to', 'in', 'on', 'by', 'set', 'pack',
  'packs', 'piece', 'pieces', 'count', 'ct', 'size', 'sizes', 'new', 'best', 'premium',
  'quality', 'inch', 'inches', 'large', 'small', 'medium', 'xl', 'xxl',
]);

// 电商标题里的营销词，对判断「是不是同一个东西」没有区分度
const FILLER_WORDS = new Set([
  'included', 'includes', 'include', 'with', 'compatible', 'works', 'fit', 'fits', 'fitted',
  'designed', 'made', 'perfect', 'ideal', 'great', 'easy', 'quick', 'ultra', 'super',
  'upgraded', 'upgrade', 'version', 'style', 'color', 'colour', 'black', 'white', 'blue',
  'red', 'grey', 'gray', 'brown', 'beige', 'green', 'pink', 'clear', 'matte', 'glossy',
  'pack', 'packs', 'piece', 'pieces', 'count', 'oz', 'ounce', 'ounces', 'lb', 'lbs',
  'gallon', 'quart', 'cup', 'cups', 'liter', 'litre', 'ml', 'cm', 'mm', 'ft', 'in',
]);

function tokens(text) {
  return String(text || '')
    .toLowerCase()
    .replace(/[^a-z0-9\s]/g, ' ')
    .split(/\s+/)
    .filter((w) => w.length >= 3 && !STOP_WORDS.has(w));
}

// 关键词里的两字母词大多是有效信息（ac / rv / tv / pc / uv / 4k），
// 只有少数是纯虚词（in / on / of / to / by …，它们已经在 STOP_WORDS 里）。
const SHORT_NOISE = new Set(['oh', 'ok', 'ah', 'eh', 'um', 'uh', 'mm', 'xx', 'yy']);

// 关键词用：允许两字母实词
function keywordTokens(text) {
  return String(text || '')
    .toLowerCase()
    .replace(/[^a-z0-9\s]/g, ' ')
    .split(/\s+/)
    .filter((w) => (w.length >= 3 && !STOP_WORDS.has(w))
      || (w.length === 2 && !STOP_WORDS.has(w) && !SHORT_NOISE.has(w)));
}

// 商品标题的「核心词」：去掉填充词后的实词，只取前 8 个（标题后半段常是规格）
function coreTitleWords(title) {
  const ws = tokens(title).filter((w) => !FILLER_WORDS.has(w));
  return [...new Set(ws)].slice(0, 8);
}

// 关键词的实词（保留填充词，因为 "for women" 这类定语的词本身要参与判断）
function keywordWords(keyword) {
  return [...new Set(keywordTokens(keyword))];
}

// 词形归并：shoes/shoe、letters/letter、covers/cover、trays/tray
function stem(w) {
  if (w.length <= 4) return w;
  if (w.endsWith('ies') && w.length > 5) return w.slice(0, -3) + 'y';
  if (/(?:ches|shes|sses|xes|zes)$/.test(w)) return w.slice(0, -2);
  if (w.endsWith('ss')) return w;
  if (w.endsWith('s')) return w.slice(0, -1);
  return w;
}

const stemSet = (words) => new Set(words.map(stem));

// 关键词与商品标题的词元重合度（旧口径，只用于排序参考）。
export function relevanceScore(keyword, title) {
  const kt = new Set(tokens(keyword));
  const tt = tokens(title);
  if (!tt.length) return 0;
  let hit = 0;
  for (const w of new Set(tt)) if (kt.has(w)) hit++;
  return hit / Math.min(new Set(tt).size, 6);
}

// 电商里大量用缩写：「ac」= air conditioner、「hvac」= air conditioner、
// 「a/c」= air conditioner。这些两字母词被 tokens() 的 length>=3 过滤掉了，
// 会让「ac covers for outside」和「Air Conditioner Cover」判成零重叠。
// 这里把标题和关键词都先把缩写展开成同一种写法，再比。
const ABBREV = [
  [/\ba\s*\/\s*c\b/gi, 'air conditioner'],
  [/\bair\s*conditioner\b/gi, 'air conditioner'],
  [/\bairconditioner\b/gi, 'air conditioner'],
  [/\bhvac\b/gi, 'air conditioner'],
  [/(?<![a-z])ac(?![a-z])/gi, 'air conditioner'],
];

function expandAbbrev(text) {
  let s = String(text || '');
  for (const [re, to] of ABBREV) s = s.replace(re, to);
  return s;
}

// 关键词里有多少实词能对上商品标题（按词根，处理单复数与缩写）。
export function keywordOverlap(keyword, title) {
  const kw = stemSet(tokens(expandAbbrev(keyword)).filter((w) => !FILLER_WORDS.has(w)));
  if (!kw.size) return { hits: 0, total: 0, ratio: 0, matched: [] };
  const tt = stemSet(tokens(expandAbbrev(title)));
  const matched = [];
  for (const w of kw) if (tt.has(w)) matched.push(w);
  return { hits: matched.length, total: kw.size, ratio: matched.length / kw.size, matched };
}

// 品牌/型号命中：反查结果里带品牌名的词，几乎一定是对的词
// （skechers xxx、nikwax xxx、sawyer xxx、grayl xxx）。
// 商品对象里通常没有 brand 字段，从标题开头取：亚马逊标题以品牌开头，
// 但像 "The CulCan by Black Ice Cooling" 这种要取 "CulCan"。
export function brandFromTitle(title) {
  const raw = String(title || '').trim();
  if (!raw) return '';
  const beforeBy = raw.split(/\s+by\s+/i)[0];
  const words = beforeBy.split(/[\s,|:()\[\].\-–—]+/).filter(Boolean);
  // "The CulCan" → 跳过冠词取下一个
  const first = words.find((w) => !/^(the|a|an)$/i.test(w)) || '';
  if (first.length < 3) return '';
  if (STOP_WORDS.has(first.toLowerCase())) return '';
  return first;
}

export function brandHit(keyword, brand, title) {
  const b = String(brand || brandFromTitle(title) || '').toLowerCase().trim().split(/\s+/)[0];
  if (!b || b.length < 3) return false;
  return String(keyword || '').toLowerCase().includes(b);
}

// 竞品/品类相关词：反查会带出同类目竞品的词（GRAYL 的「life straw / sawyer squeeze」、
// 「lifestraw pitcher」）。这些不是这个商品自己的名字，但确实是同品类流量，
// 用来观察品类趋势有效——前提是它含一个「品类特征词」。
//
// 纯品牌名（lifestraw / katadyn / steripen）和一个品类词都没有的（lifestraw go 里的 go
// 不算），说明不了任何商品形态，当杂词丢掉。
// 西语/其它语种的词也在这里被排除（不在英文品类词表里）。
const CATEGORY_SIGNAL = new Set([
  'straw', 'straws', 'filter', 'filters', 'filtration', 'purifier', 'purifiers', 'purify',
  'bottle', 'bottles', 'pitcher', 'pitchers', 'squeeze', 'tablet', 'tablets', 'purification',
  'camping', 'backpacking', 'survival', 'emergency', 'hiking', 'outdoor', 'travel',
  'drinking', 'water', 'portable', 'gravity', 'pump', 'bag', 'bladder', 'canteen',
]);

function hasCategorySignal(keyword) {
  const kw = stemSet(keywordWords(expandAbbrev(keyword)));
  for (const w of kw) if (CATEGORY_SIGNAL.has(w) || CATEGORY_SIGNAL.has(w + 's')) return true;
  return false;
}

// 该关键词是否只是竞品品牌泛流量：不含本品类核心词，但含品类特征词。
function looksLikeCompetitorKeyword(keyword, title) {
  const kw = stemSet(keywordWords(expandAbbrev(keyword)));
  const head = stemSet(categoryHeadWords(title));
  for (const w of kw) if (head.has(w)) return false; // 已经是本品类词，不走这个分支
  return hasCategorySignal(keyword);
}

// 纯泛词（gifts for men / christmas presents ...）直接丢掉：
// 去掉泛词后不剩任何商品词，就说明这个词不是这个商品的词。
// 注意：判断「和标题有没有交集」必须用 keywordOverlap（含缩写展开与单复数），
// 不能用 relevanceScore——后者会因 ac/covers 之类的写法差异误判为零重叠。
export function isGenericKeyword(keyword, title) {
  const kt = keywordTokens(keyword);
  if (!kt.length) return true;
  const meaningful = kt.filter((w) => !GENERIC_WORDS.has(w));
  if (!meaningful.length) return true;
  // 和标题完全没有共同词元的，也不是这个商品的词
  return keywordOverlap(keyword, title).hits === 0;
}

// 只看「是不是纯礼物/节日词」——去掉泛词后一个实质词都不剩。
// 与 isGenericKeyword 的区别：这里不看标题，「christmas gifts for men」直接算泛词。
export function isGenericPure(keyword) {
  const kt = keywordTokens(keyword);
  if (!kt.length) return true;
  return kt.every((w) => GENERIC_WORDS.has(w));
}

// 形态冲突：关键词明确指向「另一种形态的商品」，而标题里既没有这种形态词、
// 又有互斥形态词。例如手工研磨器 vs 电动 blender/processor；
// 罩/套 vs 支架/挂架/置物架。
// 只在「标题自己就声明了另一种形态」时才判冲突，避免误杀。
const FORM_GROUPS = [
  { name: '电动/自动', words: ['blender', 'processor', 'electric', 'steamer', 'automatic'],
    conflictsWith: ['manual', 'hand', 'handheld', 'crank'] },
  { name: '支架/挂架', words: ['mount', 'holder', 'stand', 'bracket', 'rack'],
    conflictsWith: ['cover', 'case', 'bag', 'pouch', 'liner', 'sleeve'] },
  { name: '罩/套', words: ['cover', 'covers'],
    conflictsWith: ['mount', 'holder', 'bracket', 'rack'] },
];

function formConflict(keyword, title) {
  const kw = stemSet(keywordWords(keyword));
  const tt = stemSet(tokens(title));
  for (const group of FORM_GROUPS) {
    if (!group.words.some((w) => kw.has(stem(w)))) continue;
    // 标题里本来就有这一组词 → 同形态，不算冲突
    if (group.words.some((w) => tt.has(stem(w)))) continue;
    // 标题里是互斥形态 → 明确冲突
    if (group.conflictsWith.some((w) => tt.has(stem(w)))) return group.name;
  }
  return null;
}

// 商品「品类核心词」：标题里最有区分度的名词。用来判断关键词是不是在说这类东西。
// 做法：去掉品牌、填充词、以及「通用大类词」（food / baby / water / home 这种
// 几乎每个词都带的），剩下的就是真正的品类词（mill、cover、bidet sprayer、tray）。
const TOO_GENERIC_HEAD = new Set([
  'baby', 'food', 'water', 'home', 'kitchen', 'bath', 'bathroom', 'travel', 'small', 'large',
  'heavy', 'duty', 'new', 'old', 'vintage', 'antique', 'custom', 'personal', 'portable',
  'outdoor', 'indoor', 'outside', 'inside', 'premium', 'pro', 'plus', 'mini', 'max', 'super',
  'set', 'kit', 'multi', 'all', 'and', 'for', 'the',
]);

export function categoryHeadWords(title) {  const brandStem = stem(String(brandFromTitle(title) || '').toLowerCase());
  const ws = tokens(expandAbbrev(title))
    .filter((w) => !FILLER_WORDS.has(w) && !TOO_GENERIC_HEAD.has(w) && stem(w) !== brandStem);
  return [...new Set(ws.map(stem))];
}

// 关键词是否命中商品的品类核心词之一。
function hitsCategoryHead(keyword, title) {
  const head = new Set(categoryHeadWords(title));
  if (!head.size) return true; // 标题太短/全是通用词：不拿它当依据，放行
  const kw = stemSet(keywordWords(expandAbbrev(keyword)));
  for (const w of kw) if (head.has(w)) return true;
  return false;
}

// 综合相关性判定。
//
// 实测数据告诉我们两件事：
//  1) 反查的 traffic_pct 不能当相关性依据——正确的核心词大量是 0 流量
//     （under sink organizer、toilet seats、pull out drawers for cabinets 全是 0）。
//  2) 只看词重合比例会误杀短标题商品的好词（"Lock Laces" 下的 elastic shoe laces）。
//
// 所以口径是「能不能对到商品的品类核心词」：
//   - 泛词（去掉泛词后不剩东西）→ 丢
//   - 品牌命中 → 留
//   - 命中商品品类核心词（mill / cover / bidet sprayer …）→ 留
//   - 关键词与标题只有「通用大类词」重合（baby food blender 对 baby food mill）→ 丢：
//     这是同大类下的另一种商品，它的趋势曲线不能算到这个商品头上
//   - 标题太短、提不出品类词 → 只要与标题有任何实词重合就留
export function judgeKeyword(row, product) {
  const keyword = String(row.keyword || '');
  const title = String(product?.title || '');
  const brand = String(product?.brand || '');
  if (row.searches == null) return { keep: false, why: '无搜索量', relevance: 0 };
  if (!keywordTokens(keyword).length) return { keep: false, why: '无有效词元', relevance: 0 };

  const hasBrand = brandHit(keyword, brand, title);
  const ov = keywordOverlap(keyword, title);
  const relevance = Math.round(Math.max(ov.ratio, hasBrand ? 0.5 : 0) * 100) / 100;

  // 纯泛词：去掉 gift/christmas/him 这类之后一个词不剩
  if (isGenericPure(keyword)) return { keep: false, why: '泛词（礼物/节日向）', relevance: 0 };

  if (hasBrand) return { keep: true, relevance, why: '', overlap: ov, brand: true };

  const head = categoryHeadWords(title);
  if (head.length) {
    if (hitsCategoryHead(keyword, title)) return { keep: true, relevance, why: '', overlap: ov };
    // 没有命中品类核心词：
    //  - 有形态冲突 → 明确是另一种商品
    //  - 像同品类竞品词（life straw / sawyer squeeze）→ 保留，它反映品类流量
    //  - 否则只要和标题还有实词重合，说明是同一大类下的细分说法，保留
    const conflict = formConflict(keyword, title);
    if (conflict) return { keep: false, why: `形态不符（${conflict}）`, relevance: 0, overlap: ov };
    if (looksLikeCompetitorKeyword(keyword, title)) {
      return { keep: true, relevance: relevance * 0.8, why: '', overlap: ov, competitor: true };
    }
    if (ov.hits > 0) return { keep: true, relevance: relevance * 0.6, why: '', overlap: ov, loose: true };
    return { keep: false, why: '与商品品类无关', relevance: 0, overlap: ov };
  }

  // 标题提不出品类词（很短或全是通用词）：用最宽松口径
  if (ov.hits > 0) return { keep: true, relevance, why: '', overlap: ov };
  return { keep: false, why: '与商品无词元交集', relevance: 0, overlap: ov };
}

// 过滤 + 排序：先按相关性，再按搜索量。
export function filterRelevantKeywords(rows, title, product = null) {
  const p = { ...(product || {}), title };
  const kept = [];
  const dropped = [];
  for (const r of rows) {
    const j = judgeKeyword(r, p);
    if (!j.keep) { dropped.push({ ...r, why: j.why }); continue; }
    // 分三档，选中时高档次先满足：
    //   0 = 品牌词（grayl xxx / luxe bidet / foods mill）——最贴这个商品
    //   1 = 品类核心词命中（air conditioner cover / bidet sprayer）
    //   2 = 同品类竞品词 / 只靠大类词重合的宽泛词（比本品词更容易串到别的商品）
    let tier;
    if (j.brand) tier = 0;
    else if (j.overlap?.hits > 0) tier = 1;
    else tier = 2;
    kept.push({ ...r, relevance: j.relevance, tier });
  }
  // 先按档位，再按搜索量降序。
  // 不要按 relevance 排：relevance 是「词重合比例」，短词重合 1 个就 1.0，
  // 会把既短又没量的词顶到前面，挤掉真正的大词。
  kept.sort((a, b) => (a.tier - b.tier) || ((b.searches || 0) - (a.searches || 0)));
  return { kept, dropped };
}

// ---- 挑商品 ---------------------------------------------------------------

const GOOD_TAGS = new Set(['high_margin', 'new_product_friendly', 'distributed_traffic']);
const GOOD_REGIONS = new Set(['blue_ocean', 'niche']);
// 红海和死海默认不追，但带上这些好标签时同样值得看——红海是高需高竞争、
// 死海是低需低竞争，两者都可能有「利润厚 + 新品能冒头」的细分。
const LABELED_REGIONS = new Set(['red_ocean', 'dead_sea']);

// 一个市场是否值得追：蓝海、利基，或红海/死海里带上面三个标签之一。
export function isWorthTracking(market) {
  if (!market) return false;
  const region = market.region || '';
  if (GOOD_REGIONS.has(region)) return true;
  if (LABELED_REGIONS.has(region)) {
    return (market.tags || []).some((t) => GOOD_TAGS.has(t.code));
  }
  return false;
}

// 从一份 .amazon.json 里挑出所有值得追的商品（按 ASIN 去重）。
// 已排除品类（衣服/裤子/鞋子/帽子/液体制剂等）不进趋势。
export function pickTrackableProducts(result) {
  const seen = new Set();
  const out = [];
  for (const need of result.needs || []) {
    for (const p of need.products || []) {
      if (!p.asin || seen.has(p.asin)) continue;
      if (isExcludedProductRecord(p, need.need)) continue;
      const markets = (p.marketZone?.items || []).filter((m) => isWorthTracking(m));
      if (!markets.length) continue;
      seen.add(p.asin);
      out.push({ product: p, markets });
    }
  }
  return out;
}

// ---- 季节性分类 -----------------------------------------------------------
// 卖家精灵已经用「同月跨年平均后 峰值/谷底」算了 seasonality：
//   >=5 strong（强季节）、>=2 medium（有季节）、<2 flat（平稳）

export function seasonClass(vol) {
  const s = String(vol?.season_strength || 'unknown');
  if (s === 'strong' || s === 'medium') return 'seasonal';
  if (s === 'flat') return 'non_seasonal';
  return 'unknown';
}

const SEASON_LABEL = {
  seasonal: '季节性商品',
  non_seasonal: '非季节性商品',
  unknown: '趋势数据不足',
};

// ---- 主流程 ---------------------------------------------------------------

// track：一份已经做好市场验证的 .amazon.json 内容。
// 返回一个可以整体存盘的趋势报告对象。
export async function buildSearchTrend(result, docName, { onProgress = () => {}, maxProducts = 12, maxKeywordsPerProduct = 6, shouldStop = () => false } = {}) {
  const trackable = pickTrackableProducts(result);
  if (!trackable.length) {
    throw new Error('这份结果里没有符合条件（蓝海 / 利基 / 红海带高毛利·新品友好·流量分散）的商品，请先做市场验证');
  }

  const picked = trackable.slice(0, maxProducts);
  const total = picked.length;
  const products = [];

  for (let i = 0; i < picked.length; i++) {
    // 用户停了 trend 阶段：不再反查、不再查量，已完成的商品照常存盘
    if (shouldStop()) { onProgress({ phase: 'stopped', current: i, total }); break; }
    const { product: p, markets } = picked[i];
    onProgress({ phase: 'reverse', current: i + 1, total, product: p.title || p.asin });

    let names = [];
    let dropped = [];
    try {
      const rev = await reverseKeywords(p.asin);
      // 反查会带出泛词和别的商品的词，按「精确度 + 品牌命中 + 流量占比」综合过滤
      const { kept, dropped: dp } = filterRelevantKeywords(
        rev.all_keywords || [], p.title || '', { brand: p.brand || '' },
      );
      dropped = dp.slice(0, 12).map((k) => ({ keyword: k.keyword, searches: k.searches, why: k.why }));
      names = kept.slice(0, maxKeywordsPerProduct).map((k) => k.keyword);
      if (!names.length) throw new Error(`反查到 ${(rev.all_keywords || []).length} 个词，过滤后没有与商品相关的关键词`);
    } catch (e) {
      onProgress({ phase: 'reverse-error', product: p.title || p.asin, message: String(e.message || e) });
      products.push({
        asin: p.asin, title: p.title, href: p.href, img: p.img, price: p.price,
        markets, keywords: [], seasonClass: 'unknown', error: String(e.message || e), droppedKeywords: dropped,
      });
      continue;
    }

    const keywords = [];
    for (let j = 0; j < names.length; j++) {
      if (shouldStop()) { onProgress({ phase: 'stopped', current: i + 1, total }); break; }
      const kw = names[j];
      onProgress({ phase: 'volume', current: i + 1, total, product: p.title || p.asin, keyword: kw, kwIndex: j + 1, kwTotal: names.length });
      try {
        const v = await keywordVolume(kw);
        keywords.push({
          keyword: v.keyword || kw,
          keyword_cn: v.keyword_cn || '',
          monthly_search: v.monthly_search ?? null,
          monthly_purchase: v.monthly_purchase ?? null,
          purchase_rate: v.purchase_rate ?? null,
          products: v.products ?? null,
          supply_demand_ratio: v.supply_demand_ratio ?? null,
          bid: v.bid ?? null,
          trend_yoy: v.trend_yoy ?? null,
          trend_direction: v.trend_direction || 'unknown',
          seasonality: v.seasonality ?? null,
          season_strength: v.season_strength || 'unknown',
          peak_month_label: v.peak_month_label || '',
          month_index: v.month_index || [],
          trends: v.trends || [],
        });
      } catch (e) {
        // 单个词失败不影响整体
      }
    }

    // 商品层级：用搜索量最大的「相关」词代表它的季节性，避免小词的数据缺口误判。
    // 相关性已经在上面过滤过，这里只按搜索量取最大的。
    const main = [...keywords].sort((a, b) => (b.monthly_search || 0) - (a.monthly_search || 0))[0];
    products.push({
      asin: p.asin, title: p.title, href: p.href, img: p.img, price: p.price, rating: p.rating,
      markets: markets.map((m) => ({
        market_name: m.market_name, region: m.region, region_label: m.region_label,
        tags: (m.tags || []).map((t) => ({ code: t.code, label: t.label, tone: t.tone })),
      })),
      keywords,
      droppedKeywords: dropped,
      seasonClass: seasonClass(main),
      seasonStrength: main?.season_strength || 'unknown',
      seasonality: main?.seasonality ?? null,
      peakMonthLabel: main?.peak_month_label || '',
      totalMonthlySearch: keywords.reduce((n, k) => n + (k.monthly_search || 0), 0),
    });
  }

  const report = {
    docName,
    source: result.source || '',
    generatedAt: new Date().toLocaleString('zh-CN', { hour12: false }),
    criteria: '蓝海区 / 利基区，或红海·死海区带「高毛利 / 新品友好 / 流量分散」标签',
    products,
    summary: summarize(products),
  };
  onProgress({ phase: 'done', total });
  return report;
}

// 汇总：总量、季节性分组、跨商品的关键词趋势
export function summarize(products) {
  const groups = { seasonal: [], non_seasonal: [], unknown: [] };
  for (const p of products) (groups[p.seasonClass] || groups.unknown).push(p.asin);

  // 所有关键词按月汇总（同一个月多个词的搜索量相加），用于画总趋势线
  const byMonth = new Map();
  for (const p of products) {
    for (const k of p.keywords) {
      for (const t of k.trends || []) {
        if (!t.month || t.search == null) continue;
        byMonth.set(t.month, (byMonth.get(t.month) || 0) + t.search);
      }
    }
  }
  const overallTrend = [...byMonth.entries()]
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([month, search]) => ({ month, search }));

  const allKeywords = products.flatMap((p) => p.keywords);
  const withSearch = allKeywords.filter((k) => k.monthly_search);

  return {
    productCount: products.length,
    keywordCount: allKeywords.length,
    totalMonthlySearch: allKeywords.reduce((n, k) => n + (k.monthly_search || 0), 0),
    avgPurchaseRate: withSearch.length
      ? Math.round(withSearch.reduce((n, k) => n + (k.purchase_rate || 0), 0) / withSearch.length * 100) / 100
      : null,
    groups: {
      seasonal: { label: SEASON_LABEL.seasonal, count: groups.seasonal.length, asins: groups.seasonal },
      non_seasonal: { label: SEASON_LABEL.non_seasonal, count: groups.non_seasonal.length, asins: groups.non_seasonal },
      unknown: { label: SEASON_LABEL.unknown, count: groups.unknown.length, asins: groups.unknown },
    },
    overallTrend,
  };
}

// 趋势报告存到 amazon-products 下的同名 .trend.json
// 选词配额：既要有「这个商品自己的词」（品牌/型号词，排名最容易、转化最高），
// 也要有「品类大词」（搜索量最大，代表品类需求规模）。纯品牌词看趋势会偏，
// 纯品类大词又可能串到同品类的别家形态（净水杯选成吸管式）。
//
// 规则：前 60% 给本品词（品牌词 + 品类核心词按搜索量排），
// 剩下给品类大词。品类大词不够时用竞品词补齐。
export function pickTopKeywords(kept, n = 6) {
  const brandTier = kept.filter((k) => k.tier === 0);
  const catTier = kept.filter((k) => k.tier === 1);
  const looseTier = kept.filter((k) => k.tier === 2);
  const ownQuota = Math.ceil(n * 0.6);
  const picked = [];
  const used = new Set();

  const take = (list, limit) => {
    for (const k of list) {
      if (picked.length >= limit) break;
      const key = String(k.keyword).toLowerCase();
      if (used.has(key)) continue;
      used.add(key);
      picked.push(k);
    }
  };

  // 1) 本品词配额（品牌词优先，再品类核心词，各按搜索量）
  take(brandTier, ownQuota);
  take(catTier, ownQuota);
  // 2) 剩下的位置给品类大词（通常搜索量最大）
  take(catTier, n);
  // 3) 还缺就用品牌词/竞品词补
  take(brandTier, n);
  take(looseTier, n);
  return picked.slice(0, n);
}

// ---- 按当前规则重选关键词（用于更新历史报告）------------------------------
// 老报告的选词口径有问题：它先按「相关度」排序再按搜索量，结果选出一堆
// 竞品品牌词（toto bidet toilet seat / momcozy baby food maker），
// 把真正的大词（toilet seat 312808 / food mill 72756）挤掉了。
//
// 新口径：先过相关性（judgeKeyword），再按配额选词（本品词 + 品类大词）。
// 有反查全量数据时，直接从全量重选（老选词只当数据来源，不当结论）；
// 没有反查数据时，只能对现有选词做「留/删」判断。
//
// 返回 { keywords, removed, added, needFetch }
export function reselectKeywords(product, reverseRows, { maxKeywordsPerProduct = 6 } = {}) {
  const title = product.title || '';
  const brand = brandFromTitle(title);
  const existing = new Map((product.keywords || []).map((k) => [String(k.keyword).toLowerCase(), k]));

  if (reverseRows?.length) {
    // 有反查全量：从里面按新规则重选
    const { kept } = filterRelevantKeywords(reverseRows, title, { brand });
    const picked = pickTopKeywords(kept, maxKeywordsPerProduct);
    const next = [];
    const added = [];
    for (const r of picked) {
      const key = String(r.keyword).toLowerCase();
      const old = existing.get(key);
      if (old) {
        next.push(old);
      } else {
        // 新入选、报告里没有完整数据的词，标出来由调用方补采
        next.push({ keyword: r.keyword, monthly_search: r.searches, relevance: r.relevance, _needsData: true });
        added.push({ keyword: r.keyword, searches: r.searches, relevance: r.relevance });
      }
    }
    const keptKeys = new Set(next.map((k) => String(k.keyword).toLowerCase()));
    const removed = [...existing.values()]
      .filter((k) => !keptKeys.has(String(k.keyword).toLowerCase()))
      .map((k) => ({ keyword: k.keyword, searches: k.monthly_search, why: '本轮未入选（按相关性+配额择优）' }));
    return {
      keywords: next,
      removed,
      added,
      needFetch: added.length > 0,
      keptCount: next.length,
      removedCount: removed.length,
      mode: 'full-reselect',
    };
  }

  // 没有反查数据：只做留/删判断
  const existingRows = [...existing.values()].map((k) => ({
    keyword: k.keyword,
    searches: k.monthly_search,
    traffic_pct: k.traffic_pct,
  }));
  const judged = filterRelevantKeywords(existingRows, title, { brand });
  const keptKeywords = judged.kept.map((k) => existing.get(String(k.keyword).toLowerCase())).filter(Boolean);
  const removed = judged.dropped.map((k) => ({ keyword: k.keyword, searches: k.searches, why: k.why }));
  return {
    keywords: keptKeywords,
    removed,
    added: [],
    needFetch: false,
    keptCount: keptKeywords.length,
    removedCount: removed.length,
    mode: 'filter-only',
  };
}

export async function saveTrendReport(cfg, docName, report, outPathFn) {
  const name = docName.replace(/\.amazon\.json$/i, '.trend.json');
  const file = await outPathFn(cfg, 'amazon-products', name);
  await fsp.writeFile(file, JSON.stringify(report, null, 2), 'utf8');
  return name;
}

export async function loadTrendReport(file) {
  return JSON.parse(await fsp.readFile(file, 'utf8'));
}
