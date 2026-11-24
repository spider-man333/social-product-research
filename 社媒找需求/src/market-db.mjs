// 市场区数据库直读：打开「家居选品」项目的 data/markets.db（SQLite），
// 直接复刻原 8501 服务 /api/market_zone 的查询逻辑。
//
// 以前市场验证要把类目名 POST 给 127.0.0.1:8501，现在家居选品项目就在隔壁
// 目录，Node 24 自带 node:sqlite，直接读同一个数据库文件即可——服务不用启动，
// 也没有 HTTP 一层。数据库以只读方式打开，和看板服务（若在跑）互不干扰。
import fs from 'node:fs';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { ROOT } from './config.mjs';

// 「家居选品」项目根目录。config.json 里可用 homeDir 覆盖。
export function homeDir(cfg) {
  return path.resolve(ROOT, cfg?.homeDir || '../家居选品');
}
// 家居选品的数据目录（deepdive / ss_reviews / reverse_cache 等缓存都在这里，
// 两个项目共用同一份采集缓存，谁采过一次另一个直接用）。
export function homeDataDir(cfg) {
  return path.join(homeDir(cfg), 'data');
}
export function homeDbPath(cfg) {
  return path.join(homeDataDir(cfg), 'markets.db');
}

let _db = null;
let _dbPath = '';

function openDb(cfg) {
  const p = homeDbPath(cfg);
  if (_db && _dbPath === p) return _db;
  if (_db) { try { _db.close(); } catch {} _db = null; }
  if (!fs.existsSync(p)) return null;
  _db = new DatabaseSync(p, { readOnly: true });
  _dbPath = p;
  return _db;
}

// 健康检查：数据库存在且市场表有数据。
export function marketDbHealthy(cfg) {
  try {
    const db = openDb(cfg);
    if (!db) return false;
    const row = db.prepare('SELECT COUNT(*) AS n FROM market_classifications').get();
    return Number(row?.n || 0) > 0;
  } catch {
    return false;
  }
}

// 给面板显示用的信息（路径 + 覆盖了多少市场）。
export function marketDbInfo(cfg) {
  const p = homeDbPath(cfg);
  try {
    const db = openDb(cfg);
    if (!db) return { path: p, markets: 0, classified: 0, ok: false };
    const m = db.prepare('SELECT COUNT(*) AS n FROM markets').get();
    const c = db.prepare('SELECT COUNT(*) AS n FROM market_classifications').get();
    return { path: p, markets: Number(m?.n || 0), classified: Number(c?.n || 0), ok: true };
  } catch (e) {
    return { path: p, markets: 0, classified: 0, ok: false, error: String(e.message || e) };
  }
}

function num(v) {
  return v == null ? null : Number(v);
}

