// 同款产品评论归纳：把本品 + 有评论数据的同款竞品的评论合并，
// 按好评/差评主题归纳出「用户到底在夸什么、骂什么」。
// 「家居选品/review_summary.py」的 Node 移植版，直接读共用的 ss_reviews 缓存目录。
//
// 输出形状按面板运营计划卡片需要的字段组织：
//   negative_themes [{label, pct, count, samples}] / positive_themes / star_dist(百分比) /
//   negative_rate / total / asin_count / negative_samples（近期差评原文）
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import { homeDataDir } from './market-db.mjs';

// ============ 主题词典（按品类选库） ============
const COVER_THEMES = {
  '材质厚实/做工好': { pos: /(heavy|thick|sturdy|well.?made|quality|durable|solid|strong|600d|oxford|polyester|fabric|material)/ },
  '尺寸贴合': { pos: /(fit(s)? (perfect|great|well|good)|perfect fit|exact(ly)? fit|right size|true to size|fits my|fits the)/ },
  '防护有效': { pos: /(protect|keeps? (it|my|the) (dry|clean)|water.?proof|weather|snow|rain|sun|uv|no more|prevents?)/ },
  '安装方便': { pos: /(easy to (install|put|use|fit)|install(ed)? in|took (me )?(a few|seconds|minutes)|simple|quick|easy on)/ },
  '透气设计': { pos: /(vent(s|ed|ilation)?|breath|air ?flow|airflow|moisture)/ },
  '性价比': { pos: /(worth (the|it)|great value|good price|cheap(er)?|affordable|price is right|money)/ },
  '外观好看': { pos: /(looks? (great|good|nice)|appearance|blends?|color|black|attractive|sharp)/ },
  '尺寸虚标/太大太小': { neg: /(too (big|large|small)|bigger than|smaller than|not the size|wrong size|doesn.?t fit|didn.?t fit|oversized|way too)/ },
  '阻碍通风/散热': { neg: /(air ?flow|airflow|vent|overheat|hot air|restrict|block(ing)?|blow(ing)? (hot|warm)|not.*running)/ },
  '材质差/易破损': { neg: /(flimsy|thin|cheap|plastic|shred|tear|rip|deteriorat|poor quality|not.*oxford|wore out)/ },
  '不防水/名不副实': { neg: /(not water.?proof|water.?resistant|leak|wet|soaked|not.*waterproof)/ },
  '固定不牢/绑带难用': { neg: /(loose|not adjustable|strap|buckle|hook|tie|secure|blow off|wind)/ },
  '描述不符/货不对板': { neg: /(not as (pictured|described|shown)|different than|misleading|description|advertis)/ },
  '耐久性差/一年就坏': { neg: /(year|months?|fell apart|broke|lasted|already|wore)/ },
};

// 旅行枕头 / 颈枕类（从 2389 条真实评论里提炼的高频表达）
const COMFORT_THEMES = {
  '舒适/好入睡': { pos: /(comfortab|comfy|so soft|soft(ness)?|relax|cushion|cozy|cosy|sleep (great|well)|slept (great|well)|best sleep)/ },
  '支撑到位/不酸脖': { pos: /(support(s|ed|ive)?|neck pain (is )?(gone|relieved)|no (more )?(neck|sore)|reliev|keep(s)? (my )?head (up|steady)|no sore)/ },
  '长短途飞行适用': { pos: /(long (haul|flight|trip)|flight(s)?|plane|airplane|airport|travel(ing|led)?|trip)/ },
  '便携/好收纳': { pos: /(compact|portable|lightweight|carry|pack(s|ed)?|stow|fold|small enough|bag)/ },
  '材质/记忆棉好': { pos: /(memory foam|foam|material|fabric|cover|washable|removable|breathable)/ },
  '性价比': { pos: /(worth (the|it)|great value|good price|cheap(er)?|affordable|price is right|money)/ },
  '外观/颜色好看': { pos: /(looks? (great|good|nice|cute)|appearance|color|colour|stylish|design)/ },
  '不够舒适/硌脖子': { neg: /(uncomfortab|not comfortab|hurt(s|ing)?|painful|sore|stiff|hard as|too (hard|firm|stiff)|awkward)/ },
  '支撑不足/头往下掉': { neg: /(no support|not enough support|doesn.?t support|head (fall|drop|slouch|tip)|no neck support|slip(s|ped)? (down|off))/ },
  '尺寸不合适/太厚太高': { neg: /(too (big|large|small|thick|bulky|tall|high)|bulky|takes? up (too much )?space|doesn.?t fit|too much room)/ },
  '固定不牢/容易滑': { neg: /(slip(s|ped)?|slide|won.?t stay|keeps? (moving|falling)|strap|velcro|adjustable|doesn.?t stay)/ },
  '气味/材质差': { neg: /(smell|odor|chemical|cheap(ly)? made|flimsy|poor quality|material|cover (tore|ripped)|fell apart)/ },
  '描述不符/货不对板': { neg: /(not as (pictured|described|shown)|different than|misleading|description|advertis|expected)/ },
  '耐久性差/用几次就坏': { neg: /(fell apart|broke|ripped|tore|wore out|already (broke|ripped)|few (uses|times))/ },
};

