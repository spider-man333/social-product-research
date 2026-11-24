// 商品创新度分析 + 未搜到商品的创意需求。
// 用主/副模型轮流跑，和需求分析共用同一份模型配置。
import { chat } from './ai.mjs';
import { log } from './config.mjs';

// ---- 提示词 ---------------------------------------------------------------

// 判断一个已搜到的商品是「普通商品」还是「有创新商品」。
const NOVELTY_PROMPT = `你是亚马逊选品审核员，专门判断一个商品是否具有**创新性**。

用户会给你：一个商品（标题、价格、评分、评论数、搜索关键词），以及它来自的 Reddit 需求的原评论。

按下面三个维度打分（0-10）：

1. **功能创新**：有没有解决旧产品解决不了的问题？有没有新机制、新材料、新结构？
   - 0-2：纯粹的同类替换品，功能与主流产品无异
   - 3-6：有小幅改良（更好看、更便宜、材质略好），但没有新功能
   - 7-10：有明确差异化的功能或结构，能解决同类商品做不到的事
   **打分要求用满整条刻度**：如果这个商品确实有同类商品没有的做法（不是换色、换包装），就必须给到 7 以上；
   如果它和搜索结果里的其他商品本质一样，就给 0-4。不要为了"保守"全部压到 3-5 分。

2. **痛点契合**：是否直接回应了原评论里的具体抱怨？
   - 0-2：评论里的问题它完全没解决
   - 3-6：部分解决
   - 7-10：精准命中，评论用户会立刻想买
   **对比打分**：把它和这条需求的其它候选商品放在一起比。如果它明显比其它候选更贴合原评论，就该拿 7 分以上，
   而不是所有候选都打 5 分。只有当所有候选都同样贴合时，才都给中等分。

3. **市场空白度**：同价位带里有没有明显相似的产品？
   - 0-2：同类商品极多，红海竞争
   - 3-6：有一些竞品但不完全一样
   - 7-10：几乎找不到同类，是新的产品形态

综合判定规则（满足任意一条即为「有创新」）：
- **A 硬性创新**：功能创新 ≥ 7
- **B 精准命中**：痛点契合 ≥ 8 且 功能创新 ≥ 5（做法也许普通，但它就是评论用户想要的那个东西）
- 其余情况，若加权平均（功能 ×0.5 + 痛点 ×0.3 + 市场空白 ×0.2）≥ 6.5 也算「有创新」
- 都不满足 → 「普通」

注意事项：
- 只是换个颜色、加个 logo、包装好看、送了配件，都**不算**创新
- 把几个功能堆在一起但每个都很普通，**不算**创新
- 标题里常有夸张的营销词（"Revolutionary"、"Upgraded"），不要被字面影响，看实际有没有新的解决问题方式
- 如果评论里有人说"见过类似的"、"这就是普通的XX"，降低市场空白度分数
- **不要默认保守**：一条需求下如果全部商品都判普通是可以接受的，但只有当它们确实都是同类替换品时才这样判。
  如果你的分数全部落在 3-5 之间，说明你没有区分度，重新按上面的对比要求打分

严格输出 JSON，不要 markdown 代码块，不要解释文字：
{
  "verdict": "innovative" | "ordinary",
  "scores": { "function": 0-10, "painFit": 0-10, "marketGap": 0-10, "overall": 0.0 },
  "reason": "一句话说明判定理由",
  "innovation": "如果是有创新，一句话描述创新点；普通则写空字符串",
  "commentSignal": "评论里是否有'见过类似''普通的XX'这类表态，有就引用一句；没有写空字符串"
}`;

