// 消费场景 / 消费人群 AI 分析 + AI 写 Listing。
// 「家居选品/scenario_ai.py」的 Node 移植版：模型调用走本项目面板配置的
// OpenAI 兼容接口（ai.mjs 的 chat），Census 官方人数抓取与缓存共用家居选品的
// data/census_cache 目录。分析结果缓存到共用的 data/scenario_ai、data/listing_ai。
import fsp from 'node:fs/promises';
import fs from 'node:fs';
import path from 'node:path';
import { homeDataDir } from './market-db.mjs';
import { lookupProduct, marketDistribution } from './market-db.mjs';
import { loadDeepdive } from './deepdive.mjs';

const num = (v) => {
  const n = Number(v);
  return v == null || v === '' || Number.isNaN(n) ? null : n;
};

// ---------------------------------------------------------------------------
// 提示词（与 Python 版逐字对齐）
// ---------------------------------------------------------------------------
export const SCENARIO_SYSTEM_PROMPT = `你是一名资深亚马逊美国站选品与投放顾问，专长是把一个具体商品拆解成「谁在什么情况下会买它」，
并把这套判断翻译成可以直接落到广告后台的人群定向。

你的分析必须遵守以下纪律：

1. 先看实物，再看文案。以商品标题、类目路径、规格参数、价格、客户评论里的真实抱怨与称赞为依据。
   不要因为类目名里出现某个词就脑补功能，也不要套用其他品类的结论。

2. 场景必须「可被识别」。每一个消费场景都要能回答：发生在什么地点 / 什么时间 / 什么触发事件。
   写「客厅收纳」不算场景，写「换季把厚被子收进床底储物箱」才算。
   场景之间不能互相包含，也不能是同义改写；如果只有一两个真实场景，就只给一两个，不要凑数。

3. 人群必须「可被定向」且「可被官方统计测量」。每一个消费人群都要能回答：
   - 这批人在亚马逊广告后台或搜索引擎里用什么信号能找到（兴趣标签、生活事件、人群属性、搜索词、设备 / 版位）；
   - 美国人口普查局（Census ACS）里哪张表、哪个变量最能代表这个人群的规模。
   写「注重生活品质的人」不算，写「近 12 个月搬过家的租房人群（Census B25003_003E 租户家庭）」才算。

4. 区分「场景」和「人群」。同一个场景可能有不止一种人群（例如「给婴儿换尿布」场景下，
   既有新手父母也有祖父母代购）；同一群人也会出现在多个场景里。不要把两者混为一谈。

5. 数量要讲量级，不要编造精确数字。可以给相对占比（例如「约占该品类的 25-35%」），
   并说明这个占比是怎么估出来的（引用评论提及率、类目结构、常识性市场规律）。
   绝对人数如果无法从所给数据推出，就明确写 insufficient_data 并说明缺什么。

6. 诚实标注不确定性。数据不足时给出最可能的假设，并把它标成 hypothesis 而不是 finding。

7. 人群规模必须挂靠官方统计。每个人群都要给出最能代表其规模的 Census ACS 表与变量
   （census 字段），系统会自动到美国人口普查局抓取该变量的全国真实人数；
   没有合适变量的人群才允许省略 census。不要自己编绝对人数。

输出必须严格符合给定 JSON schema，不要输出 schema 之外的文字。`;