// 和 Python 版完全一致的查询：名称精确 > 名称模糊 > 路径模糊，
// 同名市场按四象限分区排序（蓝海 → 利基 → 红海 → 死海）。
// 返回 {query, match_type, total, items, area_context, note}。
export function queryMarketZone(cfg, name, { limit = 10 } = {}) {
  const db = openDb(cfg);
  if (!db) throw new Error(`市场区数据库不存在（${homeDbPath(cfg)}）。请确认「家居选品」项目在隔壁目录且已采集过市场数据`);
  name = String(name || '').trim();
  if (!name) throw new Error('缺少 name 参数（细分市场名称、路径片段或 market_id）');
  const cap = Math.min(Math.max(1, Number(limit) || 10), 50);
  const needle = `%${name}%`;
  const sql = `SELECT m.market_id, m.market_name, m.market_path, m.market_locale_path,
                m.area_key, m.area_name,
                c.region, c.region_label, c.segment, c.formula, c.x, c.y, c.vetoed, c.tags_json,
                json_extract(m.values_json, '$.monthly_sales'),
                json_extract(m.values_json, '$.avg_price'),
                json_extract(m.values_json, '$.product_count'),
                json_extract(m.values_json, '$.avg_review_count'),
                json_extract(m.values_json, '$.return_rate'),
                json_extract(m.values_json, '$.gross_margin')
            FROM markets m JOIN market_classifications c ON c.market_id = m.id
            WHERE m.market_name = ? OR m.market_name LIKE ? OR m.market_locale_path LIKE ?
               OR m.market_id = ? OR m.market_path LIKE ?
            ORDER BY CASE WHEN m.market_name = ? THEN 0 WHEN m.market_name LIKE ? THEN 1 ELSE 2 END,
                CASE c.region WHEN 'blue_ocean' THEN 0 WHEN 'niche' THEN 1
                    WHEN 'red_ocean' THEN 2 WHEN 'dead_sea' THEN 3 ELSE 4 END,
                m.market_name LIMIT ?`;
  const rows = db.prepare(sql).all(name, needle, needle, name, needle, name, name, cap);

  const exactRows = rows.filter((r) => r.market_name === name);
  const matchType = exactRows.length ? 'exact' : 'fuzzy';
  const finalRows = exactRows.length ? exactRows : rows;

  const metricKeys = ['monthly_sales', 'avg_price', 'product_count', 'avg_review_count', 'return_rate', 'gross_margin'];
  const items = finalRows.map((r) => ({
    market_id: r.market_id,
    market_name: r.market_name,
    market_path: r.market_path,
    market_locale_path: r.market_locale_path,
    area_key: r.area_key,
    area_name: r.area_name,
    region: r.region,
    region_label: r.region_label,
    segment: r.segment,
    formula: r.formula,
    x: r.x,
    y: r.y,
    vetoed: Boolean(Number(r.vetoed)),
    tags: JSON.parse(r.tags_json || '[]'),
    metrics: {
      monthly_sales: num(r[13]),
      avg_price: num(r[14]),
      product_count: num(r[15]),
      avg_review_count: num(r[16]),
      return_rate: num(r[17]),
      gross_margin: num(r[18]),
    },
  }));

  // 涉及到的市场区概览（该区的四象限分布），和 Python 版一致
  const areaPayloads = new Map();
  for (const row of db.prepare('SELECT area_key, payload_json FROM market_areas').all()) {
    try { areaPayloads.set(row.area_key, JSON.parse(row.payload_json || '{}')); } catch {}
  }
  const areaContext = {};
  for (const key of [...new Set(items.map((i) => i.area_key).filter(Boolean))]) {
    const area = areaPayloads.get(key) || {};
    const summary = area.summary || {};
    areaContext[key] = {
      area_key: key,
      name: area.name || '',
      locale: area.locale || '',
      market_count: area.market_count,
      region_counts: summary.region_counts || {},
    };
  }

  return {
    query: name,
    match_type: matchType,
    total: items.length,
    items,
    area_context: areaContext,
    note: 'region 为四象限分区（blue_ocean 蓝海 / niche 利基 / red_ocean 红海 / dead_sea 死海），' +
          '坐标与分区均按所属市场区（一级类目）内部分布计算',
  };
}

// 商品库查询：本地有没有采过这个 ASIN 所在市场的商品行。
export function lookupProduct(cfg, asin) {
  const db = openDb(cfg);
  if (!db) return null;
  try {
    const row = db.prepare(
      `SELECT p.*, m.market_name, m.market_path, m.market_locale_path, m.area_name
       FROM products p LEFT JOIN markets m ON m.market_id = p.market_id
       WHERE upper(p.asin) = ? LIMIT 1`,
    ).get(String(asin).toUpperCase());
    if (!row) return null;
    const meta = db.prepare('SELECT * FROM product_markets WHERE market_id = ?').get(row.market_id);
    return { ...row, market_meta: meta || null };
  } catch {
    return null;
  }
}