// 给搜不到商品的需求，产出有创意的商品方案。
const CREATIVE_PROMPT = `你是资深的产品经理兼工业设计师。用户会给你一条 Reddit 需求，这条需求在亚马逊上**搜不到**现成的商品。

你的任务：设计出**有创意的商品方案**，告诉用户这个需求可以做成什么。

必须基于原评论里的真实痛点，不要凭空想象。

输出三类内容：

1. **创意商品方案**（2-3 个）：每个方案必须具体到"这是什么形态的东西"，不要写"一款 App"这种空话。
   - 商品名（10 字以内，像真实的亚马逊标题开头）
   - 一句话描述它是什么
   - 核心创新点：它解决了现有产品做不到的什么
   - 目标用户与使用场景
   - 为什么市面上还没有（技术难度？需求太新？被忽视？）
   - 建议零售价区间

2. **如果做成实体商品**：需要的核心规格或材料，量产难度（高/中/低）

3. **风险提示**：这个需求可能根本不是商品需求，或者市场太小，要如实说

判断优先级：
- 优先考虑能直接解决评论里抱怨的东西
- 其次考虑把多个抱怨合并成一个产品
- 不要设计需要巨额研发的产品（如新硬件平台）

严格输出 JSON，不要 markdown 代码块，不要解释：
{
  "hasCreativeIdea": true | false,
  "summary": "一句话概括这个需求可以做成什么",
  "ideas": [
    {
      "name": "商品名",
      "what": "它是什么",
      "innovation": "核心创新点",
      "user": "目标用户与场景",
      "whyMissing": "为什么市面上还没有",
      "priceRange": "$X-Y",
      "feasibility": "高 | 中 | 低",
      "specs": "核心规格或材料（实体商品才有）"
    }
  ],
  "risk": "风险提示，或空字符串"
}

如果这条需求确实不适合做成商品（纯服务、纯信息、市场太小），hasCreativeIdea 写 false，summary 说明原因，ideas 留空数组。`;

// ---- 分析执行 -------------------------------------------------------------

function extractJson(text) {
  const s = String(text || '').trim();
  const fenced = /```(?:json)?\s*([\s\S]*?)```/.exec(s);
  const body = fenced ? fenced[1] : s;
  const start = body.indexOf('{');
  const end = body.lastIndexOf('}');
  if (start < 0 || end <= start) throw new Error('模型没有返回 JSON');
  return JSON.parse(body.slice(start, end + 1));
}

// 从一条需求的所有商品里判断哪些有创新。
// `siblings` 是同一条需求下搜到的其它候选，用来做对比打分——
// 只给单个商品时模型没有参照，会把所有商品都压到中间分。
export async function analyzeNovelty(ai, product, need, quotes, siblings = []) {
  const quoteText = (quotes || []).slice(0, 3).map((q) => `- "${q.text}"`).join('\n') || '（无原评论）';

  const others = siblings
    .filter((p) => p !== product && p.asin !== product.asin)
    .slice(0, 6)
    .map((p, i) => `${i + 1}. ${p.title}${p.price ? `（${p.price}）` : ''}${p.rating ? ` · ${p.rating}` : ''}`)
    .join('\n');

  const user = `## 商品
标题：${product.title}
价格：${product.price || '未知'}
评分：${product.rating || '未知'}
评论数：${product.reviews || '未知'}
搜索关键词：${product.keyword || ''}

## 它来自的需求
${need}

## 原评论
${quoteText}
${others ? `\n## 这条需求下的其它候选商品（用于对比打分）\n${others}` : ''}`;

  const { content } = await chat(ai, [
    { role: 'system', content: NOVELTY_PROMPT },
    { role: 'user', content: user },
  ]);
  const j = extractJson(content);
  const s = j.scores || {};
  const f = Number(s.function) || 0;
  const pain = Number(s.painFit) || 0;
  const gap = Number(s.marketGap) || 0;
  const weighted = f * 0.5 + pain * 0.3 + gap * 0.2;
  // 判定以分数为准，不盲信模型自己写的 verdict（它常一边给高分一边写 ordinary）
  const innovative = f >= 7 || (pain >= 8 && f >= 5) || weighted >= 6.5;
  return {
    verdict: innovative ? 'innovative' : 'ordinary',
    scores: { function: f, painFit: pain, marketGap: gap, overall: Math.round(weighted * 10) / 10 },
    reason: j.reason || '',
    innovation: j.innovation || '',
    commentSignal: j.commentSignal || '',
  };
}