export function buildScenarioUserPrompt(factCard) {
  return `请基于下面这张「商品事实卡」完成消费场景与消费人群分析。

<fact_card>
${JSON.stringify(factCard, null, 1)}
</fact_card>

分析要求：

A. 消费场景（scene）
   找出这个商品在美国市场真实存在的使用场景，按「预计贡献销量占比」从高到低排序，最多 6 个。
   每个场景给出：
   - name：场景名，用中文，必须包含触发条件（例如「入住新租房的厨房收纳」）
   - trigger：在什么情况下会触发购买（一句话，具体到事件或时点）
   - where / when：发生地点与时间特征
   - user_job：用户此刻想完成的任务（用用户视角的一句话）
   - pain_if_missing：不做这件事会有什么麻烦，这是他下单的推力
   - sales_share：预计贡献销量的相对占比区间与估算依据
   - evidence：你判断这个场景存在的依据，必须引用事实卡里的具体字段（评论、标题词、类目、价格带等）
   - confidence：high / medium / low

B. 消费人群（audience）
   为每个场景列出对应的消费人群，最多 8 条（跨场景合并重复人群）。每条给出：
   - scene_name：对应上面哪个场景
   - persona：人群画像名，具体到身份 + 人生阶段 / 居住状态 / 家庭结构
   - who：这群人的界定标准（一句话说清什么算、什么不算）
   - size_hint：规模量级（给出占美国成年人口或占该品类买家的相对比例区间 + 依据）
   - purchase_motivation：他们为什么买（自用 / 送礼 / 替换 / 升级 / 被迫购买）
   - price_sensitivity：high / medium / low，以及理由
   - decision_maker：实际下单的人是否就是使用者（例如父母给孩子买）
   - census：最能代表这个人群规模的美国人口普查局（Census ACS）统计变量，系统会自动抓真实人数：
       table_id：形如 ACSDT5Y2023.B25003（ACSDT5Y2023 是 2023 年 5 年调查）
       variable：形如 B25003_003E（E 结尾的估计值）
       label：中文说明这个变量统计的是什么（例如「美国租户居住的家庭数」）
       convert_note：这群人中会购买本品的大致比例假设与理由（例如「约 3%：按该品类渗透率与竞品评论提及率推断」）
     常用变量对照表（从中选择最贴切的，也可以用其他你确信的 ACS 表）：
       通勤：B08301（003 独自开车 / 004 拼车 / 005 公共交通 / 009 铁路 / 021 居家办公）；B08303 通勤时长（011-013 为 45 分钟以上）
       居住：B25003（002 自有 / 003 租客）；B25024 住宅类型（002 独栋 / 003 多户 / 010 移动房屋）；B25003_003E 租户
       家庭：B11001 家庭数（001 合计）；B11004 有未成年子女的家庭；B11010 家庭类型（005 单人户 / 006 有 65+ 老人）
       教育：B14001 在校情况（002 在读 / 008 本科 / 009 研究生）
       收入：B19001 家庭收入档（002-010 为 3.5 万美元以下各档）；B19013 收入中位数
       职业：C24010 职业（0010 销售 / 0020 办公行政 / 0030 及以上各类）
       出行：B08201 家庭车辆数（002 无车 / 003 一辆车）
       养宠：无直接 ACS 表——此时省略 census，不要硬凑
     若某个人群找不到贴切的官方变量，省略 census 字段，不要编造表名。
   - confidence：high / medium / low

C. 投放定向（targeting）
   把上面的画像翻译成可以直接勾选或输入的定向条件。每条给出：
   - channel：amazon_ads / meta / google / tiktok / other
   - layer：interest / demographic / life_event / keyword / lookalike / placement
   - value：具体的标签、人群名或关键词（英文，按平台后台的实际叫法）
   - rationale：为什么这条能命中上述人群
   - priority：high / medium / low

D. 排除人群（exclusions）
   列出容易被系统误投、但转化会很差的人群，说明为什么排除，最多 5 条。

E. 关键词方向（search_terms）
   给出 10-20 个英文搜索词，覆盖「场景词 + 人群词 + 痛点词」，不要只给品类大词。
   每个词标注 intent：scene（场景导向）/ problem（痛点导向）/ audience（人群导向）/ generic（品类词）。

F. 风险与缺口（risks）
   列出这次分析里证据最弱、最可能判断错的 2-3 点，以及需要补什么数据才能验证。

只输出 JSON，不要 markdown 代码块，不要解释文字。输出结构：
{"product_summary": {"what_it_is": "...", "core_value": "...", "typical_buyer_snapshot": "..."},
 "scenes": [{"name": "...", "trigger": "...", "where": "...", "when": "...", "user_job": "...", "pain_if_missing": "...", "sales_share": "...", "evidence": ["..."], "confidence": "high|medium|low"}],
 "audiences": [{"scene_name": "...", "persona": "...", "who": "...", "size_hint": "...", "purchase_motivation": "...", "price_sensitivity": "high|medium|low", "decision_maker": "...", "census": {"table_id": "...", "variable": "...", "label": "...", "convert_note": "..."}, "confidence": "high|medium|low"}],
 "targeting": [{"channel": "...", "layer": "...", "value": "...", "rationale": "...", "priority": "high|medium|low"}],
 "exclusions": [{"persona": "...", "reason": "..."}],
 "search_terms": [{"term": "...", "intent": "scene|problem|audience|generic"}],
 "risks": ["..."]}`;
}