// 本地市场分位（价格 / 月销量 / 评论数）。没有该市场的统计时返回空对象。
export function marketDistribution(cfg, marketId) {
  const db = openDb(cfg);
  if (!db || !marketId) return {};
  try {
    const out = {};
    for (const r of db.prepare(
      'SELECT metric, p25, p50, p75 FROM product_stats WHERE market_id = ?',
    ).all(marketId)) {
      if (['price', 'monthly_sales', 'review_count'].includes(r.metric)) {
        out[r.metric] = { p25: num(r.p25), p50: num(r.p50), p75: num(r.p75) };
      }
    }
    return out;
  } catch {
    return {};
  }
}

// ============ 运营计划页面用的查询（对应老家居选品看板的 /api/*）============

// 按 ASIN 或标题/品牌片段查商品，返回 ASIN + market_id，用于直接打开运营计划。
// 对应 /api/product_lookup。
export function productLookup(cfg, q) {
  const db = openDb(cfg);
  if (!db) return { items: [], count: 0, query: q };
  const term = String(q || '').trim();
  if (!term) return { items: [], count: 0, query: term };
  let rows = [];
  try {
    if (term.length === 10 && /^[A-Za-z0-9]+$/.test(term)) {
      rows = db.prepare(
        `SELECT asin, title, brand, price, monthly_sales, market_id, image_url
         FROM products WHERE upper(asin) = ? LIMIT 1`,
      ).all(term.toUpperCase());
    } else {
      const like = `%${term}%`;
      rows = db.prepare(
        `SELECT asin, title, brand, price, monthly_sales, market_id, image_url
         FROM products WHERE title LIKE ? OR brand LIKE ?
         ORDER BY monthly_sales DESC LIMIT 20`,
      ).all(like, like);
    }
  } catch {
    rows = [];
  }
  const items = rows.map((r) => ({ ...r }));
  const mids = [...new Set(items.map((r) => r.market_id).filter(Boolean))];
  const nameMap = new Map();
  if (mids.length) {
    const ph = mids.map(() => '?').join(',');
    try {
      for (const m of db.prepare(
        `SELECT market_id, market_name FROM product_markets WHERE market_id IN (${ph})`,
      ).all(...mids)) nameMap.set(m.market_id, m.market_name);
    } catch { /* ignore */ }
  }
  for (const it of items) it.market_name = nameMap.get(it.market_id) || '';
  return { items, count: items.length, query: term };
}

// 同一变体家族（按 ASIN 集合查商品行）。对应 /api/family。
export function familyRows(cfg, asins) {
  const db = openDb(cfg);
  if (!db) return { items: [], count: 0, requested: asins };
  const targets = [...new Set((asins || []).map((a) => String(a || '').trim().toUpperCase()).filter(Boolean))];
  if (!targets.length) return { items: [], count: 0, requested: [] };
  const ph = targets.map(() => '?').join(',');
  let rows = [];
  try {
    rows = db.prepare(
      `SELECT asin, title, brand, image_url, price, rating, review_count,
              monthly_sales, revenue, profit, available_days, variations, market_id
       FROM products WHERE upper(asin) IN (${ph})`,
    ).all(...targets);
  } catch {
    rows = [];
  }
  const items = rows.map((r) => ({ ...r }));
  const mids = [...new Set(items.map((r) => r.market_id).filter(Boolean))];
  const nameMap = new Map();
  if (mids.length) {
    const p2 = mids.map(() => '?').join(',');
    try {
      for (const m of db.prepare(
        `SELECT market_id, market_name FROM product_markets WHERE market_id IN (${p2})`,
      ).all(...mids)) nameMap.set(m.market_id, m.market_name);
    } catch { /* ignore */ }
  }
  for (const it of items) it.market_name = nameMap.get(it.market_id) || '';
  return { items, count: items.length, requested: targets };
}

