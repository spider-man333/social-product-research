// 全流程自动化：采集 → 插件转化 → AI 需求分析 → AI 推测商品 → 亚马逊选品 → 市场验证
// 每个阶段只消费上游新产出，运行结束后回头再跑，形成持续流水线。
import fsp from 'node:fs/promises';
import fs from 'node:fs';
import path from 'node:path';
import { log } from './config.mjs';
import { collect } from './collector.mjs';
import { ensureBrowser, checkLogin, cleanupBadTabs, ensureHealthyTab } from './browser.mjs';
import { listUrlDocs, convertDocs } from './plugin.mjs';
import {
  loadAiConfig, chat, listAnalysisPool, analyzeDocs,
  listProductDocs, guessProductsForDocs, listAnalysisReports, generateGlobalRanking,
  analysisModels, withModel, pickModelForTurn,
} from './ai.mjs';
import { findReport } from './paths.mjs';
import { marketDbHealthy, verifyMarkets } from './market-verify.mjs';
import { sellerspriteThrottleStatus } from './sellersprite.mjs';
import {
  listProductDocsReady, pickFromProductDoc, listAmazonDocs, parseProductDoc, loadAmazonResult,
} from './amazon-pick.mjs';
import { analyzeRegions } from './amazon-analyze.mjs';
import { buildSearchTrend, saveTrendReport, pickTrackableProducts, keywordApiHealthy } from './search-trend.mjs';
import {
  listPlanCandidates, fetchPlan, analyzeImprovement, savePlan, loadPlan, planApiHealthy,
  openSellerspriteLogin, waitForSellerspriteLogin, checkSellerspriteLogin,
} from './product-plan.mjs';
import { outPath } from './paths.mjs';
import { listDemandValidationQueue, runDemandValidation, saveFailedDemand } from './demand-validation.mjs';
import { listSourcingPending, runSourcing } from './sourcing.mjs';
export const STAGES = [
  { key: 'collect', name: '采集 URL' },
  { key: 'convert', name: '插件转化' },
  { key: 'analyze', name: 'AI 需求分析' },
  { key: 'product', name: 'AI 推测商品' },
  { key: 'amazon', name: '亚马逊选品' },
  { key: 'demand', name: '需求验证' },
  { key: 'market', name: '市场验证' },
  { key: 'sourcing', name: '供应商' },
  { key: 'trend', name: '搜索趋势' },
  { key: 'plan', name: '产品运营计划' },
];
export const STAGE_KEYS = STAGES.map((s) => s.key);

export function pipelineStatusTemplate() {
  return {
    running: false,
    phase: 'idle',
    message: '空闲',
    round: 0,
    stageIndex: 0,
    stageKey: '',
    stageName: '',
    stageDetail: '',
    lastRound: null,
    lastError: null,
    history: [],
  };
}

// ---- window helpers -------------------------------------------------------
function parseHM(s) {
  const m = /^(\d{1,2}):(\d{2})$/.exec(String(s || '').trim());
  if (!m) return null;
  const h = Number(m[1]), mi = Number(m[2]);
  return h >= 0 && h < 24 && mi >= 0 && mi < 60 ? h * 60 + mi : null;
}
function parseDate(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(s || '').trim());
  return m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])) : null;
}

export function inPipelineWindow(cfg, now = new Date()) {
  const s = cfg.pipeline || {};
  // count mode is manual-only, so there is never an auto window
  if (s.mode !== 'date' || !s.enabled) return false;

  const start = parseHM(s.start), end = parseHM(s.end);
  if (start == null || end == null) return false;

  const cur = now.getHours() * 60 + now.getMinutes();
  const crossMidnight = start > end;
  const day = new Date(now.getFullYear(), now.getMonth(), now.getDate());

  const dStart = parseDate(s.dateStart);
  const dEnd = parseDate(s.dateEnd);
  const sameDay = (a, b) => a && b && a.getTime() === b.getTime();

  // time-of-day check
  const timeOk = crossMidnight ? (cur >= start || cur < end) : (cur >= start && cur < end);
  if (!timeOk) return false;

  // date-range check. A midnight-crossing window is one *session* that starts
  // on day D and ends on D+1 morning; the session belongs to D.
  const sessionDay = (crossMidnight && cur < end)
    ? new Date(day.getTime() - 86400000)
    : day;

  if (dStart && sessionDay < dStart) return false;
  if (dEnd && sessionDay > dEnd) return false;

  // With a date range set, the session must start on a day inside the range —
  // a session that begins after dEnd is out even if it crosses into it.
  if (crossMidnight && dEnd && sessionDay > dEnd) return false;

  return true;
}

// ---- persistence of the run log -------------------------------------------
const logFile = (cfg) => path.join(path.dirname(cfg.stateFile), 'pipeline-log.json');

export async function loadPipelineLog(cfg) {
  try {
    return JSON.parse((await fsp.readFile(logFile(cfg), 'utf8')).replace(/^﻿/, ''));
  } catch {
    return { rounds: [] };
  }
}
async function appendPipelineLog(cfg, entry) {
  const data = await loadPipelineLog(cfg);
  data.rounds.unshift(entry);
  data.rounds = data.rounds.slice(0, 100);
  const tmp = `${logFile(cfg)}.tmp`;
  await fsp.writeFile(tmp, JSON.stringify(data, null, 2), 'utf8');
  await fsp.rename(tmp, logFile(cfg)).catch(() => {});
  return data;
}