// ---------------------------------------------------------------------------
// Census 官方人数：按 AI 给出的 ACS 变量到人口普查局抓全国真实数，缓存共用。
// ---------------------------------------------------------------------------
const CENSUS_RE_TABLE = /^ACSDT5Y\d{4}\.[A-Z0-9]+$/;
const CENSUS_RE_VAR = /^[A-Z0-9]+_\d{3}[EM]$/;

// 缓存里可能存两种东西：解析后的 {变量: 数值}，或人口普查局接口的原始响应
// （{response: {data: [[表头行], [美国汇总行]]}}）。统一解析成 {变量: 数值}。
function parseCensusPayload(raw) {
  if (!raw || typeof raw !== 'object') return {};
  const rows = raw.response?.data;
  if (Array.isArray(rows)) {
    if (rows.length < 2) return {};
    const hdr = rows[0];
    if (!Array.isArray(hdr)) return {};
    const ni = hdr.indexOf('NAME');
    if (ni < 0) return {};
    for (const row of rows.slice(1)) {
      if (!Array.isArray(row) || ni >= row.length) continue;
      if (String(row[ni]).trim().toLowerCase() !== 'united states') continue;
      const rec = {};
      hdr.forEach((k, i) => {
        if (i >= row.length) return;
        const n = Number(row[i]);
        if (!Number.isNaN(n)) rec[k] = n;
      });
      return rec;
    }
    return {};
  }
  // 已经是 {变量: 数值} 的解析结果：只保留数值字段
  const rec = {};
  for (const [k, v] of Object.entries(raw)) {
    const n = Number(v);
    if (k !== 'NAME' && !Number.isNaN(n)) rec[k] = n;
  }
  return rec;
}

async function acsNational(cfg, tableId) {
  const suffix = tableId.split('.').pop();
  const dir = path.join(homeDataDir(cfg), 'census_cache');
  const candidates = [
    path.join(dir, `ACS_${suffix}_us.json`),
    path.join(dir, `ACS_${suffix}_national.json`),
  ];
  for (const f of candidates) {
    try {
      const st = await fsp.stat(f);
      if (st.size > 100) {
        const parsed = parseCensusPayload(JSON.parse(await fsp.readFile(f, 'utf8')));
        if (Object.keys(parsed).length) return parsed;
      }
    } catch {}
  }
  const url = `https://data.census.gov/api/access/data/table?g=010XX00US&id=${encodeURIComponent(tableId)}`;
  const res = await fetch(url, {
    signal: AbortSignal.timeout(60000),
    headers: { 'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) social-selection-panel' },
  });
  if (!res.ok) throw new Error(`Census HTTP ${res.status}`);
  const raw = await res.json();
  const rec = parseCensusPayload(raw);
  if (Object.keys(rec).length) {
    try {
      await fsp.mkdir(dir, { recursive: true });
      await fsp.writeFile(candidates[0], JSON.stringify(rec), 'utf8');
    } catch {}
  }
  return rec;
}