// 某细分市场的商品分位统计。对应 /api/products/stats。
export function marketProductStats(cfg, marketId) {
  const db = openDb(cfg);
  if (!db) return { items: [], count: 0 };
  try {
    const market = db.prepare(
      `SELECT market_name, market_locale_path, product_count, fetched_at
       FROM product_markets WHERE market_id = ?`,
    ).get(marketId);
    const stats = db.prepare(
      `SELECT metric, label, format, count, mean, p0, p25, p50, p75, p100
       FROM product_stats WHERE market_id = ? ORDER BY rowid`,
    ).all(marketId);
    let quadrants = [];
    try {
      quadrants = db.prepare(
        'SELECT quadrant, cnt, new_cnt FROM product_quadrant_stats WHERE market_id = ?',
      ).all(marketId);
    } catch { quadrants = []; }
    if (!market) return { items: [], count: 0, notFound: true };
    return {
      market: {
        market_id: marketId,
        market_name: market.market_name,
        market_locale_path: market.market_locale_path,
        product_count: market.product_count,
        fetched_at: market.fetched_at,
      },
      stats: stats.map((r) => ({
        metric: r.metric, label: r.label, format: r.format, count: r.count,
        mean: r.mean, p0: r.p0, p25: r.p25, p50: r.p50, p75: r.p75, p100: r.p100,
      })),
      quadrants: quadrants.map((r) => ({ quadrant: r.quadrant, cnt: r.cnt, new_cnt: r.new_cnt })),
    };
  } catch (e) {
    return { items: [], count: 0, error: String(e.message || e) };
  }
}

// 某细分市场的商品列表（按销量降序）。对应 /api/products/list。
export function marketProducts(cfg, marketId, { quadrant = '', limit = 500 } = {}) {
  const db = openDb(cfg);
  if (!db) return { items: [], total: 0 };
  const cap = Math.min(Number(limit) || 500, 2000);
  let sql = `SELECT asin, title, brand, seller_name, seller_type, fba, available_date,
                    available_days, image_url, quadrant, is_new, price_tag, margin_tag,
                    price, rating, review_count, monthly_sales, revenue, profit,
                    bsr_rank, sellers, variations
             FROM products WHERE market_id = ?`;
  const params = [marketId];
  if (quadrant) { sql += ' AND quadrant = ?'; params.push(quadrant); }
  sql += ' ORDER BY monthly_sales DESC LIMIT ?';
  params.push(cap);
  try {
    const items = db.prepare(sql).all(...params).map((r) => ({
      asin: r.asin, title: r.title, brand: r.brand, seller_name: r.seller_name,
      seller_type: r.seller_type, fba: r.fba, available_date: r.available_date,
      available_days: r.available_days, image_url: r.image_url, quadrant: r.quadrant,
      is_new: r.is_new, price_tag: r.price_tag, margin_tag: r.margin_tag,
      price: r.price, rating: r.rating, review_count: r.review_count,
      monthly_sales: r.monthly_sales, revenue: r.revenue, profit: r.profit,
      bsr_rank: r.bsr_rank, sellers: r.sellers, variations: r.variations,
    }));
    return { items, total: items.length };
  } catch {
    return { items: [], total: 0 };
  }
}

// 商品所属市场 id（评论 peers 同市场过滤要用）。
export function productMarketId(cfg, asin) {
  const db = openDb(cfg);
  if (!db) return null;
  try {
    const row = db.prepare(
      'SELECT market_id FROM products WHERE upper(asin) = ? LIMIT 1',
    ).get(String(asin).toUpperCase());
    return row?.market_id || null;
  } catch {
    return null;
  }
}

// 同一市场内所有 ASIN（用于评论 peers 的同市场过滤）。
export function marketAsins(cfg, marketId) {
  const db = openDb(cfg);
  if (!db || !marketId) return new Set();
  try {
    return new Set(
      db.prepare('SELECT asin FROM products WHERE market_id = ?').all(marketId)
        .map((r) => String(r.asin || '').toUpperCase()),
    );
  } catch {
    return new Set();
  }
}

// 市场的商品名（关键词兜底用）。
export function marketName(cfg, marketId) {
  const db = openDb(cfg);
  if (!db || !marketId) return '';
  try {
    const row = db.prepare(
      'SELECT market_name FROM product_markets WHERE market_id = ?',
    ).get(marketId);
    return row?.market_name || '';
  } catch {
    return '';
  }
}