// 按标题/关键词判断品类，选对应主题库。没有命中枕头/罩类的用通用兜底。
function pickThemes(text) {
  const t = String(text || '').toLowerCase();
  if (/(pillow|neck|cushion|枕|memory foam|sleep|travel pillow)/.test(t)) return COMFORT_THEMES;
  if (/(cover|罩|protect|tarp|canopy)/.test(t)) return COVER_THEMES;
  return COVER_THEMES;
}

function reviewText(r) {
  return `${r.title || ''} ${r.content || ''}`.toLowerCase();
}

function classify(reviews, themes) {
  const negs = reviews.filter((r) => (r.star || 5) <= 3);
  const poss = reviews.filter((r) => (r.star || 5) >= 4);
  const negBase = negs.length || 1;
  const posBase = poss.length || 1;

  const pains = [];
  for (const [label, pats] of Object.entries(themes)) {
    if (!pats.neg) continue;
    const hits = negs.filter((r) => pats.neg.test(reviewText(r)));
    if (!hits.length) continue;
    // 代表样本：优先挑内容完整的
    hits.sort((a, b) => (b.content || '').length - (a.content || '').length);
    pains.push({
      theme: label,
      count: hits.length,
      rate: Math.round((hits.length * 100 / negBase) * 10) / 10,
      samples: hits.slice(0, 3).map((h) => ({
        star: h.star,
        title: (h.title || '').slice(0, 90),
        content: (h.content || '').slice(0, 260),
        asin: h.asin,
        period: h.period || '',
      })),
    });
  }
  pains.sort((a, b) => b.count - a.count);

  const gains = [];
  for (const [label, pats] of Object.entries(themes)) {
    if (!pats.pos) continue;
    const hits = poss.filter((r) => pats.pos.test(reviewText(r)));
    if (!hits.length) continue;
    hits.sort((a, b) => (b.content || '').length - (a.content || '').length);
    gains.push({
      theme: label,
      count: hits.length,
      rate: Math.round((hits.length * 100 / posBase) * 10) / 10,
      samples: hits.slice(0, 2).map((h) => ({
        star: h.star,
        title: (h.title || '').slice(0, 90),
        content: (h.content || '').slice(0, 260),
        asin: h.asin,
        period: h.period || '',
      })),
    });
  }
  gains.sort((a, b) => b.count - a.count);

  return { pains, gains, negs, poss };
}

