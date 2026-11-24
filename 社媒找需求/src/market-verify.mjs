// 市场验证：给每个选出的亚马逊商品定位最具体的类目名，然后直接查
// 「家居选品」项目的市场区数据库（data/markets.db，SQLite）。
//
// 以前要调 8501 服务的 HTTP 接口；现在家居选品项目就在隔壁目录，
// 直接用 node:sqlite 读同一个库（src/market-db.mjs），服务不用启动。
import { sleep } from './cdp.mjs';
import { fetchCategories } from './amazon.mjs';
import { queryMarketZone, marketDbHealthy, marketDbInfo, homeDbPath } from './market-db.mjs';

export { marketDbHealthy };

// 给面板显示用的市场库信息（路径 + 覆盖市场数）
export function marketDbStatus(cfg) {
  return marketDbInfo(cfg);
}

export { homeDbPath };

// Collect the leaf category for every product by reading Amazon's own
// breadcrumb (accurate), falling back to the model only when a page has no
// breadcrumb. Writes `product.amazonCategory` and `product.categoryPath`.
export async function resolveCategories(cfg, ai, chatFn, products, { onProgress = () => {} } = {}) {
  const asins = [...new Set(products.map((p) => p.asin).filter(Boolean))];
  const map = new Map();

  if (asins.length) {
    onProgress({ phase: 'category', message: `抓取 ${asins.length} 个商品的亚马逊类目` });
    const cats = await fetchCategories(cfg, asins, {
      onProgress: (p) => onProgress({ phase: 'category', message: `类目 ${p.index}/${p.total} ${p.asin}` }),
    });
    for (const [asin, v] of cats) map.set(asin, v);
  }

  let modelFallbacks = 0;
  for (const p of products) {
    const v = map.get(p.asin);
    if (v?.found && v.leaf) {
      p.amazonCategory = v.leaf;
      p.categoryPath = v.path.join(' > ');
      p.categorySource = 'amazon-breadcrumb';
      continue;
    }
    // No breadcrumb: ask the model, but mark it clearly as an estimate.
    try {
      const inferred = await inferCategory(ai, chatFn, p);
      if (inferred) {
        p.amazonCategory = inferred;
        p.categoryPath = '';
        p.categorySource = 'model-estimate';
        modelFallbacks++;
      }
    } catch {}
    if (!p.amazonCategory) {
      p.amazonCategory = p.keyword || '';
      p.categorySource = 'none';
    }
  }
  return { fetched: map.size, modelFallbacks };
}

// When several markets share the same leaf name, pick the one whose parent path
// best matches the product's own breadcrumb / title.
export function pickBestMarket(items, product) {
  if (items.length <= 1) return items[0];
  const hay = [
    product.categoryPath || '',
    product.title || '',
    product.amazonCategory || '',
    product.keyword || '',
  ].join(' ').toLowerCase();

  let best = items[0];
  let bestScore = -1;
  for (const it of items) {
    const path = String(it.market_path || it.market_locale_path || '').toLowerCase();
    // score by how many path segments appear in the product context
    const segs = path.split('/').map((s) => s.trim()).filter((s) => s.length >= 3);
    let score = 0;
    for (const s of segs) if (hay.includes(s)) score++;
    if (score > bestScore) { bestScore = score; best = it; }
  }
  return best;
}

// 查一个市场名。返回 {match_type, total, items, area_context}，查不到返回 null。
export async function queryZone(cfg, name, { limit = 5 } = {}) {
  try {
    const r = queryMarketZone(cfg, name, { limit });
    if (!r || !r.items?.length) return null;
    return r;
  } catch {
    return null;
  }
}

// Ask the model for the single most specific Amazon browse category of a
// product. We only need a name to search the market DB with, so one short call
// per product is enough.
export async function inferCategory(ai, chatFn, product) {
  const prompt = `给下面这个亚马逊商品，判断它在亚马逊上所属的**最下层细分类目名称**（英文，名词短语，2-5 个词）。

只输出类目名，不要解释、不要引号、不要标点结尾。

商品标题：${product.title}
搜索关键词：${product.keyword || ''}
${product.price ? `价格：${product.price}` : ''}

示例格式：
Travel Pillows
Butter Dishes
Shower Curtains & Liners`;

  const { content } = await chatFn(ai, [
    { role: 'system', content: '你是亚马逊类目专家，只回答类目名称本身。' },
    { role: 'user', content: prompt },
  ]);
  const cleaned = String(content || '')
    .split('\n')[0]
    .replace(/^["'`]+|["'`]+$/g, '')
    .replace(/[.。;；]$/, '')
    .trim();
  return cleaned || '';
}

// Full pass over an Amazon result set: attach market-zone info to every product.
// Uses Amazon's own breadcrumb category (accurate) instead of guessing.
export async function verifyMarkets(cfg, ai, chatFn, result, { onProgress = () => {}, limit = 5 } = {}) {
  if (!marketDbHealthy(cfg)) {
    throw new Error(`市场区数据库不可用（${homeDbPath(cfg)}）。请确认「家居选品」项目在隔壁目录且已采集过市场数据`);
  }

  const needs = result.needs || [];
  const allProducts = needs.flatMap((n) => n.products || []);
  const total = allProducts.length;
  if (!total) { result.verifiedAt = new Date().toLocaleString('zh-CN', { hour12: false }); return result; }

  // 1) resolve real Amazon categories for every product
  const catStats = await resolveCategories(cfg, ai, chatFn, allProducts, { onProgress });

  // 2) look each leaf category up in the market-zone DB
  let done = 0;
  for (const p of allProducts) {
    done++;
    onProgress({ phase: 'verify', current: done, total, product: p.title || p.asin });

    // Leaf names like "Towels" exist under many parents (golf / yoga / camping
    // / dental). Try the full breadcrumb path first so the lookup is unambiguous,
    // then fall back to the leaf name alone.
    // 注意：亚马逊面包屑是 "A > B > C"，而市场库的 market_path 是 "A / B / C"，
    // 这里必须把分隔符转成库里的形式，否则完整路径查询永远零命中。
    const names = [];
    if (p.categoryPath) names.push(p.categoryPath.replace(/\s*>\s*/g, ' / '));
    if (p.amazonCategory) names.push(p.amazonCategory);
    if (p.keyword) names.push(p.keyword);

    let hit = null;
    let usedName = '';
    for (const name of [...new Set(names.filter(Boolean))]) {
      const r = await queryZone(cfg, name, { limit });
      if (!r || !r.items?.length) { await sleep(100); continue; }
      // a full-path query should narrow to one market; if a leaf-name query
      // returns many unrelated markets, keep only the single best match
      const items = r.match_type === 'exact' && r.items.length > 1
        ? [pickBestMarket(r.items, p)]
        : r.items;
      if (items.length) { hit = { ...r, items }; usedName = name; break; }
      await sleep(100);
    }

    p.marketZone = hit ? {
      query: usedName,
      matchType: hit.match_type,
      total: hit.total,
      ambiguous: hit.items.length > 1,
      items: (hit.items || []).slice(0, 3),
      areaContext: hit.area_context || null,
      checkedAt: new Date().toLocaleString('zh-CN', { hour12: false }),
    } : {
      query: names[0] || '',
      matchType: 'none',
      total: 0,
      items: [],
      areaContext: null,
      checkedAt: new Date().toLocaleString('zh-CN', { hour12: false }),
    };
  }

  result.categoryStats = catStats;
  result.verifiedAt = new Date().toLocaleString('zh-CN', { hour12: false });
  onProgress({ phase: 'done', total });
  return result;
}