// 单个指标的市场 P50（决策模块用来估首批量）。没有就返回 null。
export function marketMetricP50(cfg, marketId, metric) {
  const db = openDb(cfg);
  if (!db || !marketId) return null;
  try {
    const row = db.prepare(
      "SELECT p50 FROM product_stats WHERE market_id = ? AND metric = ?",
    ).get(marketId, metric);
    return row ? num(row.p50) : null;
  } catch {
    return null;
  }
}

// Listing brief 用的本地商品行（只取要的几列）。
export function productLite(cfg, asin) {
  const db = openDb(cfg);
  if (!db) return null;
  try {
    return db.prepare(
      `SELECT p.title, p.price, p.rating, p.review_count, m.market_name, m.market_locale_path
       FROM products p LEFT JOIN markets m ON m.market_id = p.market_id
       WHERE upper(p.asin) = ? LIMIT 1`,
    ).get(String(asin).toUpperCase()) || null;
  } catch {
    return null;
  }
}

// 深挖本地兜底（卖家精灵接口拿不到种子时，退回本地商品库）。
// 返回与卖家精灵 product-research 接口字段对齐的对象。
export function localSeed(cfg, asin) {
  const p = lookupProduct(cfg, asin);
  if (!p) return null;
  return {
    asin: p.asin, title: p.title, brand: p.brand,
    imageUrl: p.image_url, price: p.price, rating: p.rating,
    reviews: p.review_count, amzUnit: p.monthly_sales,
    totalAmount: p.revenue, profit: p.profit, bsrRank: p.bsr_rank,
    sellers: p.sellers, variations: p.variations,
    availableDays: p.available_days, availableDate: p.available_date,
    sellerName: p.seller_name, sellerType: p.seller_type,
    nodeLabelPath: p.market_name || '',
    _market_id: p.market_id,
    _source: 'local',
  };
}

// 本地竞品群落（同市场按销量取头部，价格带过滤），供接口拿不到群落时兜底。
export function localCommunity(cfg, seed, size = 40) {
  const db = openDb(cfg);
  if (!db || !seed?._market_id) return [];
  const price = Number(seed.price) || 0;
  let rows = [];
  try {
    rows = db.prepare(
      `SELECT asin, title, brand, image_url, price, rating, review_count, monthly_sales,
              revenue, profit, bsr_rank, sellers, variations, available_date, available_days,
              seller_name, seller_type
       FROM products WHERE market_id = ? ORDER BY monthly_sales DESC LIMIT 800`,
    ).all(seed._market_id);
  } catch {
    return [];
  }
  const toRow = (item) => ({
    asin: item.asin, title: item.title, brand: item.brand,
    imageUrl: item.image_url, price: item.price, rating: item.rating,
    reviews: item.review_count, amzUnit: item.monthly_sales,
    totalAmount: item.revenue, profit: item.profit, bsrRank: item.bsr_rank,
    sellers: item.sellers, variations: item.variations,
    availableDays: item.available_days, availableDate: item.available_date,
    sellerName: item.seller_name, sellerType: item.seller_type,
    _source: 'local',
  });
  let out = [];
  for (const item of rows) {
    if (String(item.asin || '').toUpperCase() === String(seed.asin || '').toUpperCase()) continue;
    const p = num(item.price);
    if (price && p != null && (p < price * 0.4 || p > price * 2.5)) continue;
    out.push(toRow(item));
    if (out.length >= size * 6) break;
  }
  if (out.length < 3) {
    // 价格带过滤过严（高价小众品），退回只按销量取头部
    out = [];
    for (const item of rows) {
      if (String(item.asin || '').toUpperCase() === String(seed.asin || '').toUpperCase()) continue;
      out.push(toRow(item));
      if (out.length >= size * 6) break;
    }
  }
  return out;
}