async function fetchCensus(cfg, audiences) {
  for (const aud of audiences) {
    const hint = aud.census;
    if (!hint || typeof hint !== 'object') continue;
    const tableId = String(hint.table_id || '').trim();
    const variable = String(hint.variable || '').trim().toUpperCase();
    let value = null;
    let note = '';
    if (CENSUS_RE_TABLE.test(tableId) && CENSUS_RE_VAR.test(variable)) {
      try {
        const rec = await acsNational(cfg, tableId);
        value = rec[variable] ?? null;
        if (!value) note = `表 ${tableId} 里没有变量 ${variable}`;
      } catch (e) {
        note = `Census 抓取失败：${String(e.message || e).slice(0, 80)}`;
      }
    } else {
      note = '变量格式不合法';
    }
    aud.census_label = String(hint.label || '');
    aud.census_convert_note = String(hint.convert_note || '');
    aud.census_value = value;
    // 面板统一读 census.population
    aud.census = {
      ...(aud.census || {}),
      table_id: tableId,
      variable,
      population: value != null ? Math.round(value).toLocaleString('en-US') : '',
      label: String(hint.label || ''),
      convert_note: String(hint.convert_note || ''),
    };
    aud.census_source = value != null ? 'US Census Bureau · ACS 2023 5 年调查' : 'unavailable';
    if (note) aud.census_error = note;
  }
}

// ---------------------------------------------------------------------------
// 事实卡：从本地库与深挖产物里抽取分析所需的最小信息集
// ---------------------------------------------------------------------------
export async function buildFactCard(cfg, asinArg) {
  const asin = String(asinArg).trim().toUpperCase();
  const gaps = [];
  const card = { asin };
  const dd = (await loadDeepdive(cfg, asin)) || {};

  // 1) 商品与市场事实：优先本地商品库，新商品回退到深挖 seed
  const product = lookupProduct(cfg, asin);
  if (product) {
    card.product = {
      title: product.title,
      brand: product.brand,
      price: num(product.price),
      rating: num(product.rating),
      review_count: num(product.review_count),
      monthly_sales: num(product.monthly_sales),
      bsr_rank: num(product.bsr_rank),
      available_days: num(product.available_days),
      variations: num(product.variations),
      seller_type: product.seller_type,
      sellers: num(product.sellers),
      price_band_tag: product.price_tag,
      margin_tag: product.margin_tag,
    };
    card.market = {
      name: product.market_name,
      locale_path: product.market_locale_path,
      path: product.market_path,
      area: product.area_name,
      product_count: product.market_meta?.product_count ?? null,
    };
    if (!product.title) gaps.push('标题缺失');
  } else {
    const seed = dd.seed || {};
    if (!seed.asin) {
      throw new Error(`没有 ${asin} 的数据：商品库和深挖记录里都找不到。先在运营计划或深挖面板采集一次该商品。`);
    }
    card.product = {
      title: seed.title,
      brand: seed.brand,
      price: num(seed.price),
      rating: num(seed.rating),
      review_count: num(seed.reviews),
      monthly_sales: num(seed.sales),
      bsr_rank: num(seed.bsr),
      available_days: num(seed.available_days),
      variations: num(seed.variations),
      seller_type: seed.seller_type,
      sellers: num(seed.sellers),
    };
    const community = dd.community || [];
    card.market = {
      name: null,
      locale_path: null,
      path: null,
      area: null,
      product_count: null,
      competitor_titles: community.slice(0, 8).map((c) => String(c.title || '').slice(0, 80)).filter(Boolean),
    };
    gaps.push('新商品：不在本地商品库，市场路径与分布缺失，用竞品群落代替');
  }

  // 2) 评论语料：低星代表痛点，高星代表用户认可的价值点
  const insights = (dd.insights || []).map((x) => String(x)).slice(0, 6);
  const rawReviews = dd.reviews || [];
  const reviews = [];
  for (const review of rawReviews.slice(0, 40)) {
    const star = num(review.star);
    if (star == null) continue;
    reviews.push({
      star,
      title: String(review.title || '').slice(0, 120),
      content: String(review.content || '').slice(0, 240),
      variant: String(review.variant || '').slice(0, 80),
    });
  }
  if (!rawReviews.length) gaps.push('没有评论原文（尚未抓到该商品评论）');
  reviews.sort((a, b) => a.star - b.star);
  card.reviews = {
    total_available: reviews.length,
    low_star: reviews.filter((r) => r.star <= 3).slice(0, 6),
    high_star: reviews.filter((r) => r.star >= 4).slice(-6).reverse(),
  };
  card.review_insights = insights;

  // 3) 市场层面分布：价格带与销量分位（新商品没有这一层）
  if (product) {
    const dist = marketDistribution(cfg, product.market_id);
    card.market_distribution = dist;
    if (!Object.keys(dist).length) gaps.push('该市场尚未做商品分位统计');
  }

  card.data_gaps = gaps;
  return card;
}

