import fsp from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import { findReport, listKindFiles, outPath } from './paths.mjs';
import { loadGlobalRanking } from './ai.mjs';
import { listAmazonDocs } from './amazon-pick.mjs';
import { runAgent } from '../../reddit需求调研/agent/agent.mjs';
import { loadPosts, classify } from '../../reddit需求调研/lib/analyze.js';
import { readFileSync as readStudyFile, existsSync as studyExists } from 'node:fs';

const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
const normalizeNeedKey = (s) => {
  let value = clean(s).toLowerCase();
  // 剥掉括号补充说明（同一需求常见「XX（细节…）」与「XX」两种写法），避免同需求两个条目各跑一条调研
  value = value.replace(/[（(][^（）()]*[）)]/g, ' ');
  if (/(?:\b1\s*[:/]\s*\d+\b|die\s*cast|diecast|合金车模|车模)/i.test(value)) {
    value = value.replace(/hot\s*wheels?|matchbox|maisto|bburago|burago|greenlight|jada\s*toys?|auto\s*world|mini\s*gt|tomica|kyosho|welly|premium|die\s*cast|diecast/gi, ' ')
      .replace(/(?:或|或者|以及|与|和)/g, ' ');
  }
  return value
    .replace(/(?:方向|版本|款式|车型|需求|产品|方案|系列|款|版)$/g, ' ')
    .replace(/[^\p{L}\p{N}]+/gu, '');
};
const norm = (s) => clean(s).toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '');
const slug = (s) => clean(s).replace(/[^\p{L}\p{N}-]+/gu, '-').replace(/-+/g, '-').replace(/^-|-$/g, '').slice(0, 50) || 'need';
const reportName = (need) => `${slug(need)}-${crypto.createHash('sha1').update(norm(need)).digest('hex').slice(0, 8)}.json`;
const aiDedupPath = (cfg) => path.join(cfg.reportDir, 'demand-validation-ai-groups.json');
let aiDedupCache = { at: 0, file: '', value: null, pending: null };
let queueCache = { at: 0, cfgKey: '', value: null, pending: null };

function postSub(url) {
  try { return new URL(url).pathname.match(/^\/r\/([^/]+)/i)?.[1] || ''; } catch { return ''; }
}

export async function loadDemandAiGroups(cfg) {
  const file = aiDedupPath(cfg);
  if (aiDedupCache.value && aiDedupCache.file === file && Date.now() - aiDedupCache.at < 10000) return aiDedupCache.value;
  try {
    const value = JSON.parse(await fsp.readFile(file, 'utf8'));
    aiDedupCache = { at: Date.now(), file, value, pending: null };
    return value;
  } catch { return { groups: [], generatedAt: null, sourceCount: 0 }; }
}

async function saveDemandAiGroups(cfg, data) {
  const file = aiDedupPath(cfg);
  await fsp.writeFile(file, JSON.stringify(data, null, 2), 'utf8');
  aiDedupCache = { at: Date.now(), file, value: data, pending: null };
}

