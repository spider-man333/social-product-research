// 按新的关键词相关性规则，重选所有搜索趋势报告里的关键词，并重算汇总。
//
// 用法：
//   node scripts/reselect-trend-keywords.mjs                   预演（不写盘）
//   node scripts/reselect-trend-keywords.mjs --apply           写盘（新入选的词补采搜索量趋势）
//   node scripts/reselect-trend-keywords.mjs --apply --no-fetch  写盘但不补采（新词只有搜索量）
//
// 流程：反查全量 → 新规则筛选 + 配额选词 → 老词沿用原数据、新词查量补 trends →
//       重算 seasonClass / totalMonthlySearch / summary。
import fsp from 'node:fs/promises';
import fs from 'node:fs';
import path from 'node:path';
import { loadConfig } from '../src/config.mjs';
import { listKindFiles } from '../src/paths.mjs';
import { reselectKeywords, summarize, seasonClass } from '../src/search-trend.mjs';
import { homeDataDir } from '../src/market-db.mjs';

const APPLY = process.argv.includes('--apply');
const NO_FETCH = process.argv.includes('--no-fetch');
const cfg = loadConfig();
const cacheDir = path.join(homeDataDir(cfg), 'reverse_cache');

function loadReverseCache(asin) {
  const f = path.join(cacheDir, `${String(asin).toUpperCase()}.json`);
  if (!fs.existsSync(f)) return null;
  try {
    const j = JSON.parse(fs.readFileSync(f, 'utf8'));
    return (j.all_keywords || []).filter((k) => k.searches != null);
  } catch {
    return null;
  }
}

async function fetchReverse(asin) {
  const { reverseKeywords } = await import('../src/sellersprite.mjs');
  const rev = await reverseKeywords(asin);
  return rev.all_keywords || [];
}

// 给新入选的关键词补齐详情（月购买、购买率、需供比、竞价、25 个月趋势、季节性）
async function fillKeywordData(keyword) {
  const { keywordVolume } = await import('../src/sellersprite.mjs');
  const v = await keywordVolume(keyword);
  return {
    keyword: v.keyword || keyword,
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
  };
}

const files = listKindFiles(cfg, 'amazon-products', (f) => f.endsWith('.trend.json'));
console.log(`趋势报告 ${files.length} 份${APPLY ? '（写盘）' : '（预演，不写盘）'}\n`);

let totalKwBefore = 0;
let totalKwAfter = 0;
let changedProducts = 0;
let fetchedKw = 0;
const fetchFailed = [];
const noCache = new Set();

for (const file of files) {
  const rep = JSON.parse(await fsp.readFile(file, 'utf8'));
  let touched = false;

  for (const p of rep.products || []) {
    const before = (p.keywords || []).length;
    totalKwBefore += before;
    if (!before) continue;

    let reverseRows = loadReverseCache(p.asin);
    if (!reverseRows) {
      noCache.add(p.asin);
      if (APPLY) {
        try {
          reverseRows = await fetchReverse(p.asin);
          await new Promise((r) => setTimeout(r, 1200));
        } catch (e) {
          console.log(`  ! ${p.asin} 反查失败：${String(e.message || e).slice(0, 70)}`);
        }
      }
    }

    const out = reselectKeywords(p, reverseRows);
    let keywords = out.keywords;

    // 新入选的词没有趋势数据：补采（否则面板画不出趋势线）
    if (APPLY && !NO_FETCH && keywords.some((k) => k._needsData)) {
      const filled = [];
      for (const k of keywords) {
        if (!k._needsData) { filled.push(k); continue; }
        try {
          filled.push(await fillKeywordData(k.keyword));
          fetchedKw++;
          await new Promise((r) => setTimeout(r, 1200));
        } catch (e) {
          fetchFailed.push(`${p.asin}/${k.keyword}: ${String(e.message || e).slice(0, 50)}`);
          // 查量失败就不放进报告，避免面板出现只有搜索量、没有趋势的空卡片
        }
      }
      // 补采后有词失败，用原报告里没被选中的词回填，尽量凑够
      if (filled.length < Math.min(6, keywords.length)) {
        const used = new Set(filled.map((k) => String(k.keyword).toLowerCase()));
        for (const old of p.keywords || []) {
          if (filled.length >= 6) break;
          const key = String(old.keyword).toLowerCase();
          if (used.has(key)) continue;
          used.add(key);
          filled.push(old);
        }
      }
      keywords = filled;
    }

    p.keywords = keywords;
    if (out.removed.length) {
      const notes = out.removed.map((r) => ({ keyword: r.keyword, searches: r.searches, why: r.why }));
      p.droppedKeywords = [...notes, ...(p.droppedKeywords || [])].slice(0, 20);
    }
    // 商品层级季节性：用剩余词里搜索量最大的那个重新判定
    const main = [...p.keywords].sort((a, b) => (b.monthly_search || 0) - (a.monthly_search || 0))[0];
    p.seasonClass = main ? seasonClass(main) : 'unknown';
    p.seasonStrength = main?.season_strength || 'unknown';
    p.seasonality = main?.seasonality ?? null;
    p.peakMonthLabel = main?.peak_month_label || '';
    p.totalMonthlySearch = p.keywords.reduce((n, k) => n + (k.monthly_search || 0), 0);

    const after = p.keywords.length;
    totalKwAfter += after;
    const changed = out.removed.length || out.added.length;
    if (changed) {
      touched = true;
      changedProducts++;
      console.log(`${p.asin} ${before}->${after} | ${(p.title || '').slice(0, 50)}`);
      for (const r of out.removed) console.log(`    - ${r.keyword}（${r.why}）`);
      for (const a of out.added) console.log(`    + ${a.keyword}`);
    }
  }

  if (touched) {
    rep.summary = summarize(rep.products);
    rep.reselectedAt = new Date().toLocaleString('zh-CN', { hour12: false });
    rep.reselectRule = '本品词(品牌/品类核心词) + 品类大词配额选择；泛词、竞品纯品牌词、异形态词剔除';
    if (APPLY) {
      const tmp = `${file}.tmp`;
      await fsp.writeFile(tmp, JSON.stringify(rep, null, 2), 'utf8');
      await fsp.rename(tmp, file);
    }
  }
}

console.log(`\n关键词总数 ${totalKwBefore} -> ${totalKwAfter}`);
console.log(`有变化的商品：${changedProducts}`);
if (fetchedKw) console.log(`补采关键词详情：${fetchedKw} 个`);
if (fetchFailed.length) {
  console.log(`补采失败 ${fetchFailed.length} 个：`);
  for (const f of fetchFailed.slice(0, 10)) console.log(`  ${f}`);
}
if (noCache.size) console.log(`没有反查缓存的商品：${noCache.size} 个（--apply 会联网反查）`);
if (!APPLY) console.log('\n这是预演。加 --apply 写盘。');