// ---------------------------------------------------------------------------
// 模型输出归一化（中转不强制 schema，字段名可能漂移，统一收敛）
// ---------------------------------------------------------------------------
function asText(value) {
  if (value == null) return '';
  if (typeof value === 'string') return value;
  if (Array.isArray(value)) return value.map((x) => asText(x)).filter(Boolean).join('；');
  if (typeof value === 'object') {
    return Object.entries(value).map(([k, v]) => `${k}：${asText(v)}`).filter((x) => !x.endsWith('：')).join('；');
  }
  return String(value);
}
const firstOf = (source, ...keys) => {
  for (const k of keys) {
    const v = source?.[k];
    if (v != null && v !== '' && !(Array.isArray(v) && !v.length)) return v;
  }
  return null;
};
const asObject = (payload, ...keys) => {
  for (const k of keys) {
    const v = payload?.[k];
    if (v && typeof v === 'object' && !Array.isArray(v)) return v;
  }
  return {};
};
const asList = (payload, ...keys) => {
  for (const k of keys) {
    const v = payload?.[k];
    if (Array.isArray(v)) return v;
    if (v && typeof v === 'object') return [v];
  }
  return [];
};
const cleanItem = (item, keys, defaults = {}) => {
  const source = item && typeof item === 'object' ? item : {};
  const out = {};
  for (const k of keys) out[k] = source[k] ?? defaults[k] ?? null;
  return out;
};