export async function dedupeDemandQueueWithAi(cfg, ai, chat, { onProgress = () => {}, shouldStop = () => false } = {}) {
  const queue = await listDemandValidationQueue(cfg);
  const names = queue.map((x) => x.need);
  if (!names.length) return { sourceCount: 0, groupCount: 0, mergedCount: 0, groups: [] };
  const batchSize = 120;
  const rawGroups = [];
  const batchCount = Math.ceil(names.length / batchSize);
  for (let offset = 0; offset < names.length; offset += batchSize) {
    if (shouldStop()) throw new Error('AI 去重任务已停止');
    const batch = names.slice(offset, offset + batchSize);
    const prompt = `对以下电商需求标题做严格语义去重。目标是把“表达的是同一个消费者问题、相同解决目标”的需求合并；不是按大品类归类。\n必须遵守：\n1. 同一物件在不同尺寸/比例/品牌/版本/系列，若消费目标一致，视为同一需求；把具体型号作为别名保留。\n2. 同一产品大类但核心问题、用途、目标人群或所需功能不同，必须分开。\n3. 只在高置信时合并；拿不准就单独保留，绝不为减少条数强行归类。\n4. 不要把“展示收纳”与“修复替换”混成一个需求；也不要把“展示场景道具”和“素体/关节配件”仅因都是人偶配件而合并，除非标题明确目标一致。\n5. 输出 JSON：{"groups":[{"canonical":"代表需求标题","members":["输入原文1","输入原文2"],"reason":"一句话说明共同需求"}]}。只输出至少含 2 条原文的重复组；每条原文最多属于一组。\n标题列表：${JSON.stringify(batch)}`;
    onProgress({ message: `AI 语义去重 ${Math.floor(offset / batchSize) + 1}/${batchCount}` });
    const { content } = await chat(ai, [
      { role: 'system', content: '你是保守的电商需求聚类审核员。宁可少合并，不可把不同消费目标的需求合并。必须只输出合法 JSON。' },
      { role: 'user', content: prompt },
    ]);
    const text = String(content || '').trim().replace(/^```(?:json)?\s*/i, '').replace(/```\s*$/, '');
    const parsed = JSON.parse(text.slice(text.indexOf('{'), text.lastIndexOf('}') + 1));
    for (const g of parsed.groups || []) {
      const members = [...new Set((Array.isArray(g.members) ? g.members : []).map(clean).filter((x) => batch.includes(x)))];
      if (members.length < 2) continue;
      rawGroups.push({ canonical: clean(g.canonical) || members[0], members, reason: clean(g.reason).slice(0, 500) });
    }
  }
  if (shouldStop()) throw new Error('AI 去重任务已停止');
  const valid = new Set(names);
  const groups = [];
  const claimed = new Set();
  for (const g of rawGroups) {
    const members = g.members.filter((m) => valid.has(m) && !claimed.has(m));
    if (members.length < 2) continue;
    const canonical = members.includes(g.canonical) ? g.canonical : members[0];
    for (const m of members) claimed.add(m);
    groups.push({ canonical, members, reason: g.reason });
  }
  const data = { generatedAt: new Date().toISOString(), sourceCount: names.length, groupCount: groups.length, mergedCount: groups.reduce((n, g) => n + g.members.length - 1, 0), groups };
  await saveDemandAiGroups(cfg, data);
  queueCache = { at: 0, cfgKey: '', value: null, pending: null };
  return data;
}