// ---- pending-work probes --------------------------------------------------
// Each returns the work items still missing at that stage, so a round is
// idempotent and only ever moves new material forward.
async function pendingConvert(cfg) {
  const docs = await listUrlDocs(cfg);
  return docs.filter((d) => d.fresh > 0);
}
async function pendingAnalyze(cfg) {
  return listAnalysisPool(cfg); // combined docs with no report yet
}
async function pendingProduct(cfg) {
  const reports = await listAnalysisReports(cfg);
  const have = new Set((await listProductDocs(cfg)).map((d) => d.source));
  return reports.filter((r) => r.verdict === 'has' && !have.has(r.name));
}
async function pendingAmazon(cfg) {
  // only docs with real keywords count as pending work; a doc the model judged
  // to have no concrete products would otherwise fail every round
  const products = await listProductDocsReady(cfg);
  const have = new Set((await listAmazonDocs(cfg)).map((d) => d.source));
  const out = products.filter((p) => p.keywords > 0 && !have.has(p.name)).map((p) => p.name);

  // back-fill region analysis for results produced before 分区分析 was wired
  // into the pipeline, so old docs stop showing 「尚未做创新度分析」
  for (const d of await listAmazonDocs(cfg)) {
    if (!d.productCount) continue;
    const file = findReport(cfg, d.jsonName, 'amazon-products');
    if (!file) continue;
    try {
      const j = JSON.parse(await fsp.readFile(file, 'utf8'));
      if (!j.regions && (j.needs || []).some((n) => n.products?.length)) out.push(d.jsonName);
    } catch {}
  }
  return out;
}

// Amazon results that have products but no market-zone info yet.
async function pendingMarketVerify(cfg) {
  const results = await listAmazonDocs(cfg);
  const out = [];
  for (const d of results) {
    if (!d.productCount) continue;
    const file = findReport(cfg, d.jsonName, 'amazon-products');
    if (!file) continue;
    try {
      const j = JSON.parse(await fsp.readFile(file, 'utf8'));
      if (j.verifiedAt) continue; // already verified this result set
      const hasProducts = (j.needs || []).some((n) => n.products?.length);
      if (hasProducts) out.push({ name: d.jsonName, source: d.source });
    } catch {}
  }
  return out;
}

// Amazon results that have been market-verified but have no trend report yet,
// and contain at least one product worth tracking.
async function pendingTrend(cfg) {
  if (!(await keywordApiHealthy())) return [];
  const out = [];
  for (const d of await listAmazonDocs(cfg)) {
    if (!d.productCount) continue;
    const jsonFile = findReport(cfg, d.jsonName, 'amazon-products');
    const trendFile = findReport(cfg, d.jsonName.replace(/\.amazon\.json$/i, '.trend.json'), 'amazon-products');
    if (!jsonFile || trendFile) continue; // already has a trend report
    try {
      const j = JSON.parse(await fsp.readFile(jsonFile, 'utf8'));
      if (!j.verifiedAt) continue; // market verification must run first
      if (pickTrackableProducts(j).length) out.push(d.jsonName);
    } catch {}
  }
  return out;
}

// 非季节性商品里有还没生成运营计划的。
async function pendingPlan(cfg) {
  if (!(await planApiHealthy(cfg))) return [];
  const items = await listPlanCandidates(cfg);
  const out = [];
  for (const it of items) {
    if (await loadPlan(cfg, it.asin)) continue;
    out.push(it);
  }
  return out;
}

// ---- collect-only round (used by the concurrent collector worker) ----------
// Does the browser prep + collection and returns, leaving the backlog for the
// downstream workers to pick up.
export async function runCollectOnly(cfg, { onProgress = () => {}, collectCount = null } = {}) {
  const round = {
    startedAt: new Date().toLocaleString('zh-CN', { hour12: false }),
    stages: {},
    startedMs: Date.now(),
    kind: 'collect',
  };

  onProgress({ stageKey: 'collect', stageName: '采集 URL', detail: '准备浏览器' });
  await ensureBrowser(cfg);
  const closed = await cleanupBadTabs(cfg);
  if (closed) log(`清理了 ${closed} 个异常标签页`);
  try {
    await ensureHealthyTab(cfg);
  } catch (e) {
    throw new Error('无法建立可用的 Reddit 标签页：' + (e.message || e));
  }
  const login = await checkLogin(cfg);
  if (!login.loggedIn) {
    throw new Error(`Reddit 未登录或标签页无响应（${login.reason || 'unknown'}）：请先在调试 Chrome 中打开 reddit.com 并登录`);
  }

  const runCfg = { ...cfg, maxPosts: Number(collectCount) || Number(cfg.countMode?.count) || cfg.maxPosts };
  const { posts } = await collect(runCfg, {
    onProgress: (p) => onProgress({ stageKey: 'collect', stageName: '采集 URL', detail: p.message || '' }),
  });
  round.stages.collect = { completed: posts.length };
  round.finishedAt = new Date().toLocaleString('zh-CN', { hour12: false });
  round.ms = Date.now() - round.startedMs;
  await appendPipelineLog(cfg, round);
  return round;
}