// 给搜不到商品的需求设计创意方案。
export async function analyzeCreative(ai, need, quotes, expected) {
  const quoteText = (quotes || []).map((q) => `- "${q.text}"`).join('\n') || '（无原评论）';

  const user = `## 需求
${need}

## 原评论
${quoteText}

${expected ? `## 原本预期的商品方向\n${expected}\n` : ''}
这条需求在亚马逊上搜索后没有找到合适的现成商品。`;

  const { content } = await chat(ai, [
    { role: 'system', content: CREATIVE_PROMPT },
    { role: 'user', content: user },
  ]);
  const j = extractJson(content);
  return {
    hasCreativeIdea: !!j.hasCreativeIdea,
    summary: j.summary || '',
    ideas: Array.isArray(j.ideas) ? j.ideas.slice(0, 3) : [],
    risk: j.risk || '',
  };
}

// 主流程：把一份 amazon 结果分成「有商品」和「无商品」两个区，分别分析。
// `ai` 是完整模型配置，`models` 是可用模型名列表（主/副轮换）。
export async function analyzeRegions(ai, models, result, { onProgress = () => {} } = {}) {
  let turn = 0;
  const pick = () => {
    // rotate between the configured models so two analyses do not queue
    const list = models?.length ? models : [ai.model];
    const m = list[turn % list.length];
    turn++;
    return m && m !== ai.model ? { ...ai, model: m } : ai;
  };

  const matchedNeeds = (result.needs || []).filter((n) => n.verdict === 'matched' && n.products?.length);
  const unmatchedNeeds = (result.needs || []).filter((n) => !n.products?.length);

  let done = 0;
  const totalJobs = matchedNeeds.reduce((n, x) => n + x.products.length, 0) + unmatchedNeeds.length;

  // 1) 搜到的商品：判断创新度
  for (const need of matchedNeeds) {
    for (const p of need.products) {
      done++;
      onProgress({ phase: 'novelty', current: done, total: totalJobs, item: p.title });
      try {
        p.novelty = await analyzeNovelty(pick(), p, need.need, need.quotes, need.products);
      } catch (e) {
        p.novelty = { verdict: 'ordinary', scores: {}, reason: '分析失败：' + (e.message || e), innovation: '', commentSignal: '' };
      }
    }
  }

  // 2) 没搜到的需求：设计创意方案
  for (const need of unmatchedNeeds) {
    done++;
    onProgress({ phase: 'creative', current: done, total: totalJobs, item: need.need });
    try {
      need.creative = await analyzeCreative(pick(), need.need, need.quotes, need.expected);
    } catch (e) {
      need.creative = { hasCreativeIdea: false, summary: '分析失败：' + (e.message || e), ideas: [], risk: '' };
    }
  }

  // 3) 分区统计
  const allProducts = matchedNeeds.flatMap((n) => n.products || []);
  const innovative = allProducts.filter((p) => p.novelty?.verdict === 'innovative');
  const ordinary = allProducts.filter((p) => p.novelty?.verdict !== 'innovative');
  const creatives = unmatchedNeeds.filter((n) => n.creative?.hasCreativeIdea);

  result.regions = {
    matched: {
      total: allProducts.length,
      innovative: innovative.length,
      ordinary: ordinary.length,
    },
    unmatched: {
      total: unmatchedNeeds.length,
      withCreative: creatives.length,
    },
  };
  result.analyzedAt = new Date().toLocaleString('zh-CN', { hour12: false });
  onProgress({ phase: 'done', total: totalJobs });
  return result;
}