export function normalizeScenarioOutput(payload) {
  const scenes = [];
  for (const x of asList(payload, 'scenes', 'scene')) {
    if (!x || typeof x !== 'object') continue;
    const evidence = firstOf(x, 'evidence', 'basis', 'why');
    scenes.push({
      name: asText(firstOf(x, 'name', 'scene', 'title')),
      trigger: asText(firstOf(x, 'trigger', 'when_triggered')),
      where: asText(x.where),
      when: asText(x.when),
      user_job: asText(firstOf(x, 'user_job', 'job', 'task')),
      pain_if_missing: asText(firstOf(x, 'pain_if_missing', 'pain', 'consequence')),
      sales_share: asText(firstOf(x, 'sales_share', 'share', 'weight')),
      evidence: Array.isArray(evidence) ? evidence.map((e) => asText(e)).filter(Boolean)
        : (evidence ? [asText(evidence)] : []),
      confidence: asText(x.confidence) || 'medium',
    });
  }

  const audiences = [];
  for (const x of asList(payload, 'audiences', 'audience')) {
    if (!x || typeof x !== 'object') continue;
    const censusHint = x.census;
    audiences.push({
      scene_name: asText(firstOf(x, 'scene_name', 'scene')),
      persona: asText(firstOf(x, 'persona', 'name', 'audience')),
      who: asText(firstOf(x, 'who', 'definition')),
      size_hint: asText(firstOf(x, 'size_hint', 'size', 'scale')),
      purchase_motivation: asText(firstOf(x, 'purchase_motivation', 'motivation', 'reason')),
      price_sensitivity: asText(x.price_sensitivity) || 'medium',
      decision_maker: asText(firstOf(x, 'decision_maker', 'buyer')),
      census: censusHint && typeof censusHint === 'object' ? censusHint : null,
      confidence: asText(x.confidence) || 'medium',
    });
  }

  const targeting = [];
  for (const x of asList(payload, 'targeting', 'targets', 'target')) {
    if (!x || typeof x !== 'object') continue;
    targeting.push({
      channel: asText(firstOf(x, 'channel', 'platform')),
      layer: asText(firstOf(x, 'layer', 'type')),
      value: asText(firstOf(x, 'value', 'target', 'label')),
      rationale: asText(firstOf(x, 'rationale', 'why', 'reason')),
      priority: asText(x.priority) || 'medium',
    });
  }

  const exclusions = [];
  for (const x of asList(payload, 'exclusions', 'exclusion')) {
    if (typeof x === 'string') exclusions.push({ persona: x, reason: '' });
    else if (x && typeof x === 'object') {
      exclusions.push({
        persona: asText(firstOf(x, 'persona', 'value', 'name', 'target')),
        reason: asText(firstOf(x, 'reason', 'why', 'rationale')),
      });
    }
  }

  const searchTerms = [];
  for (const x of asList(payload, 'search_terms', 'search_term', 'keywords')) {
    if (typeof x === 'string') searchTerms.push({ term: x, intent: 'generic' });
    else if (x && typeof x === 'object') {
      const term = firstOf(x, 'term', 'keyword', 'value');
      if (term) searchTerms.push({ term: asText(term), intent: asText(x.intent) || 'generic' });
    }
  }

  const risks = [];
  for (const x of asList(payload, 'risks', 'risk')) {
    if (x && typeof x === 'object') {
      const text = asText(firstOf(x, 'detail', 'risk', 'point', 'description') || x);
      const point = asText(x.point);
      const need = asText(firstOf(x, 'need', 'what_to_verify'));
      const parts = [point, text !== point ? text : '', need].filter(Boolean);
      if (parts.length) {
        risks.push(parts.slice(0, 2).join('：') + (need && !parts[parts.length - 1].includes(need) ? `（需补：${need}）` : ''));
      }
    } else if (x) risks.push(asText(x));
  }

  const summary = cleanItem(
    asObject(payload, 'product_summary', 'summary', 'product'),
    ['what_it_is', 'core_value', 'typical_buyer_snapshot'],
  );
  if (!Object.values(summary).some(Boolean) && scenes.length) {
    summary.what_it_is = scenes[0].name;
    summary.core_value = scenes[0].pain_if_missing;
  }

  return {
    product_summary: summary,
    scenes,
    audiences,
    targeting,
    exclusions,
    search_terms: searchTerms,
    risks,
  };
}

// 从模型回复里抠 JSON（兼容 ```json 围栏、前后说明、裸换行、尾逗号）
import { extractJson } from './model-json.mjs';
export { extractJson };

// 对事实卡跑一次结构化分析，返回带官方人数的完整结果。
export async function analyzeScenario(cfg, ai, chatFn, factCard) {
  const { content } = await chatFn(ai, [
    { role: 'system', content: SCENARIO_SYSTEM_PROMPT },
    { role: 'user', content: buildScenarioUserPrompt(factCard) },
  ]);
  const result = normalizeScenarioOutput(extractJson(content));
  // 每个人群到美国人口普查局抓官方人数
  try {
    await fetchCensus(cfg, result.audiences || []);
  } catch {}
  result._meta = {
    model: ai.model || '',
    generated_by: 'panel-ai',
  };
  return result;
}