// ---- one round ------------------------------------------------------------
export async function runPipelineRound(cfg, opts = {}) {
  const {
    onProgress = () => {},
    collectCount = null,
    skipCollect = false,
  } = opts;

  const round = {
    startedAt: new Date().toLocaleString('zh-CN', { hour12: false }),
    stages: {},
    startedMs: Date.now(),
  };

  onProgress({ stageKey: 'collect', stageName: '采集 URL', detail: '准备浏览器' });
  await ensureBrowser(cfg);
  const closed = await cleanupBadTabs(cfg);
  if (closed) log(`清理了 ${closed} 个异常标签页`);
  // a tab stuck mid-navigation would hang every CDP call; make sure a live one exists
  try {
    await ensureHealthyTab(cfg);
  } catch (e) {
    throw new Error('无法建立可用的 Reddit 标签页：' + (e.message || e));
  }
  const login = await checkLogin(cfg);
  if (!login.loggedIn) {
    throw new Error(`Reddit 未登录或标签页无响应（${login.reason || 'unknown'}）：请先在调试 Chrome 中打开 reddit.com 并登录`);
  }

  // 1) collect
  if (!skipCollect) {
    const runCfg = { ...cfg, maxPosts: Number(collectCount) || Number(cfg.countMode?.count) || cfg.maxPosts };
    let count = 0;
    const { posts } = await collect(runCfg, { onProgress: (p) => onProgress({ stageKey: 'collect', stageName: '采集 URL', detail: p.message || '' }) });
    count = posts.length;
    round.stages.collect = { completed: count };
  } else {
    round.stages.collect = { skipped: true };
  }

  // 2) convert (only URL docs that still have unconverted URLs)
  const convPending = await pendingConvert(cfg);
  if (convPending.length) {
    onProgress({ stageKey: 'convert', stageName: '插件转化', detail: `${convPending.length} 个文档待转化` });
    try {
      const r = await convertDocs(cfg, convPending.map((d) => d.name), {
        onProgress: (p) => onProgress({ stageKey: 'convert', stageName: '插件转化', detail: p.message || p.doc || '' }),
      });
      round.stages.convert = { docs: convPending.length, posts: r.merged?.posts ?? 0 };
    } catch (e) {
      round.stages.convert = { error: String(e.message || e) };
    }
  } else {
    round.stages.convert = { skipped: true, reason: '没有待转化的 URL' };
  }

  // 3) analyze (no report yet)
  const ai = await loadAiConfig(cfg);
  if (!ai.baseUrl || !ai.model) {
    round.stages.analyze = { skipped: true, reason: '未配置模型' };
    round.stages.product = { skipped: true };
    round.stages.amazon = { skipped: true };
    round.finishedAt = new Date().toLocaleString('zh-CN', { hour12: false });
    round.ms = Date.now() - round.startedMs;
    await appendPipelineLog(cfg, round);
    return round;
  }

  const aiPending = await pendingAnalyze(cfg);
  if (aiPending.length) {
    onProgress({ stageKey: 'analyze', stageName: 'AI 需求分析', detail: `${aiPending.length} 个汇总文档` });
    const results = await analyzeDocs(cfg, ai, aiPending.map((d) => d.name), {
      onProgress: (p) => onProgress({ stageKey: 'analyze', stageName: 'AI 需求分析', detail: `${p.doc || ''} ${p.batchIndex ? `分批 ${p.batchIndex}/${p.batchTotal}` : ''}` }),
    });
    round.stages.analyze = {
      docs: aiPending.length,
      ok: results.filter((r) => r.ok).length,
      failed: results.filter((r) => !r.ok).length,
    };
  } else {
    round.stages.analyze = { skipped: true, reason: '分析池已空' };
  }

  // 4) product guess (reports marked 有需求 that lack a product doc)
  const prodPending = await pendingProduct(cfg);
  if (prodPending.length) {
    onProgress({ stageKey: 'product', stageName: 'AI 推测商品', detail: `${prodPending.length} 份报告` });
    const results = await guessProductsForDocs(cfg, ai, prodPending.map((r) => r.name), {
      onProgress: (p) => onProgress({ stageKey: 'product', stageName: 'AI 推测商品', detail: p.doc || '' }),
    });
    round.stages.product = { docs: prodPending.length, ok: results.filter((r) => r.ok).length };
  } else {
    round.stages.product = { skipped: true, reason: '没有新的「有需求」报告' };
  }

  // 5) amazon (product docs without a pick result)
  const amzPending = await pendingAmazon(cfg);
  if (amzPending.length) {
    const results = [];
    for (let i = 0; i < amzPending.length; i++) {
      onProgress({ stageKey: 'amazon', stageName: '亚马逊选品', detail: `${i + 1}/${amzPending.length} ${amzPending[i].name}` });
      try {
        const r = await pickFromProductDoc(cfg, ai, chat, amzPending[i].name, {
          onProgress: (p) => onProgress({ stageKey: 'amazon', stageName: '亚马逊选品', detail: p.message || '' }),
        });
        results.push({ ok: true, matched: r.result.matchedNeeds, total: r.result.totalNeeds });
      } catch (e) {
        results.push({ ok: false, error: String(e.message || e) });
      }
    }
    round.stages.amazon = { docs: amzPending.length, ok: results.filter((r) => r.ok).length, results };
  } else {
    round.stages.amazon = { skipped: true, reason: '没有待选品的商品文档' };
  }

  round.finishedAt = new Date().toLocaleString('zh-CN', { hour12: false });
  round.ms = Date.now() - round.startedMs;
  await appendPipelineLog(cfg, round);
  return round;
}

// ---- concurrent stage workers ---------------------------------------------
// Producer/consumer: collection runs continuously and fast, piling up URL
// docs; the downstream stages each run their own loop and drain that backlog
// in parallel instead of waiting for collection to finish.
//
// Concurrency rules:
//   convert  - one at a time (drives the browser extension)
//   analyze  - up to N docs at once (AI calls, bounded)
//   product  - up to N docs at once (AI calls)
//   amazon   - strictly serial (Amazon search must be paced)
export function resetSellerspriteBackoff() {
  // 由面板在用户明确完成人工验证后调用，允许后台 worker 重新取任务。
  // 不触发请求，只清状态和退避时间。
  for (const reset of sellerSpriteResetters) {
    try { reset(); } catch {}
  }
}
const sellerSpriteResetters = new Set();