// 载入同款产品的所有评论（本品 + 指定竞品 ASIN），跨文件去重。
async function loadReviewsForAsins(cfg, asins) {
  const dir = path.join(homeDataDir(cfg), 'ss_reviews');
  const want = new Set(asins.map((a) => String(a).toUpperCase()));
  const reviews = [];
  const perAsin = {};
  const seen = new Set();
  let files = [];
  try { files = await fsp.readdir(dir); } catch { return { reviews, perAsin }; }
  for (const f of files.filter((x) => x.toUpperCase().endsWith('.JSON')).sort()) {
    const asin = f.replace(/\.json$/i, '').toUpperCase();
    if (asin.endsWith('_LIST') || asin.endsWith('_STAR')) continue;
    if (!want.has(asin)) continue;
    let data;
    try {
      data = JSON.parse(await fsp.readFile(path.join(dir, f), 'utf8'));
    } catch { continue; }
    const rs = data.reviews || [];
    if (!rs.length) continue;
    perAsin[asin] = rs.length;
    for (const r of rs) {
      const key = `${(r.title || '').slice(0, 60)}|${(r.content || '').slice(0, 80)}`;
      if (seen.has(key)) continue;
      seen.add(key);
      reviews.push({ ...r, asin, star: Number(r.star) || 0 });
    }
  }
  return { reviews, perAsin };
}

// 按 ASIN 集合汇总：本品 + 指定的同款竞品。
export async function buildReviewSummary(cfg, asins, { titleHint = '' } = {}) {
  const wanted = (asins || []).map((a) => String(a).toUpperCase()).filter(Boolean);
  const { reviews, perAsin } = await loadReviewsForAsins(cfg, wanted);
  if (!reviews.length) return {};

  // 用标题（而不是前几条评论）选主题库，更稳
  const sample = titleHint
    || reviews.slice(0, 15).map((r) => `${r.title || ''} ${(r.content || '').slice(0, 150)}`).join(' ');
  const themes = pickThemes(sample);
  const dist = { 1: 0, 2: 0, 3: 0, 4: 0, 5: 0 };
  for (const r of reviews) {
    const s = Math.min(5, Math.max(1, Math.round(Number(r.star) || 0)));
    dist[s]++;
  }
  const neg = dist[1] + dist[2] + dist[3];
  const { pains, gains, negs } = classify(reviews, themes);

  // 近期差评原文（面板直接展示的 5 条）
  const negativeSamples = [...negs]
    .sort((a, b) => (b.period || '').localeCompare(a.period || ''))
    .slice(0, 5)
    .map((r) => `${r.title ? r.title + ' — ' : ''}${r.content || ''}`.trim().slice(0, 300))
    .filter(Boolean);

  return {
    available: true,
    total: reviews.length,
    asin_count: Object.keys(perAsin).length,
    per_asin: perAsin,
    scope: 'asins',
    asins: wanted,
    theme_set: themes === COMFORT_THEMES ? 'comfort' : 'cover',
    star_dist: { 5: dist[5], 4: dist[4], 3: dist[3], 2: dist[2], 1: dist[1] },
    neg_count: neg,
    negative_rate: Math.round((neg * 100 / reviews.length) * 10) / 10,
    // 面板字段：主题 chips（label + 百分比 + 条数）与差评原文
    negative_themes: pains.map((p) => ({ label: p.theme, pct: p.rate, count: p.count, samples: p.samples })),
    positive_themes: gains.map((g) => ({ label: g.theme, pct: g.rate, count: g.count, samples: g.samples })),
    negative_samples: negativeSamples,
    // 兼容旧字段名
    pains,
    gains,
    star_distribution: { 5: dist[5], 4: dist[4], 3: dist[3], 2: dist[2], 1: dist[1] },
    bad_rate: Math.round((neg * 100 / reviews.length) * 10) / 10,
    bad_themes: pains.map((p) => ({ label: p.theme, pct: p.rate, count: p.count })),
    good_themes: gains.map((g) => ({ label: g.theme, pct: g.rate, count: g.count })),
    bad_samples: negativeSamples,
  };
}

// 深挖目录里现有的 ss_reviews 文件列表（给诊断用）。
export function listSsReviewFiles(cfg) {
  const dir = path.join(homeDataDir(cfg), 'ss_reviews');
  try {
    return fs.readdirSync(dir).filter((f) => /\.json$/i.test(f));
  } catch {
    return [];
  }
}