export async function listDemandValidationQueue(cfg) {
  const cfgKey = `${cfg.reportDir}|${cfg.homeDir || ''}`;
  if (queueCache.value && queueCache.cfgKey === cfgKey && Date.now() - queueCache.at < 10000) return queueCache.value;
  if (queueCache.pending && queueCache.cfgKey === cfgKey) return queueCache.pending;
  const pending = (async () => {
  const map = new Map();
  const reportAliases = new Map();
  const add = (need, type, detail = {}) => {
    need = clean(need);
    if (!need) return;
    const key = normalizeNeedKey(need);
    if (!key) return;
    const row = map.get(key) || { need, types: new Set(), keywords: new Set(), subs: new Set(), sources: new Set(), details: [], aliases: new Set(), priority: 0 };
    if (need.length < row.need.length) row.need = need;
    row.aliases.add(need);
    reportAliases.set(reportName(need), key);
    row.types.add(type);
    row.priority = Math.max(row.priority || 0, Number(detail.priority) || 0);
    for (const k of detail.keywords || []) if (clean(k)) row.keywords.add(clean(k));
    for (const s of detail.subs || []) if (clean(s)) row.subs.add(clean(s).replace(/^r\//i, ''));
    if (detail.source) row.sources.add(detail.source);
    for (const source of detail.sources || []) if (clean(source)) row.sources.add(clean(source));
    if (detail.note) row.details.push(clean(detail.note));
    map.set(key, row);
  };

  const ranking = await loadGlobalRanking(cfg);
  for (const r of ranking?.ranking || []) {
    // 排行榜前 50 类目（按出现次数排名）的需求优先调研
    const rankPriority = Number(r.rank) > 0 && Number(r.rank) <= 50 ? 1 : 0;
    for (const ref of r.needRefs || []) {
      if (typeof ref === 'string') add(ref, '排行榜需求', { keywords: [r.category, r.keywords], note: r.insight, priority: rankPriority });
      else if (ref?.need) add(ref.need, '排行榜需求', { keywords: [r.category, r.keywords], note: r.insight, sources: ref.sources || [ref.source].filter(Boolean), subs: ref.subs || [], priority: rankPriority });
    }
    if (!(r.needRefs || []).length) add(r.category, '排行榜需求', { keywords: [r.keywords], note: r.insight, priority: rankPriority });
  }

  for (const doc of await listAmazonDocs(cfg)) {
    const file = findReport(cfg, doc.jsonName, 'amazon-products');
    if (!file) continue;
    let data;
    try { data = JSON.parse(await fsp.readFile(file, 'utf8')); } catch { continue; }
    for (const n of data.needs || []) {
      const sources = (n.quotes || []).map((q) => q.threadUrl).filter(Boolean);
      const subs = sources.map(postSub).filter(Boolean);
      const detail = { keywords: [n.expected, ...(n.products || []).flatMap((p) => [p.keyword, p.title])], subs, sources, note: n.reason || '', priority: 2 };
      if ((n.products || []).some((p) => p.novelty?.verdict === 'innovative')) add(n.need, '创新商品需求', detail);
      if (n.creative?.hasCreativeIdea) {
        add(n.need, '有创新产品的需求', { ...detail, note: [n.creative.summary, ...(n.creative.ideas || []).map((i) => `${i.name}: ${i.innovation || i.what}`)].filter(Boolean).join('；') });
      }
    }
  }

  const reports = new Set(listKindFiles(cfg, 'demand-validation', (f) => f.endsWith('.json')).map((f) => path.basename(f)));
  const aiGroupsData = await loadDemandAiGroups(cfg);
  for (const g of aiGroupsData.groups || []) {
    const available = g.members.filter((name) => map.has(normalizeNeedKey(name)));
    if (available.length < 2) continue;
    const merged = { need: g.canonical, types: new Set(), keywords: new Set(), subs: new Set(), sources: new Set(), details: [], aliases: new Set() };
    for (const name of available) {
      const part = map.get(normalizeNeedKey(name));
      if (!part) continue;
      for (const x of part.types) merged.types.add(x);
      for (const x of part.keywords) merged.keywords.add(x);
      for (const x of part.subs) merged.subs.add(x);
      for (const x of part.sources) merged.sources.add(x);
      for (const x of part.details) merged.details.push(x);
      for (const x of part.aliases) merged.aliases.add(x);
      map.delete(normalizeNeedKey(name));
    }
    merged.details.push(`AI 语义去重：${g.reason || '语义相同'}`);
    map.set(normalizeNeedKey(g.canonical), merged);
    for (const alias of merged.aliases) reportAliases.set(reportName(alias), normalizeNeedKey(g.canonical));
  }
  for (const reportFile of listKindFiles(cfg, 'demand-validation', (f) => f.endsWith('.json'))) {
    try {
      const saved = JSON.parse(await fsp.readFile(reportFile, 'utf8'));
      const key = normalizeNeedKey(saved.need || '');
      if (key) reportAliases.set(path.basename(reportFile), key);
    } catch {}
  }
  const completedKeys = new Set([...reports].map((f) => reportAliases.get(f)).filter(Boolean));
  const result = [...map.entries()].map(([key, r]) => ({
    need: r.need,
    types: [...r.types],
    keywords: [...r.keywords].slice(0, 12),
    subs: [...r.subs].slice(0, 5),
    sources: [...r.sources].slice(0, 10),
    note: [...new Set(r.details)].filter(Boolean).join('；').slice(0, 1600),
    aliases: [...r.aliases],
    priority: r.priority || 0,
    file: reportName(r.need),
    done: completedKeys.has(key),
  })).sort((a, b) => Number(a.done) - Number(b.done)
    || (b.priority || 0) - (a.priority || 0)
    || a.need.localeCompare(b.need, 'zh-CN'));
  queueCache = { at: Date.now(), cfgKey, value: result, pending: null };
  return result;
  })();
  queueCache = { ...queueCache, cfgKey, pending };
  try { return await pending; } catch (e) { queueCache = { at: 0, cfgKey: '', value: null, pending: null }; throw e; }
}

function buildAgentTask(item, days) {
  const lines = [
    `调研这个商品需求在 Reddit 上的真实讨论：${item.need}`,
    '',
    '研究问题（一行钉死）：讨论这个需求的用户在抱怨什么、自己怎么凑合解决，有多少帖多少人在讨论；从这些痛点和抱怨里能提炼出什么创新点？目标用户是谁？',
    `调研时间窗：${days} 天。probe 时传 days=${days}；如超出页数预算会自动缩窗，缩窗后直接继续，不要重新探活。`,
    '',
  ];
  if (item.keywords?.length) lines.push(`参考关键词：${item.keywords.join(' / ')}`);
  if (item.subs?.length) lines.push(`已知来源社区（优先 probe 这些）：r/${item.subs.join(', r/')}`);
  if (item.note) lines.push(`选品系统线索（仅作背景，不得直接当结论）：${item.note.slice(0, 600)}`);
  lines.push(
    '',
    '报告语言：全文用中文撰写——结论、痛点清单、主题名、创新点、需补调研全部中文；引用用户原话时保留英文原文并附中文翻译。主题表（themes）的主题名用中文，正则仍匹配英文内容。',
    '社区与帖子要抓全：所有与需求相关的社区都纳入 probe；窗口内全量抓取，一次 probe + 一次 fetch 完成，不要重复抓取（断点续传会跳过已抓数据）。抓取很快（7 个社区 2000 帖约 3 分钟），不要为省时间缩样本。',
    '轮数预算（你最多 24 轮，超了任务直接失败）：create 1 轮、probe 1 轮、fetch 1-2 轮、themes 1 轮、analyze 1 轮、comments 1 轮、report 1 轮、verify 1-2 轮、修正 ≤3 轮。任何一步不许反复重跑；相关性低也不要 delete 重做，直接写报告并在「矛盾与不确定」注明样本偏差。',
    '禁止调用 action=read（回执里已包含全部产物：分析回执就是 analysis.md、评论回执就是 comments.md，重读纯浪费轮数）；也不要对已保存的主题表重复保存、不要重跑 analyze/comments，除非你刚改了 themes。',
    '报告篇幅：每节直给结论，正文 ≤800 字（来源清单不计）；不要复述分析回执全文。',
    '',
    '抓取重点是痛点、需求和抱怨：抱怨/求助类帖优先入集，纯晒单展示帖不算需求证据。两种抓取模式：①常规 sub 采样（probe→fetch）；②action="keyword_fetch" 关键词扫荡——当需求更可能散落在评论区或非专属社区（政策/安检/装备规定/吐槽类话题），选 5-15 个话题会路过的宽社区、query 传 2-4 个关键词变体（逗号分隔）直接搜锚帖再补刀；常规采样后 analyze 相关性 <30% 或痛点帖太少时也切换到此模式。报告在固定格式基础上，必须逐项回答以下三件事，全部用数据说话、附原帖链接：',
    '1. 需求有多少——多少帖、多少人在讨论：引用有效样本帖数、去重后独立作者数、时间窗与社区构成、抱怨类/求助类各多少帖。数据不足写「需补调研：X」，禁止编造。',
    '2. 讨论了什么——主题清单：按评分卡得分排序列出用户讨论/抱怨的主题，每个主题标注命中帖数、严重度、趋势，各附 1 条代表帖链接。',
    '3. 创新点在哪——从痛点里提炼，不许凭空设想：用户抱怨现有方案的什么（材质/尺寸/价格/耐用/安装/清理…）；有哪些自制、改装、绕行做法（这些直接暴露产品缺口）；哪些抱怨反复出现但市场上没有现成方案。每个创新点必须标注「依据的抱怨主题 + 代表帖链接 + 一句差异化方向」。',
  );
  return lines.join('\n');
}

// 用调研原始数据算精确的需求量级：多少帖、多少独立作者、讨论了什么。
function studyStats(studyDir, scopeRegexSource) {
  try {
    const { posts } = loadPosts(path.join(studyDir, 'data'));
    if (!posts.length) return null;
    let relevant = posts;
    if (scopeRegexSource) {
      try { const rx = new RegExp(scopeRegexSource, 'i'); relevant = posts.filter((p) => rx.test(`${p.title || ''} ${p.selftext || ''}`)); } catch {}
    }
    const authors = new Set(relevant.map((p) => String(p.author || '').toLowerCase()).filter((a) => a && a !== '[deleted]' && a !== 'automoderator' && !a.endsWith('_bot')));
    const buckets = { complaint: 0, help: 0, showcase: 0, praise: 0, other: 0 };
    for (const p of relevant) buckets[classify(p)]++;
    const subs = {};
    for (const p of relevant) subs[p.subreddit || '?'] = (subs[p.subreddit || '?'] || 0) + 1;
    const span = relevant.map((p) => p.created_utc || 0).filter(Boolean);
    return {
      total: posts.length,
      relevant: relevant.length,
      authors: authors.size,
      buckets,
      subs: Object.entries(subs).sort((a, b) => b[1] - a[1]).slice(0, 8).map(([name, count]) => ({ sub: name, count })),
      window: span.length ? { from: new Date(Math.min(...span) * 1000).toISOString().slice(0, 10), to: new Date(Math.max(...span) * 1000).toISOString().slice(0, 10) } : null,
    };
  } catch { return null; }
}

function statsMarkdown(stats) {
  if (!stats) return '';
  const b = stats.buckets || {};
  const subLine = (stats.subs || []).map((s) => `r/${s.sub} ${s.count} 帖`).join('、');
  return [
    '## 需求量级（系统按调研原始数据统计）',
    '',
    `- 抓取 ${stats.total} 帖，其中与需求相关 ${stats.relevant} 帖${stats.window ? `（时间窗 ${stats.window.from} ~ ${stats.window.to}）` : ''}`,
    `- 去重后 **${stats.authors} 个独立作者**在讨论这个东西`,
    `- 讨论内容分类：抱怨 ${b.complaint || 0} 帖 · 求助 ${b.help || 0} 帖 · 展示 ${b.showcase || 0} 帖 · 称赞 ${b.praise || 0} 帖 · 其他 ${b.other || 0} 帖`,
    subLine ? `- 社区构成：${subLine}` : '',
    '',
  ].filter((x) => x !== '').join('\n');
}

export async function runDemandValidation(cfg, ai, chat, item, { onProgress = () => {}, shouldStop = () => false } = {}) {
  if (!item?.need) throw new Error('缺少需求');
  if (shouldStop()) throw new Error('需求验证阶段已停止');
  if (!ai?.baseUrl || !ai?.apiKey) throw new Error('未配置模型中转站（调研智能体需要 baseUrl + apiKey）');
  // loadAiConfig 已把模型收紧到白名单（deepseek-v4.1-flash / glm-5.3-flash）
  const model = ai.model;
  if (!model) throw new Error('未配置白名单内模型');

  // 调研数据统一落在本项目 reports/reddit-studies/ 下（智能体的工具层按此 env 解析）
  const studiesRoot = path.join(cfg.reportDir, 'reddit-studies');
  process.env.RR_STUDIES_ROOT = studiesRoot;
  // 页数预算放宽：抓全优先，probe 不要把窗口压得太窄（默认 20 页 ≈ 2000 帖）
  process.env.RR_PAGE_BUDGET = '60';
  process.env.RR_MAX_PAGES = '600';
  await fsp.mkdir(studiesRoot, { recursive: true });

  const hash = crypto.createHash('sha1').update(norm(item.need)).digest('hex').slice(0, 8);
  const studyName = `需求验证-${slug(item.need).slice(0, 40)}-${hash}`;
  const days = Math.max(7, Math.min(365, Number(cfg.demand?.days) || 90));
  const task = buildAgentTask(item, days);
  onProgress({ message: '调研智能体启动（七步流程，需数分钟）' });

  const { finalText, rounds, actions } = await runAgent({
    baseUrl: ai.baseUrl,
    apiKey: ai.apiKey,
    model,
    task,
    maxRounds: 24,
    log: (line) => onProgress({ message: String(line).slice(0, 160) }),
  });

  // 读调研库里的完整报告与数字闭环状态
  const studyDir = path.join(studiesRoot, studyName);
  let verified = null;
  let scope = '';
  try {
    const meta = JSON.parse(readStudyFile(path.join(studyDir, 'project.json'), 'utf8'));
    verified = meta.verified ?? null;
    scope = typeof meta.scope === 'string' ? meta.scope : '';
  } catch {}
  let reportMd = '';
  const studyReportFile = path.join(studyDir, 'report.md');
  if (studyExists(studyReportFile)) reportMd = readStudyFile(studyReportFile, 'utf8');

  // 用原始数据精确统计：多少帖、多少人、讨论了什么
  const stats = studyStats(studyDir, scope);
  const statsMd = statsMarkdown(stats);

  const md = [statsMd, reportMd || finalText].filter(Boolean).join('\n');
  const jsonPath = await outPath(cfg, 'demand-validation', reportName(item.need));
  const mdPath = await outPath(cfg, 'demand-validation', reportName(item.need).replace(/\.json$/, '.md'));
  const saved = {
    need: item.need,
    types: item.types,
    generatedAt: new Date().toISOString(),
    engine: 'reddit需求调研 v0.3.0 agent',
    study: { name: studyName, rounds, actions, verified },
    stats,
    summary: finalText,
    report: md,
  };
  await fsp.writeFile(jsonPath, JSON.stringify(saved, null, 2), 'utf8');
  await fsp.writeFile(mdPath, md, 'utf8');
  queueCache = { at: 0, cfgKey: '', value: null, pending: null };
  return { file: path.basename(jsonPath), report: path.basename(mdPath), study: studyName, rounds, actions, verified, stats };
}

// 连续失败的需求：落一份失败标记（也算 done），避免堵住整条队列。
export async function saveFailedDemand(cfg, item, error) {
  const jsonPath = await outPath(cfg, 'demand-validation', reportName(item.need));
  const saved = {
    need: item.need,
    types: item.types || [],
    generatedAt: new Date().toISOString(),
    engine: 'reddit需求调研 v0.3.0 agent',
    failed: true,
    error: String(error || '').slice(0, 800),
    summary: '',
    report: '',
  };
  await fsp.writeFile(jsonPath, JSON.stringify(saved, null, 2), 'utf8');
  queueCache = { at: 0, cfgKey: '', value: null, pending: null };
  return path.basename(jsonPath);
}

export async function listDemandValidationReports(cfg) {
  const files = listKindFiles(cfg, 'demand-validation', (f) => f.endsWith('.json'));
  const reports = [];
  for (const file of files) {
    try {
      const d = JSON.parse(await fsp.readFile(file, 'utf8'));
      reports.push({
        file: path.basename(file), need: d.need, types: d.types || [],
        generatedAt: d.generatedAt, sample: d.sample ?? null,
        engine: d.engine || 'legacy',
        failed: d.failed === true, error: d.error || '',
        verified: d.study?.verified ?? null, rounds: d.study?.rounds ?? null,
        relevant: d.stats?.relevant ?? null, authors: d.stats?.authors ?? null,
        subs: d.plan?.subs || d.study?.actions || [],
      });
    } catch {}
  }
  return reports.sort((a, b) => Number(a.failed || false) - Number(b.failed || false) || String(b.generatedAt).localeCompare(String(a.generatedAt)));
}

export async function readDemandValidationReport(cfg, name) {
  const safe = path.basename(String(name || ''));
  if (!/^[\p{L}\p{N}-]+-[a-f0-9]{8}\.md$/u.test(safe)) throw new Error('bad report name');
  const file = findReport(cfg, safe, 'demand-validation');
  if (!file) return null;
  return fsp.readFile(file, 'utf8');
}