export function startPipeline(cfg, {
  onProgress = () => {},
  onRoundDone = () => {},
  isBusy = () => false,
  setStageStatus = () => {},
} = {}) {
  let stopped = false;
  const timers = [];
  let collectLooping = false;
  // 阶段级开关：用户可以单独停掉某个阶段，其它阶段照常跑。
  // key -> false 表示已暂停；重新启用时把 resumeAt 推到未来，让已暂停的
  // 循环先退出再重新进入（pump 里沉睡的那个循环醒来后会直接 return）。
  const stageEnabled = new Map();
  const workerRestarters = new Map();

  // 启停状态持久化：重启服务后保持用户手动停止的阶段不动。
  // 否则重启会清零，下游 worker 立刻开始清积压，可能违背
  // 「先不要动卖家精灵」这类约束。
  const stageEnabledFile = path.join(path.dirname(cfg.stateFile), 'stage-enabled.json');
  const saveStageEnabled = () => {
    try {
      const obj = {};
      for (const k of STAGE_KEYS) obj[k] = stageEnabled.get(k) !== false;
      fs.mkdirSync(path.dirname(stageEnabledFile), { recursive: true });
      fs.writeFileSync(stageEnabledFile, JSON.stringify(obj, null, 2), 'utf8');
    } catch {}
  };
  try {
    // PowerShell 写的 UTF-8 带 BOM，JSON.parse 会抛错，先剥掉
    const saved = JSON.parse(fs.readFileSync(stageEnabledFile, 'utf8').replace(/^﻿/, ''));
    for (const k of STAGE_KEYS) stageEnabled.set(k, saved[k] !== false);
  } catch {
    for (const k of STAGE_KEYS) stageEnabled.set(k, true);
  }

  const isStageOn = (key) => stageEnabled.get(key) !== false;

  const sendStageControl = (key, enabled) => {
    if (setStageStatus && key) {
      setStageStatus(key, enabled
        ? { running: false, phase: 'idle', message: '已恢复，等待下一轮任务' }
        : { running: false, phase: 'stopped', message: '已被手动停止' });
    }
  };

  const windowOpen = () => !stopped && cfg.pipeline?.enabled && inPipelineWindow(cfg);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // interruptible pause that ends early when the window closes
  const rest = async (ms) => {
    const end = Date.now() + ms;
    while (Date.now() < end && windowOpen() && isStageOn('collect')) await sleep(Math.min(3000, end - Date.now()));
  };

  const stage = (key, name) => (detail) => onProgress({ phase: 'stage', stageKey: key, stageName: name, detail });

  // ---- collector: keeps producing ----
  const collectWorker = async () => {
    if (collectLooping) return;
    if (!isStageOn('collect')) return;
    collectLooping = true;
    try {
      while (windowOpen() && isStageOn('collect')) {
        const say = stage('collect', '采集 URL');
        say('开始采集');
        setStageStatus('collect', { running: true, phase: 'collecting', message: '准备浏览器' });
        let round;
        try {
          round = await runCollectOnly(cfg, {
            collectCount: cfg.pipeline.maxPostsPerRound,
            onProgress: (p) => {
              say(p.message || '');
              setStageStatus('collect', { running: true, phase: 'collecting', message: p.detail || p.message || '' });
            },
          });
        } catch (e) {
          round = { error: String(e.message || e), finishedAt: new Date().toLocaleString('zh-CN', { hour12: false }) };
          // a dead Chrome is recovered by noteFailure; only log real errors
          const dead = await noteFailure(e);
          if (!dead) {
            onProgress({ phase: 'error', message: round.error });
            setStageStatus('collect', { running: false, phase: 'error', lastError: round.error });
          }
        }
        setStageStatus('collect', {
          running: false, phase: 'idle',
          message: `本轮采集 ${round.stages?.collect?.completed ?? 0} 条`,
        });
        onProgress({ phase: 'round-done', round });
        try { await onRoundDone(round); } catch {}
        say('本轮完成，1 分钟后继续');
        await rest(60 * 1000);
      }
    } finally {
      collectLooping = false;
      setStageStatus('collect', { running: false, phase: 'idle' });
    }
  };

  // ---- downstream workers: each drains its own backlog ----
  // A dead debug browser surfaces as "fetch failed" from every stage. When that
  // happens we re-arm the browser once and back off a little, instead of
  // spinning through hundreds of failures.
  let browserDeadUntil = 0;
  const noteFailure = async (err) => {
    const msg = String(err?.message || err || '');
    if (!/fetch failed|ECONNREFUSED|socket hang up|CDP socket closed|Cannot connect/i.test(msg)) return false;
    if (Date.now() < browserDeadUntil) return true; // already known, stay quiet
    browserDeadUntil = Date.now() + 60 * 1000;
    log('检测到调试浏览器不可用，尝试重新建立连接…');
    try {
      await ensureBrowser(cfg);
      await cleanupBadTabs(cfg);
      await ensureHealthyTab(cfg, 'collect');
      log('调试浏览器已恢复');
      browserDeadUntil = 0;
    } catch (e) {
      log('浏览器重连失败，60 秒后重试：' + String(e.message || e).slice(0, 80));
    }
    return true;
  };

  const makeWorker = ({ key, name, pending, handle, slots = 1, idleMs = 15000 }) => {
    let running = 0;
    let looping = false;
    let retryUntil = 0;
    let lastFailure = '';
    let loginPrompted = false;
    const resetSellersprite = () => {
      retryUntil = 0;
      lastFailure = '';
      setStageStatus(key, { running: false, phase: 'idle', message: '风控暂停已人工解除，等待下一轮任务' });
    };
    sellerSpriteResetters.add(resetSellersprite);

    const pump = async () => {
      if (looping) return;
      looping = true;
      try {
        // downstream stages drain their backlog whenever there IS one — no
        // window gating. The date window only controls the auto-collector.
        while (!stopped) {
          // 用户单独停掉了这个阶段：保持睡眠，不取任务、不发请求。
          // 恢复时 rerunWorker 会重新拉起 pump。
          if (!isStageOn(key)) {
            setStageStatus(key, { running: false, phase: 'stopped', message: '已被手动停止' });
            await sleep(5000);
            if (!isStageOn(key)) { looping = false; return; }
          }
          if (retryUntil > Date.now()) {
            setStageStatus(key, { running: false, phase: 'backoff', message: `等待重试：${Math.ceil((retryUntil - Date.now()) / 1000)} 秒` });
            await sleep(Math.min(10000, retryUntil - Date.now()));
            continue;
          }
          if (running >= slots) { await sleep(2000); continue; }
          let items = [];
          try { items = await pending(cfg); } catch { items = []; }
          if (!items.length) {
            if (running === 0) setStageStatus(key, { running: false, phase: 'idle', message: '无待处理任务' });
            // real pause: never spin hot even when idle
            await sleep(Math.max(3000, idleMs));
            continue;
          }

          const batch = items.slice(0, slots - running);
          running += batch.length;
          setStageStatus(key, {
            running: true, phase: 'working',
            message: batch.length > 1 ? `同时处理 ${batch.length} 个` : String(batch[0] || ''),
          });
          // fire-and-forget so several docs advance at once
          for (const item of batch) {
            handle(cfg, item, (detail) => {
              stage(key, name)(detail);
              setStageStatus(key, { running: true, phase: 'working', message: detail || String(item) });
            })
              .catch(async (e) => {
                // 失败要分类处理，否则会对同一个 ASIN 每秒打一次接口并刷满日志。
                // 关键：不能靠错误文本猜「是不是登录失效」——「会话已失效」这种话
                // 也会出现在采集失败里，误判会导致弹窗→已登录→再失败的死循环。
                const msg = String(e.message || e);

                // 风控/验证码属于硬暂停：绝不自动重试、绝不弹出登录窗口绕过。
                // 用户需人工在卖家精灵窗口完成验证，再显式点页面「恢复请求」。
                if (e.rateLimited || e.needsVerification || /频控|过于频繁|请验证|captcha|robot check/i.test(msg)) {
                  retryUntil = Date.now() + 30 * 60 * 1000;
                  log(`${name} 接口暂停：${msg.slice(0, 100)}`);
                  setStageStatus(key, { running: false, phase: 'blocked', message: `${name} 接口已暂停：请完成人工处理（如配置 AK / 人工验证）后，用该阶段的「停止→恢复」按钮重试`, lastError: msg });
                  onProgress({ phase: 'error', message: `${name} 已暂停请求：${msg.slice(0, 100)}` });
                  return;
                }

                // 用登录接口自己的判定确认登录态，文本只用来识别「可能需要登录」
                const mayNeedLogin = /登录|会话|sellersprite|Cookie/i.test(msg);
                let loggedIn = null;
                if (mayNeedLogin) {
                  try {
                    const st = await checkSellerspriteLogin();
                    loggedIn = Boolean(st?.logged_in);
                  } catch { loggedIn = null; }
                }

                if (mayNeedLogin && loggedIn === false) {
                  // 确认是登录问题才弹窗；登录后立即重试
                  let recovered = false;
                  if (!loginPrompted) {
                    loginPrompted = true;
                    log('卖家精灵登录态确实失效，正在弹出登录窗口…');
                    setStageStatus(key, {
                      running: false, phase: 'blocked',
                      message: '等待你在弹出的窗口里登录卖家精灵…', lastError: msg,
                    });
                    try {
                      await openSellerspriteLogin();
                      const s = await waitForSellerspriteLogin({
                        timeoutMs: 10 * 60 * 1000,
                        onTick: (left) => setStageStatus(key, {
                          running: false, phase: 'blocked',
                          message: `请在卖家精灵窗口登录（还剩 ${Math.floor(left / 60)} 分钟）`,
                        }),
                      });
                      recovered = Boolean(s?.logged_in);
                      log(recovered ? '卖家精灵登录成功，Cookie 已同步' : '等待登录超时');
                    } catch (err) {
                      log('弹出登录窗口失败：' + String(err.message || err).slice(0, 80));
                    } finally {
                      loginPrompted = false;
                    }
                  }
                  lastFailure = msg;
                  if (recovered) {
                    retryUntil = Date.now() + 5000;
                    setStageStatus(key, { running: false, phase: 'idle', message: '卖家精灵已登录，继续处理' });
                  } else {
                    retryUntil = Date.now() + 10 * 60 * 1000;
                    setStageStatus(key, { running: false, phase: 'blocked', message: '卖家精灵登录态仍失效，10 分钟后重试', lastError: msg });
                  }
                } else if (/fetch failed|ECONNREFUSED|socket hang up|CDP socket closed|Cannot connect/i.test(msg)) {
                  retryUntil = Date.now() + 60 * 1000;
                  noteFailure(e);
                } else {
                  // 单个商品的其它失败也要退避，避免坏数据造成热循环
                  retryUntil = Date.now() + 30 * 1000;
                  if (lastFailure !== msg) {
                    onProgress({ phase: 'error', message: `${name} 失败：${msg}` });
                    setStageStatus(key, { running: false, phase: 'error', lastError: msg });
                    lastFailure = msg;
                  }
                }
              })
              .finally(() => {
                running--;
                if (running === 0) setStageStatus(key, { running: false, phase: 'idle', message: '空闲' });
              });
          }
          await sleep(1000);
        }
      } finally {
        looping = false;
        setStageStatus(key, { running: false, phase: 'idle' });
      }
    };
    const t = setInterval(pump, 10000); // safety re-arm if pump exits early
    timers.push(t);
    // 记录阶段 key，恢复时由外部重新调用 pump。
    workerRestarters.set(key, () => { if (!stopped) pump(); });
    pump();
  };

  // ---- downstream workers: each drains its own backlog ----
  // They ALWAYS run, regardless of mode or window: as soon as any backlog
  // appears (from manual collection, a plugin run, anything), they process it.
  // Guarded so repeated arm() calls never spawn duplicate workers.
  let downstreamStarted = false;
  const startDownstream = () => {
    if (downstreamStarted) return;
    downstreamStarted = true;
    makeWorker({
      key: 'convert', name: '插件转化', slots: 1, idleMs: 20000,
      pending: async (c) => {
        if (isBusy('convert')) return [];
        const docs = (await pendingConvert(c)).map((d) => d.name);
        return docs.length ? [docs] : [];
      },
      handle: async (c, batch, say) => {
        say(`转化 ${batch.length} 个文档`);
        const r = await convertDocs(c, batch, { onProgress: (p) => say(p.message || p.doc || '') });
        say(`转化完成，${r.merged?.posts ?? 0} 条`);
      },
    });

    // Analysis workers rotate across the configured models so two documents
    // never queue behind the same upstream model. `analyzeTurn` hands out the
    // next model in round-robin order.
    let analyzeTurn = 0;
    makeWorker({
      key: 'analyze', name: 'AI 需求分析', slots: 2, idleMs: 15000,
      pending: async (c) => (isBusy('analyze') ? [] : (await pendingAnalyze(c)).map((d) => d.name)),
      handle: async (c, name, say) => {
        const base = await loadAiConfig(c);
        if (!base.baseUrl || !base.model) return;
        // weighted: primary handles most documents, secondary fills in
        const model = pickModelForTurn(base, analyzeTurn);
        analyzeTurn++;
        const ai = withModel(base, model);
        const multi = analysisModels(base).length > 1;
        say(`${name}${multi ? ` · ${model}` : ''}`);
        await analyzeDocs(c, ai, [name], {
          onProgress: (p) => say(`${name}${multi ? ` · ${model}` : ''} · ${p.batchIndex ? `分批 ${p.batchIndex}/${p.batchTotal}` : ''}`),
        });
      },
    });

    // Product guess rotates across the configured models with the same
    // weighted schedule as the analyze worker (primary × weight, secondary × 1).
    let productTurn = 0;
    makeWorker({
      key: 'product', name: 'AI 推测商品', slots: 2, idleMs: 20000,
      pending: async (c) => {
        if (isBusy('product')) return [];
        const ai = await loadAiConfig(c);
        if (!ai.baseUrl || !ai.model) return [];
        return (await pendingProduct(c)).map((r) => r.name);
      },
      handle: async (c, name, say) => {
        const base = await loadAiConfig(c);
        if (!base.baseUrl || !base.model) return;
        const model = pickModelForTurn(base, productTurn);
        productTurn++;
        const ai = withModel(base, model);
        const multi = analysisModels(base).length > 1;
        say(`${name}${multi ? ` · ${model}` : ''}`);
        await guessProductsForDocs(c, ai, [name], { onProgress: (p) => say(`${p.doc || ''}${multi && p.doc ? ` · ${model}` : ''}`) });
        // new product docs change the global tally — refresh it automatically
        try {
          say('更新全局榜单');
          const docs = [];
          for (const d of await listProductDocs(c)) {
            const file = findReport(c, d.name, 'product-guess');
            if (!file) continue;
            const parsed = parseProductDoc(await fsp.readFile(file, 'utf8'));
            docs.push({
              name: d.name,
              needs: parsed.map((b) => ({
                need: b.summary,
                products: [{ title: b.products, keyword: (b.keywords || []).join(' / '), price: '' }],
              })),
            });
          }
          await generateGlobalRanking(c, ai, docs);
        } catch (e) {
          log('全局榜单更新失败：' + (e.message || e));
        }
      },
    });

    makeWorker({
      key: 'amazon', name: '亚马逊选品', slots: 1, idleMs: 30000,
      pending: async (c) => {
        if (isBusy('amazon')) return [];
        return pendingAmazon(c);
      },
      handle: async (c, name, say) => {
        const ai = await loadAiConfig(c);

        // an existing .amazon.json means only 分区分析 is missing (back-fill)
        let result;
        if (/\.amazon\.json$/i.test(name)) {
          say(`${name} · 补分区分析`);
          result = await loadAmazonResult(c, name);
        } else {
          say(name);
          const r = await pickFromProductDoc(c, ai, chat, name, {
            onProgress: (p) => say(p.message || ''),
            // 用户停了 amazon 阶段：正在跑的这批不再发新的搜索请求
            shouldStop: () => !isStageOn('amazon'),
          });
          say(`完成：${r.result.matchedNeeds}/${r.result.totalNeeds} 条命中`);
          result = r.result;
        }

        // 分区分析（有创新商品 / 普通商品 / 创意需求）跟着选品一起跑完，
        // 否则页面上要手工点「开始分析分区」，流水线就不算全自动了。
        if ((result.needs || []).length) {
          const jsonName = /\.amazon\.json$/i.test(name) ? name : name.replace(/\.amazon\.md$/i, '.amazon.json');
          result.regions = null;
          let last = 0;
          await analyzeRegions(ai, analysisModels(ai), result, {
            onProgress: (p) => {
              if (p.current != null && p.current !== last) { last = p.current; say(`分区分析 ${p.current}/${p.total}`); }
            },
          });
          const file = findReport(c, jsonName, 'amazon-products');
          if (file) {
            // 市场验证 worker 可能同时改了这份文件：重新读盘，只合并分区结果，
            // 免得把已经写进去的 marketZone 覆盖掉
            try {
              const disk = JSON.parse(await fsp.readFile(file, 'utf8'));
              for (const n of disk.needs || []) {
                const src = (result.needs || []).find((x) => x.needId === n.needId);
                if (!src) continue;
                for (const p of n.products || []) {
                  const sp = (src.products || []).find((q) => q.asin === p.asin);
                  if (sp?.novelty) p.novelty = sp.novelty;
                }
                if (src?.creative) n.creative = src.creative;
              }
              disk.regions = result.regions;
              disk.analyzedAt = result.analyzedAt;
              await fsp.writeFile(file, JSON.stringify(disk, null, 2), 'utf8');
            } catch {
              await fsp.writeFile(file, JSON.stringify(result, null, 2), 'utf8').catch(() => {});
            }
          }
          say(`分区完成：创新 ${result.regions.matched.innovative} / 普通 ${result.regions.matched.ordinary} / 创意 ${result.regions.unmatched.withCreative}`);
        }
      },
    });

    // 需求验证：把排行榜/创新需求交给 Reddit 调研智能体，一次跑一条完整的
    // 七步调研（约 10-25 分钟）。连续失败 3 次的需求落失败标记并跳过，
    // 避免一个坏需求反复堵在队头。
    const demandFailures = new Map();
    let demandTurn = 0;
    makeWorker({
      key: 'demand', name: '需求验证', slots: 5, idleMs: 60000,
      pending: async (c) => {
        const queue = await listDemandValidationQueue(c);
        return queue.filter((x) => !x.done).map((x) => x.file);
      },
      handle: async (c, file, say) => {
        const queue = await listDemandValidationQueue(c);
        const item = queue.find((x) => x.file === file);
        if (!item) return;
        const ai = await loadAiConfig(c);
        const model = pickModelForTurn(ai, demandTurn++);
        const runAi = withModel(ai, model);
        say(`${item.need} · Reddit 深度调研 · ${model}`);
        try {
          const result = await runDemandValidation(c, runAi, chat, item, {
            onProgress: (p) => say(`${item.need} · ${p.message || ''}`),
            shouldStop: () => !isStageOn('demand'),
          });
          demandFailures.delete(file);
          say(`${item.need} 完成 · ${result.stats ? `${result.stats.relevant} 帖/${result.stats.authors} 人 · ` : ''}${result.report}`);
        } catch (e) {
          const n = (demandFailures.get(file) || 0) + 1;
          demandFailures.set(file, n);
          if (n >= 3) {
            demandFailures.delete(file);
            await saveFailedDemand(c, item, String(e.message || e));
            say(`${item.need} 连续失败 ${n} 次，已标记失败跳过：${String(e.message || e).slice(0, 100)}`);
            return;
          }
          throw e;
        }
      },
    });

    makeWorker({
      key: 'market', name: '市场验证', slots: 1, idleMs: 30000,
      pending: async (c) => {
        if (isBusy('market')) return [];
        if (!marketDbHealthy(c)) return [];
        return (await pendingMarketVerify(c)).map((x) => x.name);
      },
      handle: async (c, name, say) => {
        const ai = await loadAiConfig(c);
        const result = await loadAmazonResult(c, name);
        say(name);
        await verifyMarkets(c, ai, chat, result, {
          onProgress: (p) => say(p.product ? `${p.current}/${p.total} ${p.product}` : ''),
        });
        const file = findReport(c, name, 'amazon-products');
        if (file) await fsp.writeFile(file, JSON.stringify(result, null, 2), 'utf8');
        const hit = (result.needs || []).reduce(
          (n, x) => n + (x.products || []).filter((p) => p.marketZone?.items?.length).length, 0);
        say(`完成：${hit} 个商品在市场库中命中`);
      },
    });

    // 供应商：市场验证通过的商品用 1688 技能找 3 家供应商。
    // AK 未配置/签名无效 → needsVerification 走 30 分钟硬暂停（阶段按钮可恢复）。
    makeWorker({
      key: 'sourcing', name: '供应商', slots: 1, idleMs: 60000,
      pending: async (c) => {
        if (isBusy('sourcing')) return [];
        return (await listSourcingPending(c)).map((x) => x.asin);
      },
      handle: async (c, asin, say) => {
        const items = await listSourcingPending(c);
        const item = items.find((x) => x.asin === asin);
        if (!item) return;
        say(`${asin} · 1688 找同款货源：${item.keyword || item.title}`);
        const result = await runSourcing(c, item, {
          onProgress: (p) => say(`${asin} · ${p.message || ''}`),
        });
        say(`${asin} 完成 · ${result.count} 款货源`);
      },
    });

    // 搜索趋势：市场验证完成后，给符合条件（蓝海 / 利基 / 红海带高毛利·新品友好·流量分散）
    // 的商品反查关键词并抓搜索趋势。卖家精灵没连上时静默跳过，和 market 一样不堆错误。
    makeWorker({
      key: 'trend', name: '搜索趋势', slots: 1, idleMs: 60000,
      pending: async (c) => {
        if (isBusy('trend')) return [];
        return pendingTrend(c);
      },
      handle: async (c, name, say) => {
        const result = await loadAmazonResult(c, name);
        say(name);
        const report = await buildSearchTrend(result, name, {
          maxProducts: 12,
          maxKeywordsPerProduct: 6,
          shouldStop: () => !isStageOn('trend'),
          onProgress: (p) => say(p.keyword ? `${p.product} · ${p.keyword}` : (p.product || '')),
        });
        await saveTrendReport(c, name, report, outPath);
        const s = report.summary || {};
        say(`完成：${s.productCount} 个商品 · ${s.keywordCount} 个关键词 · 季节品 ${s.groups?.seasonal?.count || 0} / 非季节品 ${s.groups?.non_seasonal?.count || 0}`);
      },
    });

    // 产品运营计划：给搜索趋势里的非季节性商品拉运营计划，再让模型结合
    // 创新点/原评论/评论归因总结可改良处。接口没连上时静默跳过。
    makeWorker({
      key: 'plan', name: '产品运营计划', slots: 1, idleMs: 60000,
      pending: async (c) => (await pendingPlan(c)).map((x) => x.asin),
      handle: async (c, asin, say) => {
        const candidates = await listPlanCandidates(c);
        const ctx = candidates.find((x) => x.asin === asin) ||
          { asin, title: '', quotes: [], novelty: null, need: '' };
        say(`${asin} · 拉取运营计划`);
        const ai = await loadAiConfig(c);
        const raw = await fetchPlan(c, ai, chat, asin, {
          collect: true,
          onProgress: (p) => { if (p.message) say(`${asin} · ${p.message}`); },
          shouldStop: () => !isStageOn('plan'),
        });
        say(`${asin} · 分析可创新处`);

        let improvement = null;
        try {
          if (ai.baseUrl && ai.model) {
            improvement = await analyzeImprovement(ai, chat, {
              product: { ...ctx, ...raw.product, novelty: ctx.novelty },
              need: ctx.need,
              quotes: ctx.quotes,
              plan: raw,
            });
          }
        } catch (e) {
          log(`改良分析失败（${asin}）：${String(e.message || e).slice(0, 100)}`);
        }

        await savePlan(c, outPath, asin, {
          asin,
          generatedAt: new Date().toLocaleString('zh-CN', { hour12: false }),
          context: ctx,
          plan: raw,
          improvement,
          improvementError: improvement ? null : '改良分析未完成',
        });
        say(`${asin} 完成${improvement ? `：${(improvement.gaps || []).length} 条改良方向` : ''}`);
      },
    });
  };

  const arm = () => {
    for (const t of timers) clearInterval(t);
    timers.length = 0;
    stopped = false;

    // The auto-COLLECTOR only runs in date mode within its window.
    const autoCollect = cfg.pipeline?.mode === 'date' && cfg.pipeline?.enabled;
    if (autoCollect) {
      log(`自动采集已启用（并发模式）：${cfg.pipeline.dateStart || '不限'} ~ ${cfg.pipeline.dateEnd || '不限'}，每天 ${cfg.pipeline.start}-${cfg.pipeline.end}`);
      collectWorker();
      const ct = setInterval(() => { if (windowOpen() && !collectLooping) collectWorker(); }, 30000);
      timers.push(ct);
    } else {
      log('采集为手动模式；下游四个阶段会在出现积压时自动消化');
      onProgress({ phase: 'idle-reset' }); // clear any stale "running" badge
    }

    // Downstream workers ALWAYS run: as soon as any backlog appears (from
    // manual collection, a plugin run, anything), they process it.
    // 被用户手动停止的阶段保持停止（stageEnabled 已从磁盘恢复），
    // workerRestarters 里沉睡的 pump 不会重新取任务。
    startDownstream();
    for (const re of workerRestarters.values()) { try { re(); } catch {} }
  };

  arm();
  return {
    arm,
    // 单个阶段启停。返回当前所有阶段的状态，方便前端即时刷新。
    setStageEnabled(key, enabled) {
      if (!STAGE_KEYS.includes(key)) return null;
      if (!enabled) {
        stageEnabled.set(key, false);
        log(`已手动停止阶段：${key}`);
        sendStageControl(key, false);
      } else {
        stageEnabled.set(key, true);
        log(`已恢复阶段：${key}`);
        sendStageControl(key, true);
        // 采集阶段由定时器重新拉起；下游阶段直接重启 pump
        if (key === 'collect') { if (windowOpen()) collectWorker(); }
        else { try { workerRestarters.get(key)?.(); } catch {} }
      }
      saveStageEnabled();
      return this.stageStates();
    },
    stageStates() {
      const out = {};
      for (const key of STAGE_KEYS) out[key] = stageEnabled.get(key) !== false;
      return out;
    },
    stop() {
      stopped = true;
      for (const t of timers) clearInterval(t);
      timers.length = 0;
      sellerSpriteResetters.clear();
    },
  };
}