// ---------------------------------------------------------------------------
// AI 写 Listing（标题 + 五点 + 后台搜索词）
// ---------------------------------------------------------------------------
export const LISTING_SYSTEM_PROMPT = `你是一名资深亚马逊美国站 Listing 文案专家。你根据竞品标题的关键词布局、
买家评论里反复出现的痛点与爽点、以及关键词搜索数据，为一个商品直接写出可上架使用的 Listing。

写作纪律：

1. 每一条文案必须有依据：标题里的词要能在竞品标题或关键词数据里找到出处；
   五点里的卖点要能对应到好评主题或正面回应差评主题。不要写没有依据的空话（premium quality 之类）。

2. 可优化点是核心：先指出竞品普遍没做好的、评论反复抱怨的，然后你的标题和五点必须正面解决它们。
   「别人做不好 + 评论反复要」= 你的卖点。

3. 五点格式（亚马逊主流写法）：每点以全大写短语开头 + 冒号 + 1-2 句正文（整点不超过 240 字符）。
   五点分工要明确：场景/人群、核心功能、差异化（回应差评）、规格兼容、售后保障。

4. 英文文案要地道、具体、有数字和场景；不要堆砌关键词，不要全大写整句，不要承诺做不到的事。

5. 中文说明部分（structure_note / covers / why）是给中国卖家看的，解释每条为什么这么写。

输出严格符合 JSON schema，不要输出额外文字。`;

export function buildListingBriefText(brief) {
  return `请为下面这个商品写出可上架的 Listing（标题候选 + 五点 + 后台搜索词）。

<product_brief>
${JSON.stringify(brief, null, 1)}
</product_brief>

要求：

A. 可优化点（optimizations）
   5-8 条，每条：{point: 竞品/现状的问题, source: 依据（竞品标题普遍缺 X / N 条差评抱怨 Y / 关键词 Z 无竞品覆盖）, how: 你的 Listing 怎么解决}。
   这是整个 Listing 的依据清单，标题和五点必须逐条落实这些点。

B. 标题候选（titles）
   3 个，每个 ≤200 字符，格式建议：品牌(可留空占位) + 核心词 + 关键属性（尺寸/材质/数量）+ 场景或人群词 + 差异化词。
   每个候选附 structure_note（中文，说明这个词布局的思路：核心词位置、覆盖了哪些可优化点）。
   候选之间要有定位差异（例如一个贴主流搜索、一个打差异化卖点、一个面向特定人群）。

C. 五点（bullets）
   5 条，每条：{lead: 全大写开头短语, text: 英文正文（≤240 字符，含换行前的完整句子）,
   covers: 这一点覆盖的内容标签（如 回应差评-尺寸不符 / 场景-冬季收纳 / 关键词-waterproof）,
   why: 中文说明为什么写这条}。
   五点分工：①核心场景+人群 ②核心功能+材质规格 ③差异化（正面回应最集中的差评）④使用兼容/安装/多场景 ⑤售后与保障。

D. 后台搜索词（backend_search_terms）
   一串 ≤250 字节的英文搜索词（空格分隔，不重复标题已有词的完整组合，补充拼写变体与场景词）。

E. 风险提示（risks）
   2-3 条：这些文案里哪些声明需要注意（如尺寸兼容要和实物核对、避免侵权词）。

只输出 JSON，不要 markdown 代码块。输出结构：
{"optimizations": [{"point": "...", "source": "...", "how": "..."}],
 "titles": [{"title": "...", "structure_note": "..."}],
 "bullets": [{"lead": "...", "text": "...", "covers": ["..."], "why": "..."}],
 "backend_search_terms": "...",
 "risks": ["..."]}`;
}

export async function writeListing(ai, chatFn, brief) {
  const { content } = await chatFn(ai, [
    { role: 'system', content: LISTING_SYSTEM_PROMPT },
    { role: 'user', content: buildListingBriefText(brief) },
  ]);
  const result = extractJson(content);

  // 宽容归一化：字段可能改名、dict 也可能当 list 用
  const lst = (key, ...aliases) => {
    for (const k of [key, ...aliases]) {
      const v = result[k];
      if (Array.isArray(v)) return v.filter((x) => x && typeof x === 'object');
      if (v && typeof v === 'object') {
        const inner = Object.values(v).filter((x) => x && typeof x === 'object');
        if (inner.length) return inner;
        for (const x of Object.values(v)) {
          if (Array.isArray(x)) return x.filter((y) => y && typeof y === 'object');
        }
      }
    }
    return [];
  };
  const optimizations = lst('optimizations', 'optimization', 'points', 'issues')
    .map((x) => cleanItem(x, ['point', 'source', 'how'], { how: '' }));
  const titles = lst('titles', 'title_candidates', 'titles_candidates', 'title_options')
    .map((x) => ({
      title: asText(firstOf(x, 'title', 'text', 'candidate')),
      structure_note: asText(firstOf(x, 'structure_note', 'note', 'why')),
    })).filter((t) => t.title);
  const bullets = [];
  for (const x of lst('bullets', 'bullet_points', 'five_points', 'features')) {
    const covers = x.covers;
    bullets.push({
      lead: asText(firstOf(x, 'lead', 'headline', 'title')),
      text: asText(firstOf(x, 'text', 'content', 'body', 'description')),
      covers: Array.isArray(covers) ? covers.map((c) => asText(c)).filter(Boolean)
        : (covers ? [asText(covers)] : []),
      why: asText(firstOf(x, 'why', 'reason', 'note')),
    });
  }
  if (!titles.length && !bullets.length) {
    throw new Error('模型返回里没有标题和五点（可能被截断或格式不符），请重试');
  }
  const searchTerms = asText(firstOf(result, 'backend_search_terms', 'search_terms', 'backend_keywords'));
  const risks = lst('risks', 'risk')
    .map((x) => asText(x.detail || x))
    .concat(Array.isArray(result.risks)
      ? result.risks.filter((r) => typeof r === 'string').map((r) => asText(r))
      : []);
  return {
    optimizations,
    titles,
    bullets,
    backend_search_terms: searchTerms,
    risks: [...new Set(risks)].filter(Boolean),
    _meta: { model: ai.model || '', generated_by: 'panel-ai' },
  };
}

// ---------------------------------------------------------------------------
// 缓存
// ---------------------------------------------------------------------------
export async function loadCachedScenario(cfg, asin) {
  const file = path.join(homeDataDir(cfg), 'scenario_ai', `${String(asin).toUpperCase()}.json`);
  try {
    return JSON.parse(await fsp.readFile(file, 'utf8'));
  } catch {
    return null;
  }
}

export async function saveCachedScenario(cfg, asin, data) {
  const file = path.join(homeDataDir(cfg), 'scenario_ai', `${String(asin).toUpperCase()}.json`);
  await fsp.mkdir(path.dirname(file), { recursive: true });
  await fsp.writeFile(file, JSON.stringify(data, null, 1), 'utf8');
  return file;
}

export async function loadCachedListing(cfg, asin) {
  const file = path.join(homeDataDir(cfg), 'listing_ai', `${String(asin).toUpperCase()}.json`);
  try {
    return JSON.parse(await fsp.readFile(file, 'utf8'));
  } catch {
    return null;
  }
}

export async function saveCachedListing(cfg, asin, data) {
  const file = path.join(homeDataDir(cfg), 'listing_ai', `${String(asin).toUpperCase()}.json`);
  await fsp.mkdir(path.dirname(file), { recursive: true });
  await fsp.writeFile(file, JSON.stringify(data, null, 1), 'utf8');
  return file;
}

export function listingCacheFile(cfg, asin) {
  return path.join(homeDataDir(cfg), 'listing_ai', `${String(asin).toUpperCase()}.json`);
}

export function listingOwnCacheFile(cfg, asin) {
  return path.join(homeDataDir(cfg), 'listing_cache', `${String(asin).toUpperCase()}.json`);
}

export async function readJsonSafe(file) {
  try {
    return JSON.parse(await fsp.readFile(file, 'utf8'));
  } catch {
    return null;
  }
}
