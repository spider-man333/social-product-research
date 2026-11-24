import http from 'node:http';
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { collect, loadState } from './collector.mjs';
import { ensureBrowser, isDebugPortUp, checkLogin } from './browser.mjs';
import { log, saveModes } from './config.mjs';
import { listUrlDocs, convertDocs } from './plugin.mjs';
import {
  loadAiConfig, saveAiConfig, publicAiConfig, testAi,
  analyzeDocs, listAnalysisReports, listAnalysisPool, deleteAnalysisReport, aiStatusTemplate,
  guessProductsForDocs, listProductDocs, deleteProductDoc, productStatusTemplate, chat,
  loadProductRanking,
  generateGlobalRanking, loadGlobalRanking, analysisModels, pickModelForTurn, withModel,
} from './ai.mjs';
import {
  pickFromProductDoc, listAmazonDocs, loadAmazonResult, deleteAmazonDoc, listProductDocsReady,
  parseProductDoc, listAmazonPending,
} from './amazon-pick.mjs';
import {
  marketDbHealthy, marketDbStatus, verifyMarkets, queryZone, homeDbPath,
} from './market-verify.mjs';
import { buildPlanBundle, saveSkuInput, getSkuInput, getKeywordCached, fetchKeywordData, getSsReviews, reviewPeers } from './plan-data.mjs';
import { collectDeepdive } from './deepdive.mjs';
import { fetchAmazonListing } from './amazon.mjs';
import { reverseKeywordAnalyze } from './keyword-reverse.mjs';
import { buildFactCard, analyzeScenario, writeListing, saveCachedScenario, saveCachedListing } from './scenario-ai.mjs';
import { ssPost, ssGet, keywordVolume, sellerspriteThrottleStatus, clearSellerspriteThrottle } from './sellersprite.mjs';
import { analyzeRegions } from './amazon-analyze.mjs';
import {
  buildSearchTrend, saveTrendReport, loadTrendReport, pickTrackableProducts, keywordApiHealthy,
  TREND_SOURCE_BASE,
} from './search-trend.mjs';
import {
  listPlanCandidates, fetchPlan, analyzeImprovement, savePlan, loadPlan, generateListingAi, listSavedPlanRecords,
  planApiHealthy, planSourceInfo,
  openSellerspriteLogin, checkSellerspriteLogin,
} from './product-plan.mjs';
import {
  STAGES, pipelineStatusTemplate, inPipelineWindow, runCollectOnly, loadPipelineLog, resetSellerspriteBackoff,
} from './pipeline.mjs';
import { findReport, listRootFiles, outPath } from './paths.mjs';
import { listDemandValidationQueue, listDemandValidationReports, readDemandValidationReport, runDemandValidation, dedupeDemandQueueWithAi, loadDemandAiGroups } from './demand-validation.mjs';
import { listSourcingPending, listSourcingRecords, readSourcingReport, sourcingInfo } from './sourcing.mjs';

const PUBLIC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'public');

// 流水线实例由 index.mjs 创建，注册到这里供 /api/pipeline/stage 控制单阶段启停。
let pipeControl = null;
export function registerPipelineControl(p) { pipeControl = p; }

export const status = {
  running: false,
  phase: 'idle',
  message: '空闲',
  lastRun: null,
  lastError: null,
  startedAt: null,
  index: 0,
  total: 0,
  docIndex: null,
  docCount: 0,
  nextRunAt: null,
};

export const convertStatus = {
  running: false,
  phase: 'idle',
  message: '空闲',
  docIndex: 0,
  docTotal: 0,
  current: 0,
  total: 0,
  lastResult: null,
  lastError: null,
};

export const aiStatus = aiStatusTemplate();
export const productStatus = productStatusTemplate();
export const amazonStatus = {
  running: false,
  phase: 'idle',
  message: '空闲',
  docIndex: 0,
  docTotal: 0,
  index: 0,
  total: 0,
  lastError: null,
  lastResults: null,
};

export const pipelineStatus = pipelineStatusTemplate();

// Shared progress sink: both the manual run and the background scheduler write
// here, so the panel sees progress either way.
// In concurrent mode several stages can be active at once, so we track a map
// of stage -> detail rather than a single "current stage".
function applyPipelineProgress(p) {
  if (p.phase === 'stage') {
    const key = p.stageKey;
    if (!key) return;
    pipelineStatus.stagesActive = pipelineStatus.stagesActive || {};
    pipelineStatus.stagesActive[key] = {
      name: p.stageName || key,
      detail: p.detail || '',
      at: Date.now(),
    };
    const idx = STAGES.findIndex((s) => s.key === key);
    if (idx >= 0) pipelineStatus.stageIndex = idx;
    pipelineStatus.stageKey = key;
    pipelineStatus.stageName = p.stageName || pipelineStatus.stageName;
    pipelineStatus.stageDetail = p.detail || '';
    pipelineStatus.running = true;
    pipelineStatus.phase = 'running';
  } else if (p.phase === 'round-start') {
    pipelineStatus.round = (pipelineStatus.round || 0) + 1;
  } else if (p.phase === 'round-done') {
    pipelineStatus.lastRound = p.round;
  } else if (p.phase === 'error') {
    pipelineStatus.lastError = p.message || '';
    pipelineStatus.phase = 'error';
  } else if (p.phase === 'idle-reset') {
    // pipeline was turned off / re-armed: drop any stale "stage active" marks
    pipelineStatus.stagesActive = {};
    pipelineStatus.running = false;
    pipelineStatus.stageName = '';
    pipelineStatus.stageDetail = '';
    pipelineStatus.phase = 'idle';
    pipelineStatus.message = '空闲';
  } else if (p.phase === 'cooldown') {
    pipelineStatus.message = p.idle ? '全部阶段无新任务，等待下一轮' : '本轮完成，稍后继续';
  }
}
export { applyPipelineProgress };

function json(res, code, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(code, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
  res.end(body);
}

function contentTypes(file) {
  const ext = path.extname(file).toLowerCase();
  return {
    '.html': 'text/html; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.js': 'application/javascript; charset=utf-8',
    '.md': 'text/markdown; charset=utf-8',
    '.csv': 'text/csv; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.txt': 'text/plain; charset=utf-8',
  }[ext] || 'application/octet-stream';
}

async function readBody(req) {
  const chunks = [];
  for await (const c of req) chunks.push(c);
  const raw = Buffer.concat(chunks).toString('utf8');
  if (!raw) return {};
  try { return JSON.parse(raw); } catch { return {}; }
}

// ---- date helpers ---------------------------------------------------------
function parseHM(s) {
  const m = /^(\d{1,2}):(\d{2})$/.exec(String(s || '').trim());
  if (!m) return null;
  const h = Number(m[1]), mi = Number(m[2]);
  if (h < 0 || h > 23 || mi < 0 || mi > 59) return null;
  return h * 60 + mi;
}

function parseDate(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(s || '').trim());
  if (!m) return null;
  return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
}

// Date mode is "active" only when mode=date, a date range is set, and now is
// inside both the date range and the daily time window.
export function dateModeActive(cfg, now = new Date()) {
  if (cfg.mode !== 'date') return false;
  const d = cfg.dateMode || {};
  const dStart = parseDate(d.dateStart);
  const dEnd = parseDate(d.dateEnd);
  if (!dStart || !dEnd) return false;

  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  if (today < dStart || today > dEnd) return false;

  const start = parseHM(d.start), end = parseHM(d.end);
  if (start == null || end == null) return false;
  const cur = now.getHours() * 60 + now.getMinutes();
  if (start <= end) return cur >= start && cur < end;
  return cur >= start || cur < end;
}

export function createServer(cfg, { onModeChange, onPipelineChange } = {}) {
  let currentRun = null;
  let globalRankingRunning = false;
  let marketVerifyRunning = false;
  const marketVerifyStatus = { running: false, current: 0, total: 0, message: '' };
  let regionAnalyzeRunning = false;
  const regionAnalyzeStatus = { running: false, current: 0, total: 0, message: '' };
  let trendRunning = false;
  const trendStatus = { running: false, current: 0, total: 0, message: '', doc: '' };
  let planRunning = false;
  const planStatus = { running: false, current: 0, total: 0, message: '', asin: '' };
  const demandStatus = { running: false, need: '', message: '', lastError: '', lastResult: null };
  const demandDedupStatus = { running: false, message: '', lastError: '', lastResult: null };

  const runOnce = async (trigger = 'manual') => {
    if (status.running) return { ok: false, error: '已有任务在运行' };
    status.running = true;
    status.phase = 'starting';
    status.message = '准备浏览器...';
    status.lastError = null;
    status.startedAt = new Date().toLocaleString('zh-CN', { hour12: false });
    status.index = 0; status.total = 0; status.docIndex = null; status.docCount = 0;
    try {
      await ensureBrowser(cfg);
      const login = await checkLogin(cfg);
      if (!login.loggedIn) throw new Error('Reddit 未登录：请在调试 Chrome 中登录后重试');

      const runCfg = { ...cfg };
      if (trigger === 'scheduled') {
        runCfg.maxPosts = Number(cfg.dateMode?.countPerRun) || cfg.maxPosts;
      } else {
        runCfg.maxPosts = Number(cfg.countMode?.count) || cfg.maxPosts;
      }

      status.phase = 'running';
      currentRun = await collect(runCfg, {
        onProgress: (p) => {
          status.phase = p.phase;
          status.message = p.message;
          if (p.index != null) status.index = p.index;
          if (p.total != null) status.total = p.total;
          if (p.docIndex != null) status.docIndex = p.docIndex;
          if (p.docCount != null) status.docCount = p.docCount;
          if (p.totalSeen != null) status.totalSeen = p.totalSeen;
        },
      });
      status.lastRun = currentRun.run;
      status.phase = 'idle';
      status.message = `完成（${trigger === 'scheduled' ? '定时' : '手动'}）：本次 ${currentRun.posts.length} 条`;
      return { ok: true, run: currentRun.run };
    } catch (e) {
      status.lastError = String(e.message || e);
      status.phase = 'error';
      status.message = '失败：' + status.lastError;
      log('任务失败：', status.lastError);
      return { ok: false, error: status.lastError };
    } finally {
      status.running = false;
      currentRun = null;
    }
  };

  const runConvert = async (docNames) => {
    if (convertStatus.running) return { ok: false, error: '已有转化任务在运行' };
    convertStatus.running = true;
    convertStatus.phase = 'starting';
    convertStatus.message = '准备插件...';
    convertStatus.lastError = null;
    convertStatus.docIndex = 0;
    convertStatus.docTotal = 0;
    convertStatus.current = 0;
    convertStatus.total = 0;
    convertStatus.docResults = [];
    try {
      await ensureBrowser(cfg);
      const { results, merged, skipped, convertedTotal } = await convertDocs(cfg, docNames, {
        onProgress: (p) => {
          convertStatus.phase = p.phase;
          convertStatus.message = p.message || p.doc || '';
          if (p.docIndex != null) convertStatus.docIndex = p.docIndex;
          if (p.docTotal != null) convertStatus.docTotal = p.docTotal;
          if (p.current != null) convertStatus.current = p.current;
          if (p.total != null) convertStatus.total = p.total;
          if (p.message) convertStatus.message = p.message;
          if (p.result) {
            convertStatus.docResults = [...(convertStatus.docResults || []), {
              file: p.result.file,
              ok: p.result.ok,
              captured: p.result.captured,
              combined: p.result.combined || null,
            }];
          }
        },
      });
      convertStatus.phase = 'idle';
      convertStatus.message = `完成：${merged.posts} 个帖子`;
      convertStatus.lastResult = { ...merged, results, skipped, convertedTotal };
      return { ok: true, merged, results };
    } catch (e) {
      convertStatus.lastError = String(e.message || e);
      convertStatus.phase = 'error';
      convertStatus.message = '失败：' + convertStatus.lastError;
      log('转化失败：', convertStatus.lastError);
      return { ok: false, error: convertStatus.lastError };
    } finally {
      convertStatus.running = false;
    }
  };

  const runAnalysis = async (docNames) => {
    if (aiStatus.running) return { ok: false, error: '已有分析任务在运行' };
    aiStatus.running = true; // claim before any await, or two requests both pass the check
    const ai = await loadAiConfig(cfg);
    if (!ai.baseUrl || !ai.model) {
      aiStatus.running = false;
      return { ok: false, error: '请先在「AI 分析」页配置模型地址和模型名称' };
    }

    Object.assign(aiStatus, aiStatusTemplate(), { running: true, phase: 'starting', message: '准备分析...' });
    try {
      const targets = docNames && docNames.length
        ? docNames
        : await listAnalysisPool(cfg).then((docs) => docs.map((d) => d.name));
      if (!targets.length) throw new Error('分析池里没有待分析的汇总文档');

      const results = await analyzeDocs(cfg, ai, targets, {
        onProgress: (p) => {
          aiStatus.phase = p.phase;
          if (p.docIndex != null) aiStatus.docIndex = p.docIndex;
          if (p.docTotal != null) aiStatus.docTotal = p.docTotal;
          if (p.batchIndex != null) aiStatus.batchIndex = p.batchIndex;
          if (p.batchTotal != null) aiStatus.batchTotal = p.batchTotal;
          aiStatus.message = p.doc
            ? `${p.doc} · ${p.phase === 'synthesis' ? '汇总中' : `分批 ${p.batchIndex}/${p.batchTotal}`}`
            : aiStatus.message;
        },
      });
      aiStatus.phase = 'idle';
      aiStatus.message = `完成：${results.filter((r) => r.ok).length}/${results.length} 个报告`;
      aiStatus.lastResults = results;
      const failed = results.filter((r) => !r.ok);
      if (failed.length === results.length) throw new Error(failed[0].error || '分析失败');
      return { ok: true, results };
    } catch (e) {
      aiStatus.lastError = String(e.message || e);
      aiStatus.phase = 'error';
      aiStatus.message = '失败：' + aiStatus.lastError;
      log('AI 分析失败：', aiStatus.lastError);
      return { ok: false, error: aiStatus.lastError };
    } finally {
      aiStatus.running = false;
    }
  };

  const runProductGuess = async (reportNames) => {
    if (productStatus.running) return { ok: false, error: '已有商品推测任务在运行' };
    productStatus.running = true; // claim before any await
    const ai = await loadAiConfig(cfg);
    if (!ai.baseUrl || !ai.model) {
      productStatus.running = false;
      return { ok: false, error: '请先在「AI 需求分析」页配置模型地址和模型名称' };
    }

    Object.assign(productStatus, productStatusTemplate(), { running: true, phase: 'starting', message: '准备...' });
    try {
      const targets = reportNames && reportNames.length
        ? reportNames
        : (await listAnalysisReports(cfg)).filter((r) => r.verdict === 'has').map((r) => r.name);
      if (!targets.length) throw new Error('没有可推测的分析报告（需先有「有需求」的报告）');

      // 与「AI 需求分析」相同的多模型轮换：主模型按权重占大头，副模型补位
      const models = analysisModels(ai);
      const multi = models.length > 1;
      const results = [];
      let turn = 0;
      for (let i = 0; i < targets.length; i++) {
        const target = targets[i];
        const model = multi ? pickModelForTurn(ai, turn++) : ai.model;
        const docAi = withModel(ai, model);
        productStatus.phase = 'document';
        productStatus.docIndex = i + 1;
        productStatus.docTotal = targets.length;
        productStatus.message = multi ? `${target} · ${model}` : target;
        const r = await guessProductsForDocs(cfg, docAi, [target], {
          onProgress: (p) => {
            productStatus.phase = p.phase;
            productStatus.docIndex = i + 1;
            productStatus.docTotal = targets.length;
            productStatus.message = p.doc ? `${p.doc}${multi ? ` · ${model}` : ''}` : productStatus.message;
          },
        });
        results.push(...r);
      }
      productStatus.phase = 'idle';
      productStatus.message = `完成：${results.filter((r) => r.ok).length}/${results.length} 份`;
      productStatus.lastResults = results;
      if (!results.some((r) => r.ok)) throw new Error(results[0]?.error || '推测失败');
      return { ok: true, results };
    } catch (e) {
      productStatus.lastError = String(e.message || e);
      productStatus.phase = 'error';
      productStatus.message = '失败：' + productStatus.lastError;
      log('商品推测失败：', productStatus.lastError);
      return { ok: false, error: productStatus.lastError };
    } finally {
      productStatus.running = false;
    }
  };

  // Reject cross-site writes. The panel is LAN-exposed with no auth, so a
  // foreign page must not be able to POST here (CSRF). Requests carrying a
  // foreign Origin, or a non-JSON content-type on a write, are refused.
  const isWrite = (method) => method !== 'GET' && method !== 'HEAD';
  const foreignOrigin = (req) => {
    const origin = req.headers.origin;
    if (!origin) return false; // same-origin form/fetch without Origin is fine
    try {
      const host = new URL(origin).host;
      return host !== req.headers.host;
    } catch {
      return true;
    }
  };
  const guardWrite = (req, res) => {
    if (!isWrite(req.method)) return false;
    if (foreignOrigin(req)) { json(res, 403, { error: 'cross-origin request rejected' }); return true; }
    const ct = String(req.headers['content-type'] || '');
    // require JSON: forces a preflight for cross-site callers, blocking simple-form CSRF
    if (!/^application\/json\b/i.test(ct)) {
      json(res, 415, { error: 'content-type must be application/json' });
      return true;
    }
    return false;
  };

  const runAmazon = async (docNames) => {
    if (amazonStatus.running) return { ok: false, error: '已有亚马逊选品任务在运行' };
    amazonStatus.running = true; // claim before any await
    const ai = await loadAiConfig(cfg);
    if (!ai.baseUrl || !ai.model) {
      amazonStatus.running = false;
      return { ok: false, error: '请先在「AI 需求分析」页配置模型地址和模型名称' };
    }
    Object.assign(amazonStatus, {
      running: true, phase: 'starting', message: '准备...',
      docIndex: 0, docTotal: 0, index: 0, total: 0, lastError: null,
    });
    try {
      const targets = docNames && docNames.length
        ? docNames.map(String)
        : (await listProductDocsReady(cfg)).map((d) => d.name);
      if (!targets.length) throw new Error('没有可用的商品文档（请先在「AI 推测商品」生成）');

      await ensureBrowser(cfg);
      const results = [];
      for (let i = 0; i < targets.length; i++) {
        amazonStatus.docIndex = i + 1;
        amazonStatus.docTotal = targets.length;
        try {
          const r = await pickFromProductDoc(cfg, ai, chat, targets[i], {
            onProgress: (p) => {
              amazonStatus.phase = p.phase;
              if (p.message) amazonStatus.message = p.message;
              if (p.index != null) amazonStatus.index = p.index;
              if (p.total != null) amazonStatus.total = p.total;
            },
          });
          results.push({ source: targets[i], name: r.name, matched: r.result.matchedNeeds, total: r.result.totalNeeds, blocked: r.blocked, ok: true });
        } catch (e) {
          results.push({ source: targets[i], ok: false, error: String(e.message || e) });
        }
      }
      amazonStatus.phase = 'idle';
      amazonStatus.message = `完成：${results.filter((r) => r.ok).length}/${results.length} 份`;
      amazonStatus.lastResults = results;
      if (!results.some((r) => r.ok)) throw new Error(results[0]?.error || '选品失败');
      return { ok: true, results };
    } catch (e) {
      amazonStatus.lastError = String(e.message || e);
      amazonStatus.phase = 'error';
      amazonStatus.message = '失败：' + amazonStatus.lastError;
      log('亚马逊选品失败：', amazonStatus.lastError);
      return { ok: false, error: amazonStatus.lastError };
    } finally {
      amazonStatus.running = false;
    }
  };

  const runPipelineOnce = async () => {
    if (pipelineStatus.running) return { ok: false, error: '流水线正在运行' };
    pipelineStatus.running = true;
    pipelineStatus.lastError = null;
    pipelineStatus.phase = 'running';
    pipelineStatus.message = '开始采集';
    try {
      // Manual run = one collection pass. The always-on workers pick up the
      // new backlog for convert/analyze/product/amazon/market by themselves.
      const say = (detail) => {
        pipelineStatus.stageName = '采集 URL';
        pipelineStatus.stageDetail = detail;
        pipelineStatus.message = `采集 URL · ${detail}`;
        applyPipelineProgress({ phase: 'stage', stageKey: 'collect', stageName: '采集 URL', detail });
      };
      const round = await runCollectOnly(cfg, {
        collectCount: cfg.pipeline?.mode === 'count'
          ? Number(cfg.pipeline?.count) || 20
          : Number(cfg.pipeline?.maxPostsPerRound) || 20,
        onProgress: (p) => say(p.detail || p.message || ''),
      });
      pipelineStatus.phase = 'idle';
      pipelineStatus.message = `采集完成 ${round.stages?.collect?.completed ?? 0} 条；下游任务由常驻 worker 继续处理`;
      pipelineStatus.lastRound = round;
      return { ok: true, round };
    } catch (e) {
      pipelineStatus.lastError = String(e.message || e);
      pipelineStatus.phase = 'error';
      pipelineStatus.message = '失败：' + pipelineStatus.lastError;
      return { ok: false, error: pipelineStatus.lastError };
    } finally {
      pipelineStatus.running = false;
    }
  };

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    const p = url.pathname;

    try {
      if (guardWrite(req, res)) return;

      if (p === '/' || p === '/index.html') {
        const html = await fsp.readFile(path.join(PUBLIC, 'index.html'), 'utf8');
        // never let the browser keep an old build: a stale cached page was
        // throwing "wrap is not defined" long after the bug was fixed
        res.writeHead(200, {
          'content-type': 'text/html; charset=utf-8',
          'cache-control': 'no-store, no-cache, must-revalidate',
          pragma: 'no-cache',
          expires: '0',
        });
        return res.end(html);
      }

      if (p === '/favicon.ico') {
        res.writeHead(204, { 'cache-control': 'max-age=86400' });
        return res.end();
      }

      if (p.startsWith('/public/')) {
        const file = path.join(PUBLIC, p.slice('/public/'.length));
        if (!file.startsWith(PUBLIC)) return json(res, 403, { error: 'forbidden' });
        const data = await fsp.readFile(file);
        res.writeHead(200, { 'content-type': contentTypes(file) });
        return res.end(data);
      }

      if (p === '/api/status') {
        const portUp = !!(await isDebugPortUp(cfg));
        return json(res, 200, {
          ...status,
          debugPortUp: portUp,
          mode: cfg.mode,
          countMode: cfg.countMode,
          dateMode: cfg.dateMode,
          dateModeActive: dateModeActive(cfg),
          now: new Date().toLocaleString('zh-CN', { hour12: false }),
        });
      }

      if (p === '/api/documents') {
        const state = loadState(cfg);
        const docs = (state.documents || [])
          .filter((d) => d.posts && d.posts.length)
          .map((d) => ({
            id: d.id,
            index: d.index,
            count: d.posts.length,
            sealed: !!d.sealed,
            createdAt: d.createdAt,
            sealedAt: d.sealedAt || null,
            file: `reddit-doc-${String(d.index).padStart(3, '0')}.md`,
          }))
          .sort((a, b) => b.index - a.index);
        return json(res, 200, { documents: docs, total: docs.reduce((n, d) => n + d.count, 0) });
      }

      if (p === '/api/runs') {
        const state = loadState(cfg);
        return json(res, 200, { runs: state.runs || [] });
      }

      if (p === '/api/doc') {
        const name = path.basename(url.searchParams.get('name') || '');
        if (!/^reddit-doc-\d{3}\.(md|csv|json)$/i.test(name) &&
            !/^reddit-threads-combined-[\w-]+\.md$/i.test(name) &&
            !/^(all-posts|combined-urls)\.(md|csv|json|txt)$/i.test(name)) {
          return json(res, 400, { error: 'bad name' });
        }
        const file = findReport(cfg, name);
        if (!file) return json(res, 404, { error: 'not found' });
        const text = await fsp.readFile(file, 'utf8');
        res.writeHead(200, { 'content-type': contentTypes(file) });
        return res.end(text);
      }

      // combined thread exports produced by the extension merge step
      if (p === '/api/combined') {
        const files = listRootFiles(cfg, (f) => /^reddit-threads-combined-.*\.md$/.test(f));
        const out = [];
        for (const abs of files) {
          const st = await fsp.stat(abs);
          out.push({ name: path.basename(abs), size: st.size, mtime: st.mtimeMs });
        }
        out.sort((a, b) => b.mtime - a.mtime);
        return json(res, 200, { files: out });
      }

      if (p === '/api/run' && req.method === 'POST') {
        const r = await runOnce('manual');
        return json(res, r.ok ? 200 : 500, { ok: r.ok, run: r.run, error: r.error });
      }

      if (p === '/api/check') {
        await ensureBrowser(cfg);
        const login = await checkLogin(cfg);
        return json(res, 200, login);
      }

      if (p === '/api/mode' && req.method === 'POST') {
        const body = await readBody(req);
        const mode = body.mode === 'date' ? 'date' : 'count';

        const countMode = {
          count: Math.max(1, Number(body.countMode?.count ?? cfg.countMode?.count ?? 40)),
        };
        const cur = cfg.dateMode || {};
        const dateMode = {
          dateStart: body.dateMode?.dateStart != null ? String(body.dateMode.dateStart) : cur.dateStart,
          dateEnd: body.dateMode?.dateEnd != null ? String(body.dateMode.dateEnd) : cur.dateEnd,
          start: body.dateMode?.start != null ? String(body.dateMode.start) : cur.start,
          end: body.dateMode?.end != null ? String(body.dateMode.end) : cur.end,
          countPerRun: Math.max(1, Number(body.dateMode?.countPerRun ?? cur.countPerRun ?? 40)),
        };
        if (parseHM(dateMode.start) == null || parseHM(dateMode.end) == null) {
          return json(res, 400, { error: '时间格式应为 HH:MM' });
        }
        if ((dateMode.dateStart && parseDate(dateMode.dateStart) == null) ||
            (dateMode.dateEnd && parseDate(dateMode.dateEnd) == null)) {
          return json(res, 400, { error: '日期格式应为 YYYY-MM-DD' });
        }
        if (dateMode.dateStart && dateMode.dateEnd && parseDate(dateMode.dateStart) > parseDate(dateMode.dateEnd)) {
          return json(res, 400, { error: '开始日期不能晚于结束日期' });
        }
        if (mode === 'date' && (!dateMode.dateStart || !dateMode.dateEnd)) {
          return json(res, 400, { error: '日期模式需要填写开始和结束日期' });
        }

        cfg.mode = mode;
        cfg.countMode = countMode;
        cfg.dateMode = dateMode;
        await saveModes(cfg);
        if (onModeChange) onModeChange();
        return json(res, 200, { ok: true, mode: cfg.mode, countMode: cfg.countMode, dateMode: cfg.dateMode });
      }

      // ---- plugin conversion ----
      if (p === '/api/convert/docs') {
        return json(res, 200, { docs: await listUrlDocs(cfg) });
      }

      if (p === '/api/convert/status') {
        return json(res, 200, { ...convertStatus });
      }

      if (p === '/api/convert' && req.method === 'POST') {
        const body = await readBody(req);
        const docs = Array.isArray(body.docs) ? body.docs.map(String) : [];
        // Start in the background; the client polls /api/convert/status.
        runConvert(docs);
        return json(res, 202, { ok: true, started: true });
      }

      // ---- AI analysis ----
      if (p === '/api/ai/config' && req.method === 'POST') {
        const body = await readBody(req);
        const ai = await saveAiConfig(cfg, body);
        return json(res, 200, { ok: true, config: publicAiConfig(ai) });
      }

      if (p === '/api/ai/config') {
        const ai = await loadAiConfig(cfg);
        return json(res, 200, { config: publicAiConfig(ai) });
      }

      if (p === '/api/ai/test' && req.method === 'POST') {
        try {
          const ai = await loadAiConfig(cfg);
          const r = await testAi(ai);
          // also verify the secondary model when enabled, so a bad name is
          // caught here rather than halfway through a long analysis run
          if (ai.model2Enabled && ai.model2) {
            const r2 = await testAi({ ...ai, model: ai.model2 });
            return json(res, 200, { ...r, model2: ai.model2, model2Ok: r2.ok, model2Reply: r2.reply });
          }
          return json(res, 200, r);
        } catch (e) {
          return json(res, 500, { ok: false, error: String(e.message || e) });
        }
      }

      if (p === '/api/ai/status') {
        return json(res, 200, { ...aiStatus });
      }

      if (p === '/api/ai/reports') {
        const reports = await listAnalysisReports(cfg);
        return json(res, 200, { reports });
      }

      // combined docs still waiting to be analyzed
      if (p === '/api/ai/pool') {
        return json(res, 200, { docs: await listAnalysisPool(cfg) });
      }

      // return a report to the pool (deletes the report so its doc is analyzable again)
      if (p === '/api/ai/rollback' && req.method === 'POST') {
        const body = await readBody(req);
        const name = String(body.name || '');
        try {
          await deleteAnalysisReport(cfg, name);
          return json(res, 200, { ok: true });
        } catch (e) {
          return json(res, 400, { ok: false, error: String(e.message || e) });
        }
      }

      if (p === '/api/ai/run' && req.method === 'POST') {
        const body = await readBody(req);
        const docs = Array.isArray(body.docs) ? body.docs.map(String) : [];
        runAnalysis(docs);
        return json(res, 202, { ok: true, started: true });
      }

      if (p === '/api/ai/report') {
        const name = path.basename(url.searchParams.get('name') || '');
        if (!/^reddit-threads-combined-[\w-]+\.analysis\.md$/i.test(name)) {
          return json(res, 400, { error: 'bad name' });
        }
        const file = findReport(cfg, name, 'ai-analysis');
        if (!file) return json(res, 404, { error: 'not found' });
        const text = await fsp.readFile(file, 'utf8');
        res.writeHead(200, { 'content-type': 'text/markdown; charset=utf-8', 'cache-control': 'no-store' });
        return res.end(text);
      }

      // ---- product guessing (AI) ----
      if (p === '/api/product/status') {
        return json(res, 200, { ...productStatus });
      }

      if (p === '/api/product/docs') {
        return json(res, 200, { docs: await listProductDocs(cfg) });
      }

      // reports still awaiting product guessing (有需求 + 还没生成商品文档)
      if (p === '/api/product/pending') {
        const reports = await listAnalysisReports(cfg);
        const have = new Set((await listProductDocs(cfg)).map((d) => d.source));
        const pending = reports
          .filter((r) => r.verdict === 'has' && !have.has(r.name))
          .map((r) => ({ name: r.name, dominant: r.dominant, verdict: r.verdict, mtime: r.mtime }));
        const done = reports
          .filter((r) => r.verdict === 'has' && have.has(r.name))
          .map((r) => ({ name: r.name, dominant: r.dominant }));
        return json(res, 200, { pending, done });
      }

      if (p === '/api/product/run' && req.method === 'POST') {
        const body = await readBody(req);
        const docs = Array.isArray(body.docs) ? body.docs.map(String) : [];
        runProductGuess(docs);
        return json(res, 202, { ok: true, started: true });
      }

      if (p === '/api/product/doc') {
        const name = path.basename(url.searchParams.get('name') || '');
        if (!/^reddit-threads-combined-[\w-]+\.products\.md$/i.test(name)) {
          return json(res, 400, { error: 'bad name' });
        }
        const file = findReport(cfg, name, 'product-guess');
        if (!file) return json(res, 404, { error: 'not found' });
        const text = await fsp.readFile(file, 'utf8');
        res.writeHead(200, { 'content-type': 'text/markdown; charset=utf-8', 'cache-control': 'no-store' });
        return res.end(text);
      }

      // global ranking across ALL product docs (not just one batch)
      if (p === '/api/product/global-ranking' && req.method === 'GET') {
        const saved = await loadGlobalRanking(cfg);
        return json(res, 200, saved || { ranking: [], summary: '还没有生成过全局榜单', generatedAt: null });
      }

      if (p === '/api/product/global-ranking' && req.method === 'POST') {
        if (globalRankingRunning) return json(res, 409, { error: '正在生成全局榜单' });
        globalRankingRunning = true;
        try {
          const ai = await loadAiConfig(cfg);
          if (!ai.baseUrl || !ai.model) return json(res, 400, { error: '未配置模型' });
          const docs = [];
          for (const d of await listProductDocs(cfg)) {
            const file = findReport(cfg, d.name, 'product-guess');
            if (!file) continue;
            const parsed = parseProductDoc(await fsp.readFile(file, 'utf8'));
            docs.push({
              name: d.name,
              needs: parsed.map((b) => ({
                need: b.summary,
                // parseProductDoc gives the product line + keywords for the block
                products: [{ title: b.products, keyword: (b.keywords || []).join(' / '), price: '' }],
              })),
            });
          }
          const out = await generateGlobalRanking(cfg, ai, docs);
          return json(res, 200, out);
        } catch (e) {
          return json(res, 500, { error: String(e.message || e) });
        } finally {
          globalRankingRunning = false;
        }
      }

      if (p === '/api/product/ranking') {
        const name = path.basename(url.searchParams.get('name') || '');
        if (!/\.products\.md$/i.test(name)) return json(res, 400, { error: 'bad name' });
        try {
          return json(res, 200, { ranking: await loadProductRanking(cfg, name) });
        } catch {
          return json(res, 404, { error: 'not found' });
        }
      }

      if (p === '/api/product/rollback' && req.method === 'POST') {
        const body = await readBody(req);
        try {
          await deleteProductDoc(cfg, String(body.name || ''));
          return json(res, 200, { ok: true });
        } catch (e) {
          return json(res, 400, { ok: false, error: String(e.message || e) });
        }
      }

      // ---- Amazon picking ----
      if (p === '/api/amazon/status') {
        return json(res, 200, { ...amazonStatus });
      }

      if (p === '/api/amazon/products') {
        return json(res, 200, await listAmazonPending(cfg));
      }

      if (p === '/api/amazon/docs') {
        return json(res, 200, { docs: await listAmazonDocs(cfg) });
      }

      if (p === '/api/amazon/result') {
        const name = path.basename(url.searchParams.get('name') || '');
        if (!/^reddit-threads-combined-[\w-]+\.amazon\.json$/i.test(name)) {
          return json(res, 400, { error: 'bad name' });
        }
        try {
          return json(res, 200, await loadAmazonResult(cfg, name));
        } catch {
          return json(res, 404, { error: 'not found' });
        }
      }

      if (p === '/api/amazon/run' && req.method === 'POST') {
        const body = await readBody(req);
        const docs = Array.isArray(body.docs) ? body.docs.map(String) : [];
        runAmazon(docs);
        return json(res, 202, { ok: true, started: true });
      }

      if (p === '/api/amazon/delete' && req.method === 'POST') {
        const body = await readBody(req);
        try {
          await deleteAmazonDoc(cfg, String(body.name || ''));
          return json(res, 200, { ok: true });
        } catch (e) {
          return json(res, 400, { ok: false, error: String(e.message || e) });
        }
      }

      // ---- Reddit 需求验证 ----
      if (p === '/api/demand/queue') {
        const queue = await listDemandValidationQueue(cfg);
        const page = Math.max(1, Number(url.searchParams.get('page')) || 1);
        const pageSize = Math.min(100, Math.max(10, Number(url.searchParams.get('pageSize')) || 100));
        return json(res, 200, { queue: queue.slice((page - 1) * pageSize, page * pageSize), total: queue.length, page, pageSize, reports: await listDemandValidationReports(cfg), status: demandStatus, aiDedup: await loadDemandAiGroups(cfg), aiDedupStatus: demandDedupStatus, config: { days: Math.max(7, Math.min(365, Number(cfg.demand?.days) || 90)) } });
      }

      if (p === '/api/demand/config' && req.method === 'POST') {
        const body = await readBody(req);
        const days = Math.max(7, Math.min(365, Number(body.days) || 90));
        cfg.demand = { days };
        try { await saveModes(cfg); } catch (e) { log('保存 config.json 失败：', String(e.message || e)); }
        return json(res, 200, { ok: true, config: { days } });
      }

      if (p === '/api/demand/dedupe' && req.method === 'POST') {
        if (demandDedupStatus.running) return json(res, 409, { error: 'AI 去重任务正在运行' });
        demandDedupStatus.running = true;
        demandDedupStatus.message = '准备 AI 语义去重';
        demandDedupStatus.lastError = '';
        void (async () => {
          try {
            const ai = await loadAiConfig(cfg);
            const result = await dedupeDemandQueueWithAi(cfg, ai, chat, { onProgress: (p) => { demandDedupStatus.message = p.message || ''; } });
            demandDedupStatus.lastResult = result;
            demandDedupStatus.message = `完成：合并 ${result.mergedCount} 条重复需求`;
          } catch (e) {
            demandDedupStatus.lastError = String(e.message || e);
            demandDedupStatus.message = 'AI 去重失败';
          } finally { demandDedupStatus.running = false; }
        })();
        return json(res, 202, { ok: true, started: true });
      }

      if (p === '/api/demand/status') return json(res, 200, { ...demandStatus, aiDedup: demandDedupStatus });

      if (p === '/api/demand/report') {
        const name = path.basename(url.searchParams.get('name') || '');
        try {
          const text = await readDemandValidationReport(cfg, name);
          if (!text) return json(res, 404, { error: '报告不存在' });
          res.writeHead(200, { 'content-type': 'text/markdown; charset=utf-8', 'cache-control': 'no-store' });
          return res.end(text);
        } catch (e) { return json(res, 400, { error: String(e.message || e) }); }
      }

      if (p === '/api/demand/run' && req.method === 'POST') {
        if (demandStatus.running) return json(res, 409, { error: '需求验证任务正在运行' });
        const body = await readBody(req);
        const key = String(body.needKey || '');
        const queue = await listDemandValidationQueue(cfg);
        const item = queue.find((x) => x.file === key);
        if (!item) return json(res, 404, { error: '需求不存在于当前队列' });
        if (item.done) {
          // 失败标记不算真正的完成：删掉标记后允许重跑
          const file = findReport(cfg, item.file, 'demand-validation');
          let failed = false;
          if (file) {
            try { failed = JSON.parse(await fsp.readFile(file, 'utf8')).failed === true; } catch {}
            if (failed) {
              await fsp.rm(file, { force: true });
              const md = file.replace(/\.json$/i, '.md');
              await fsp.rm(md, { force: true });
            }
          }
          if (!failed) return json(res, 409, { error: '该需求已有调研报告' });
        }
        demandStatus.running = true;
        demandStatus.need = item.need;
        demandStatus.message = '准备调研';
        demandStatus.lastError = '';
        void (async () => {
          try {
            const ai = await loadAiConfig(cfg);
            const result = await runDemandValidation(cfg, ai, chat, item, { onProgress: (p) => { demandStatus.message = p.message || ''; } });
            demandStatus.lastResult = result;
            demandStatus.message = `完成：${result.sample} 帖`;
          } catch (e) {
            demandStatus.lastError = String(e.message || e);
            demandStatus.message = '调研失败';
          } finally { demandStatus.running = false; }
        })();
        return json(res, 202, { ok: true, started: true, need: item.need });
      }

      // ---- 1688 供应商寻源 ----
      if (p === '/api/sourcing/list') {
        const pending = await listSourcingPending(cfg);
        return json(res, 200, { records: await listSourcingRecords(cfg), pendingCount: pending.length, pendingSample: pending.slice(0, 8), cli: sourcingInfo() });
      }

      if (p === '/api/sourcing/report') {
        const name = path.basename(url.searchParams.get('name') || '');
        try {
          const text = await readSourcingReport(cfg, name);
          if (!text) return json(res, 404, { error: '报告不存在' });
          res.writeHead(200, { 'content-type': 'text/markdown; charset=utf-8', 'cache-control': 'no-store' });
          return res.end(text);
        } catch (e) { return json(res, 400, { error: String(e.message || e) }); }
      }

      // ---- pipeline (full automation) ----
      // 单个阶段启停：停止后该阶段不再取任务、不发起任何外部请求；
      // 其它阶段不受影响。恢复后重新进入循环。
      if (p === '/api/pipeline/stage' && req.method === 'POST') {
        const body = await readBody(req);
        const key = String(body.stage || '').trim();
        if (!STAGES.some((s) => s.key === key)) return json(res, 400, { error: 'unknown stage' });
        if (!pipeControl) return json(res, 503, { error: '流水线尚未启动' });
        const enabled = body.enabled !== false;
        const states = pipeControl.setStageEnabled(key, enabled);
        return json(res, 200, { ok: true, stage: key, enabled, stageEnabled: states || {} });
      }

      if (p === '/api/pipeline/status') {
        // a stage counts as active only if it reported something recently
        const now = Date.now();
        const active = {};
        for (const [k, v] of Object.entries(pipelineStatus.stagesActive || {})) {
          if (now - (v.at || 0) < 120000) active[k] = v; // 2 min freshness
        }
        // cross-check with the stage status objects: the pipeline may still be
        // inside a long-running document even if it has not emitted progress
        const stageRunning = convertStatus.running || aiStatus.running
          || productStatus.running || amazonStatus.running || status.running;
        pipelineStatus.stagesActive = active;
        const running = Object.keys(active).length > 0 || stageRunning;
        return json(res, 200, {
          ...pipelineStatus,
          running,
          phase: running ? 'running' : (pipelineStatus.phase === 'error' ? 'error' : 'idle'),
          stagesActive: active,
          config: cfg.pipeline,
          inWindow: inPipelineWindow(cfg),
          stages: STAGES,
          stageEnabled: pipeControl?.stageStates?.() || {},
          now: new Date().toLocaleString('zh-CN', { hour12: false }),
        });
      }

      if (p === '/api/pipeline/log') {
        const data = await loadPipelineLog(cfg);
        return json(res, 200, data);
      }

      if (p === '/api/pipeline/run' && req.method === 'POST') {
        runPipelineOnce();
        return json(res, 202, { ok: true, started: true });
      }

      if (p === '/api/pipeline/config' && req.method === 'POST') {
        const body = await readBody(req);
        const cur = cfg.pipeline || {};
        const next = {
          // count mode is manual-only; date mode is what turns the loop on
          mode: body.mode === 'date' ? 'date' : (body.mode === 'count' ? 'count' : (cur.mode || 'count')),
          enabled: body.enabled != null ? !!body.enabled : cur.enabled,
          count: Math.max(1, Number(body.count ?? cur.count) || 20),
          dateStart: body.dateStart != null ? String(body.dateStart) : cur.dateStart,
          dateEnd: body.dateEnd != null ? String(body.dateEnd) : cur.dateEnd,
          start: body.start != null ? String(body.start) : cur.start,
          end: body.end != null ? String(body.end) : cur.end,
          maxPostsPerRound: Math.max(1, Number(body.maxPostsPerRound ?? cur.maxPostsPerRound) || 20),
        };        // keep the two flags consistent: only date mode may auto-run
        if (next.mode === 'count') next.enabled = false;
        if (next.mode === 'date' && body.enabled == null) next.enabled = true;
        if (parseHM(next.start) == null || parseHM(next.end) == null) {
          return json(res, 400, { error: '时间格式应为 HH:MM' });
        }
        if ((next.dateStart && parseDate(next.dateStart) == null) || (next.dateEnd && parseDate(next.dateEnd) == null)) {
          return json(res, 400, { error: '日期格式应为 YYYY-MM-DD' });
        }
        if (next.dateStart && next.dateEnd && parseDate(next.dateStart) > parseDate(next.dateEnd)) {
          return json(res, 400, { error: '开始日期不能晚于结束日期' });
        }
        cfg.pipeline = next;
        try {
          const { saveModes } = await import('./config.mjs');
          await saveModes(cfg);
        } catch (e) {
          log('保存 config.json 失败：', String(e.message || e));
        }
        if (onPipelineChange) onPipelineChange();
        return json(res, 200, { ok: true, config: next });
      }

      // ---- 市场验证（直读家居选品的 markets.db，不再依赖外部服务）----
      if (p === '/api/market/health') {
        const info = marketDbStatus(cfg);
        return json(res, 200, { ok: info.ok, base: info.path, markets: info.markets, classified: info.classified });
      }

      if (p === '/api/market/query') {
        const name = url.searchParams.get('name') || '';
        if (!name.trim()) return json(res, 400, { error: 'name required' });
        try {
          const r = await queryZone(cfg, name.trim(), { limit: Number(url.searchParams.get('limit')) || 5 });
          return json(res, 200, r || { query: name.trim(), match_type: 'none', total: 0, items: [], area_context: {} });
        } catch (e) {
          return json(res, 502, { error: String(e.message || e) });
        }
      }

      if (p === '/api/market/verify' && req.method === 'POST') {
        if (marketVerifyRunning) return json(res, 409, { error: '正在验证中' });
        const body = await readBody(req);
        const name = path.basename(String(body.name || ''));
        if (!/\.amazon\.json$/i.test(name)) return json(res, 400, { error: 'bad name' });

        marketVerifyRunning = true;
        marketVerifyStatus.running = true;
        marketVerifyStatus.message = '准备中';
        marketVerifyStatus.current = 0;
        marketVerifyStatus.total = 0;
        try {
          const ai = await loadAiConfig(cfg);
          if (!ai.baseUrl || !ai.model) throw new Error('未配置模型');
          const result = await loadAmazonResult(cfg, name);
          await verifyMarkets(cfg, ai, chat, result, {
            onProgress: (pr) => {
              marketVerifyStatus.message = pr.product ? `验证：${pr.product}` : '完成';
              if (pr.current != null) marketVerifyStatus.current = pr.current;
              if (pr.total != null) marketVerifyStatus.total = pr.total;
            },
          });
          // persist back into the .amazon.json so the panel can render it
          const file = findReport(cfg, name, 'amazon-products');
          if (file) await fsp.writeFile(file, JSON.stringify(result, null, 2), 'utf8');
          marketVerifyStatus.message = '完成';
          return json(res, 200, { ok: true, result });
        } catch (e) {
          marketVerifyStatus.message = '失败：' + String(e.message || e);
          return json(res, 500, { error: String(e.message || e) });
        } finally {
          marketVerifyRunning = false;
          marketVerifyStatus.running = false;
        }
      }

      if (p === '/api/market/verify-status') {
        return json(res, 200, { ...marketVerifyStatus });
      }

      // ---- 搜索趋势（卖家精灵关键词反查 + 关键词数据）----
      if (p === '/api/trend/health') {
        return json(res, 200, { ok: await keywordApiHealthy(), base: TREND_SOURCE_BASE });
      }

      // 哪些商品会被纳入趋势分析，先给前端一个预览
      if (p === '/api/trend/candidates') {
        const name = path.basename(String(url.searchParams.get('name') || ''));
        if (!/\.amazon\.json$/i.test(name)) return json(res, 400, { error: 'bad name' });
        try {
          const result = await loadAmazonResult(cfg, name);
          const trackable = pickTrackableProducts(result);
          return json(res, 200, {
            total: trackable.length,
            items: trackable.map(({ product: x, markets }) => ({
              asin: x.asin, title: x.title, img: x.img, price: x.price,
              markets: markets.map((m) => ({
                market_name: m.market_name, region: m.region, region_label: m.region_label,
                tags: (m.tags || []).map((t) => ({ code: t.code, label: t.label, tone: t.tone })),
              })),
            })),
          });
        } catch (e) {
          return json(res, 500, { error: String(e.message || e) });
        }
      }

      if (p === '/api/trend/run' && req.method === 'POST') {
        if (trendRunning) return json(res, 409, { error: '趋势分析进行中' });
        const body = await readBody(req);
        const name = path.basename(String(body.name || ''));
        if (!/\.amazon\.json$/i.test(name)) return json(res, 400, { error: 'bad name' });

        trendRunning = true;
        Object.assign(trendStatus, { running: true, current: 0, total: 0, message: '准备中', doc: name });
        try {
          const result = await loadAmazonResult(cfg, name);
          const report = await buildSearchTrend(result, name, {
            refresh: Boolean(body.refresh),
            maxProducts: Number(body.maxProducts) || 12,
            maxKeywordsPerProduct: Number(body.maxKeywords) || 6,
            onProgress: (pr) => {
              trendStatus.message = pr.keyword
                ? `${pr.product} · ${pr.kwIndex}/${pr.kwTotal} ${pr.keyword}`
                : (pr.product || pr.message || '');
              if (pr.current != null) trendStatus.current = pr.current;
              if (pr.total != null) trendStatus.total = pr.total;
            },
          });
          await saveTrendReport(cfg, name, report, outPath);
          trendStatus.message = '完成';
          return json(res, 200, { ok: true, report });
        } catch (e) {
          trendStatus.message = '失败：' + String(e.message || e);
          return json(res, 500, { error: String(e.message || e) });
        } finally {
          trendRunning = false;
          trendStatus.running = false;
        }
      }

      if (p === '/api/trend/status') {
        return json(res, 200, { ...trendStatus });
      }

      // 读已生成的趋势报告
      // 按 ASIN 查它的搜索趋势（供运营计划侧边按钮调用）。
      // 从所有趋势报告里找出这个 ASIN 的那条商品记录，合并各批次的关键词。
      if (p === '/api/trend/by-asin') {
        const asin = String(url.searchParams.get('asin') || '').trim().toUpperCase();
        if (!/^[A-Z0-9]{10}$/.test(asin)) return json(res, 400, { error: 'bad asin' });
        try {
          const { listKindFiles } = await import('./paths.mjs');
          const files = listKindFiles(cfg, 'amazon-products', (f) => f.endsWith('.trend.json'));
          let found = null;
          const kwSeen = new Set();
          for (const f of files) {
            let rep;
            try { rep = JSON.parse(await fsp.readFile(f, 'utf8')); } catch { continue; }
            const hit = (rep.products || []).find((x) => String(x.asin).toUpperCase() === asin);
            if (!hit) continue;
            if (!found) {
              found = {
                asin: hit.asin, title: hit.title, img: hit.img, href: hit.href,
                price: hit.price, rating: hit.rating, markets: hit.markets || [],
                seasonClass: hit.seasonClass, seasonStrength: hit.seasonStrength,
                seasonality: hit.seasonality, peakMonthLabel: hit.peakMonthLabel,
                totalMonthlySearch: hit.totalMonthlySearch || 0,
                keywords: [], docs: [],
              };
            }
            found.docs.push(path.basename(f).replace(/\.trend\.json$/i, ''));
            for (const k of hit.keywords || []) {
              const key = String(k.keyword || '').toLowerCase();
              if (!key || kwSeen.has(key)) continue;
              kwSeen.add(key);
              found.keywords.push(k);
            }
            found.totalMonthlySearch = found.keywords.reduce((n, k) => n + (k.monthly_search || 0), 0);
          }
          if (!found) return json(res, 404, { error: `${asin} 还没有搜索趋势数据`, asin });
          found.keywords.sort((a, b) => (b.monthly_search || 0) - (a.monthly_search || 0));
          return json(res, 200, found);
        } catch (e) {
          return json(res, 500, { error: String(e.message || e) });
        }
      }

      if (p === '/api/trend/report') {
        const name = path.basename(String(url.searchParams.get('name') || ''));
        if (!/\.amazon\.json$/i.test(name)) return json(res, 400, { error: 'bad name' });
        const file = findReport(cfg, name.replace(/\.amazon\.json$/i, '.trend.json'), 'amazon-products');
        if (!file) return json(res, 404, { error: '还没有趋势报告，先运行一次' });
        try {
          return json(res, 200, await loadTrendReport(file));
        } catch (e) {
          return json(res, 500, { error: String(e.message || e) });
        }
      }

      // ---- 产品运营计划（本地引擎：直读家居选品数据 + 卖家精灵 CDP + 面板模型）----
      if (p === '/api/plan/sku' && req.method === 'GET') {
        const asin = String(url.searchParams.get('asin') || '').trim().toUpperCase();
        if (!/^[A-Z0-9]{10}$/.test(asin)) return json(res, 400, { error: 'bad asin' });
        return json(res, 200, await getSkuInput(cfg, asin));
      }
      if (p === '/api/plan/sku' && req.method === 'POST') {
        const body = await readBody(req);
        const asin = String(body.asin || '').trim().toUpperCase();
        if (!/^[A-Z0-9]{10}$/.test(asin)) return json(res, 400, { error: 'bad asin' });
        let entry;
        if (Array.isArray(body.skus) && body.skus.length) {
          entry = { skus: body.skus, marketplace: body.marketplace || 'US', ...body.skus[0] };
        } else entry = body.sku || {};
        await saveSkuInput(cfg, asin, entry);
        return json(res, 200, { ok: true, asin, entry, count: body.skus?.length || 0 });
      }
      if (p === '/api/plan/profit-quote' && req.method === 'POST') {
        const body = await readBody(req);
        const sku = body.sku || {};
        if (!sku.selling_price || !sku.purchase_cost_cny) return json(res, 400, { error: '售价和采购价必填' });
        try {
          const profitBase = process.env.PROFIT_API_BASE || 'http://192.168.1.114:3122';
          const cmPerIn = 2.54, gPerLb = 453.59237;
          const payload = {
            marketplace: sku.marketplace || 'US', sales_platform: sku.sales_platform || 'amazon_us',
            selling_price: Number(sku.selling_price), sourcing_cost_rmb: Number(sku.purchase_cost_cny),
            quantity_per_order: Number(sku.quantity_per_order) || 1, fulfillment: 'fba',
            postcode: String(sku.postcode || '91710'), ads_cost_rate: Number(sku.ads_cost_rate ?? 15),
          };
          const l = Number(sku.length_cm) || 0, w = Number(sku.width_cm) || 0;
          const h = Number(sku.height_cm) || 0, g = Number(sku.weight_g) || 0;
          if (l && w && h && g) payload.dimensions = {
            length_in: +(l / cmPerIn).toFixed(3), width_in: +(w / cmPerIn).toFixed(3),
            height_in: +(h / cmPerIn).toFixed(3), weight_lb: +(g / gPerLb).toFixed(4),
          };
          const endpoint = body.mode === 'estimate' ? '/api/v1/profit/estimate' : '/api/v1/profit/all-channels';
          const result = await fetch(`${profitBase}${endpoint}`, {
            method: 'POST', headers: { 'content-type': 'application/json' },
            body: JSON.stringify(payload), signal: AbortSignal.timeout(60000),
          });
          let data; try { data = await result.json(); } catch { data = { error: `HTTP ${result.status}` }; }
          return json(res, result.ok ? 200 : (result.status >= 500 ? 502 : result.status), data);
        } catch (e) {
          return json(res, 502, { error: `利润接口不可达：${String(e.message || e)}` });
        }
      }

      if (p === '/api/plan/health') {
        const ok = await planApiHealthy(cfg);
        const info = planSourceInfo(cfg);
        return json(res, 200, { ok, base: ok ? `本地计划引擎（${info.db}）` : '本地计划引擎（市场库不可用且卖家精灵 Chrome 未连接）' });
      }

      // 运营计划页面需要的完整本地数据包（商品/家族/市场统计/竞品/评论/关键词/场景等）。
      if (p === '/api/plan/bundle') {
        const asin = String(url.searchParams.get('asin') || '').trim().toUpperCase();
        if (!/^[A-Z0-9]{10}$/.test(asin)) return json(res, 400, { error: 'bad asin' });
        try {
          const marketId = url.searchParams.get('market_id') || null;
          const enableSellerFetch = url.searchParams.get('fetch') === '1';
          if (enableSellerFetch && sellerspriteThrottleStatus().blocked) return json(res, 429, { error: '卖家精灵风控暂停中。', throttle: sellerspriteThrottleStatus() });
          const bundle = await buildPlanBundle(cfg, asin, { marketId, enableSellerFetch });
          if (!bundle.product && !bundle.deepdive?.seed?.asin) {
            return json(res, 404, { error: `找不到 ${asin} 的商品数据`, bundle });
          }
          return json(res, 200, bundle);
        } catch (e) {
          return json(res, 500, { error: String(e.message || e) });
        }
      }
      if (p === '/api/plan/collect' && req.method === 'POST') {
        const body = await readBody(req);
        const asin = String(body.asin || '').trim().toUpperCase();
        if (!/^[A-Z0-9]{10}$/.test(asin)) return json(res, 400, { error: 'bad asin' });
        if (sellerspriteThrottleStatus().blocked) return json(res, 429, { error: '卖家精灵风控暂停中，先人工完成验证再恢复。', throttle: sellerspriteThrottleStatus() });
        try {
          const data = await collectDeepdive(cfg, asin, {
            withReviews: true,
            onProgress: pr => { planStatus.asin=asin; planStatus.running=true; planStatus.message=pr.message||'采集中'; },
          });
          if (data.error) return json(res, 502, { error: data.error });
          return json(res, 200, { ok: true, deepdive: data });
        } catch (e) {
          return json(res, e.rateLimited ? 429 : (e.busy ? 409 : 502), { error: String(e.message || e), rateLimited: !!e.rateLimited });
        } finally { planStatus.running=false; }
      }
      if (p === '/api/plan/reverse' && req.method === 'POST') {
        const body = await readBody(req);
        const asin = String(body.asin || '').trim().toUpperCase();
        if (!/^[A-Z0-9]{10}$/.test(asin)) return json(res, 400, { error: 'bad asin' });
        if (sellerspriteThrottleStatus().blocked) return json(res, 429, { error: '卖家精灵风控暂停中。', throttle: sellerspriteThrottleStatus() });
        try {
          const product = (await import('./market-db.mjs')).lookupProduct(cfg, asin);
          const data = await reverseKeywordAnalyze(cfg, asin, { asinTitle: product?.title || '' , refresh: true });
          return json(res, data.error ? 502 : 200, { ok: !data.error, reverseData: data });
        } catch(e) { return json(res, e.rateLimited ? 429 : 502, {error:String(e.message||e),rateLimited:!!e.rateLimited}); }
      }
      if (p === '/api/plan/scenario' && req.method === 'POST') {
        const body = await readBody(req);
        const asin = String(body.asin || '').trim().toUpperCase();
        if (!/^[A-Z0-9]{10}$/.test(asin)) return json(res, 400, { error: 'bad asin' });
        try {
          const ai = await loadAiConfig(cfg);
          const card = await buildFactCard(cfg, asin);
          const result = await analyzeScenario(cfg, ai, chat, card);
          result.asin = asin;
          result.fact_card = card;
          result.generated_at = new Date().toISOString();
          result.keyword_directions = (result.search_terms || []).map(s => ({ keyword: s.term, type: s.intent }));
          await saveCachedScenario(cfg, asin, result);
          return json(res, 200, { ok: true, scenario: result });
        } catch (e) {
          return json(res, 500, { error: String(e.message || e) });
        }
      }
      if (p === '/api/plan/reviews' && req.method === 'POST') {
        const body = await readBody(req), asin=String(body.asin||'').trim().toUpperCase();
        if(!/^[A-Z0-9]{10}$/.test(asin))return json(res,400,{error:'bad asin'});
        if(sellerspriteThrottleStatus().blocked)return json(res,429,{error:'卖家精灵风控暂停中。',throttle:sellerspriteThrottleStatus()});
        try{
          const [self, peers]=await Promise.all([getSsReviews(cfg,asin),Promise.resolve(reviewPeers(cfg,asin))]);
          let result=self;
          if(body.refresh){
            const data=await collectDeepdive(cfg,asin,{withReviews:true,refresh:true,onProgress:pr=>{planStatus.asin=asin;planStatus.running=true;planStatus.message=pr.message||'采集评论';}});
            if(data.error)return json(res,502,{error:data.error});
            result=await getSsReviews(cfg,asin);
          }
          const data=await buildPlanBundle(cfg,asin,{enableSellerFetch:false});
          return json(res,200,{ok:true,reviews:result,reviewSummary:data.reviewSummary,peers:peers.asins||[]});
        }catch(e){return json(res,e.rateLimited?429:502,{error:String(e.message||e),rateLimited:!!e.rateLimited});}
        finally{planStatus.running=false;}
      }
      if (p === '/api/plan/amazon-listing' && req.method === 'POST') {
        const body = await readBody(req);
        const asin = String(body.asin || '').trim().toUpperCase();
        if (!/^[A-Z0-9]{10}$/.test(asin)) return json(res, 400, { error: 'bad asin' });
        try {
          const { getListing } = await import('./plan-data.mjs');
          const cached = await getListing(cfg, asin);
          if (cached && !body.refresh) return json(res, 200, { ok: true, listing: cached, cached: true });
          const listing = await fetchAmazonListing(cfg, asin);
          const { homeDataDir } = await import('./market-db.mjs');
          const fsp = await import('node:fs/promises');
          const out = path.join(homeDataDir(cfg), 'listing_cache', `${asin}.json`);
          await fsp.mkdir(path.dirname(out), { recursive: true });
          await fsp.writeFile(out, JSON.stringify(listing, null, 1), 'utf8');
          return json(res, 200, { ok: true, listing });
        } catch (e) { return json(res, 502, { error: String(e.message || e), blocked: !!e.amazonBlocked }); }
      }
      if (p === '/api/plan/save' && req.method === 'POST') {
        const body = await readBody(req);
        const asin = String(body.asin || '').trim().toUpperCase();
        if (!/^[A-Z0-9]{10}$/.test(asin)) return json(res, 400, { error: 'bad asin' });
        try { await savePlan(cfg, outPath, asin, { ...(body.record || {}), asin, generatedAt: new Date().toLocaleString('zh-CN', { hour12:false }) }); return json(res, 200, {ok:true}); }
        catch(e) { return json(res, 500, {error:String(e.message||e)}); }
      }
      if (p === '/api/plan/listing-ai' && req.method === 'POST') {
        const body = await readBody(req);
        const asin = String(body.asin || '').trim().toUpperCase();
        if (!/^[A-Z0-9]{10}$/.test(asin)) return json(res, 400, { error: 'bad asin' });
        try {
          const ai = await loadAiConfig(cfg);
          const listing = await generateListingAi(cfg, ai, chat, asin, { refresh: !!body.refreshAi });
          if (listing?.error) return json(res, 502, { error: listing.error });
          return json(res, 200, { ok: true, listing, warning: listing.brief?.keywords?.error || '' });
        } catch (e) {
          return json(res, 500, { error: String(e.message || e) });
        }
      }

      if (p === '/api/plan/keyword' && req.method === 'POST') {
        const body = await readBody(req);
        const keyword = String(body.keyword || '').trim();
        if (!keyword) return json(res, 400, { error: '缺少关键词' });
        if (sellerspriteThrottleStatus().blocked) return json(res, 429, { error: '卖家精灵风控暂停中。请稍后完成验证后重试。', throttle: sellerspriteThrottleStatus() });
        try {
          const data = await fetchKeywordData(cfg, keyword);
          return json(res, 200, { ok: true, keyword: data });
        } catch (e) {
          return json(res, 502, { error: String(e.message || e), rateLimited: !!e.rateLimited });
        }
      }

      // 兼容原 8501 运营计划页的商品搜索 / 家族 / 分位 / 评论配套接口。
      if (p === '/api/product_lookup') {
        const q = String(url.searchParams.get('q') || '').trim();
        if (!q) return json(res, 400, { error: '缺少 q' });
        const { productLookup } = await import('./market-db.mjs');
        return json(res, 200, productLookup(cfg, q));
      }
      if (p === '/api/family') {
        const asin = String(url.searchParams.get('asin') || '').trim().toUpperCase();
        const extra = String(url.searchParams.get('asins') || '').split(',').map(x => x.trim().toUpperCase()).filter(Boolean);
        const { familyRows } = await import('./market-db.mjs');
        return json(res, 200, familyRows(cfg, [asin, ...extra].filter(Boolean)));
      }
      if (p === '/api/products/stats') {
        const marketId = String(url.searchParams.get('market_id') || '').trim();
        if (!marketId) return json(res, 400, { error: '缺少 market_id' });
        const { marketProductStats } = await import('./market-db.mjs');
        const data = marketProductStats(cfg, marketId);
        return data.notFound ? json(res, 404, { error: '未找到该细分市场的商品数据' }) : json(res, 200, data);
      }
      if (p === '/api/products/list') {
        const marketId = String(url.searchParams.get('market_id') || '').trim();
        if (!marketId) return json(res, 400, { error: '缺少 market_id' });
        const { marketProducts } = await import('./market-db.mjs');
        return json(res, 200, marketProducts(cfg, marketId, {
          quadrant: url.searchParams.get('quadrant') || '',
          limit: Number(url.searchParams.get('limit')) || 2000,
        }));
      }
      if (p === '/api/region') {
        const { getRegionData } = await import('./plan-data.mjs');
        return json(res, 200, await getRegionData(cfg));
      }
      if (p === '/api/plan/throttle') {
        return json(res, 200, sellerspriteThrottleStatus());
      }
      if (p === '/api/plan/resume-sellersprite' && req.method === 'POST') {
        // 用户确认已在浏览器中人工完成验证后，清除全局请求暂停与流水线退避。
        clearSellerspriteThrottle();
        resetSellerspriteBackoff();
        return json(res, 200, { ok: true, throttle: sellerspriteThrottleStatus() });
      }
      if (p === '/api/plan/ss-login') {
        try {
          const s = await checkSellerspriteLogin();
          return json(res, 200, { loggedIn: false, cdpConnected: Boolean(s.cdp), cookieSynced: false, probeSkipped: true });
        } catch {
          return json(res, 200, { loggedIn: false });
        }
      }

      // 弹出卖家精灵登录窗口（本地实现：新开 9333 Chrome 的登录标签并置前）
      if (p === '/api/plan/open-login' && req.method === 'POST') {
        try {
          await openSellerspriteLogin();
          return json(res, 200, { ok: true });
        } catch (e) {
          return json(res, 500, { error: String(e.message || e) });
        }
      }

      // 非季节性商品清单（趋势里筛出来的），带原评论和创新点
      if (p === '/api/plan/candidates') {
        try {
          const items = await listPlanCandidates(cfg);
          return json(res, 200, { total: items.length, items });
        } catch (e) {
          return json(res, 500, { error: String(e.message || e) });
        }
      }

      // 所有已生成的运营计划，按 ASIN 索引
      if (p === '/api/plan/list') {
        try {
          const out = await listSavedPlanRecords(cfg);
          return json(res, 200, { plans: out });
        } catch (e) {
          return json(res, 500, { error: String(e.message || e) });
        }
      }

      // 单个 ASIN 的运营计划（没有就返回 404，前端据此显示「生成」按钮）
      if (p === '/api/plan/get') {
        const asin = String(url.searchParams.get('asin') || '').trim().toUpperCase();
        if (!/^[A-Z0-9]{10}$/.test(asin)) return json(res, 400, { error: 'bad asin' });
        try {
          const plan = await loadPlan(cfg, asin);
          if (!plan) return json(res, 404, { error: '还没有运营计划' });
          return json(res, 200, plan);
        } catch (e) {
          return json(res, 500, { error: String(e.message || e) });
        }
      }

      // 生成一个 ASIN 的运营计划（本地组装 + AI 改良分析）
      if (p === '/api/plan/full' && req.method === 'POST') {
        if (planRunning) return json(res, 409, { error: '已有运营计划正在处理' });
        const body = await readBody(req);
        const asin = String(body.asin || '').trim().toUpperCase();
        if (!/^[A-Z0-9]{10}$/.test(asin)) return json(res, 400, { error: 'bad asin' });
        if (sellerspriteThrottleStatus().blocked) return json(res, 429, { error: '卖家精灵风控暂停中。请完成人工验证后再恢复。', throttle: sellerspriteThrottleStatus() });
        planRunning = true;
        Object.assign(planStatus, { running: true, asin, message: '开始完整运营计划' });
        try {
          const ai = await loadAiConfig(cfg);
          const raw = await fetchPlan(cfg, ai, chat, asin, {
            collect: body.collect !== false, withListing: true, refreshAi: !!body.refreshAi,
            onProgress: pr => { if (pr.message) planStatus.message = pr.message; },
          });
          const candidates = await listPlanCandidates(cfg);
          const ctx = candidates.find(c => c.asin === asin) || { asin, title: raw.product?.title || '', quotes: [], novelty: null, need: '' };
          let improvement = null, improvementError = null;
          try {
            if (ai.baseUrl && ai.model) improvement = await analyzeImprovement(ai, chat, {
              product: { ...ctx, ...raw.product, novelty: ctx.novelty }, need: ctx.need,
              quotes: ctx.quotes || [], plan: raw,
            });
            else improvementError = '未配置模型，跳过改良分析';
          } catch (e) { improvementError = String(e.message || e); }
          const skuState = await getSkuInput(cfg, asin);
          const record = { asin, generatedAt: new Date().toLocaleString('zh-CN', { hour12:false }), context:ctx, plan:raw, improvement, improvementError, sku: skuState.sku || { skus: skuState.skus || [] } };
          await savePlan(cfg, outPath, asin, record);
          planStatus.message = '完整运营计划完成';
          return json(res, 200, { ok:true, record });
        } catch(e) {
          planStatus.message = String(e.message || e);
          return json(res, e.rateLimited ? 429 : (e.busy ? 409 : 500), { error:String(e.message || e), rateLimited:!!e.rateLimited, busy:!!e.busy });
        } finally { planRunning = false; planStatus.running = false; }
      }
      if (p === '/api/plan/run' && req.method === 'POST') {
        if (planRunning) return json(res, 409, { error: '正在生成其它运营计划' });
        const body = await readBody(req);
        const asin = String(body.asin || '').trim().toUpperCase();
        if (!/^[A-Z0-9]{10}$/.test(asin)) return json(res, 400, { error: 'bad asin' });

        planRunning = true;
        Object.assign(planStatus, { running: true, current: 0, total: 0, message: '拉取运营计划', asin });
        try {
          // 1) 找到这个 ASIN 的上下文（原评论、创新点）
          const candidates = await listPlanCandidates(cfg);
          const ctx = candidates.find((c) => c.asin === asin) || { asin, title: '', quotes: [], novelty: null, need: '' };

          // 2) 本地组装运营计划（深挖采集 + 评论归纳 + 关键词反查 + 场景 AI + Listing）
          const ai = await loadAiConfig(cfg);
          const raw = await fetchPlan(cfg, ai, chat, asin, {
            collect: body.collect !== false,
            onProgress: (pr) => { if (pr.message) planStatus.message = pr.message; },
          });
          planStatus.message = '分析可创新处';

          // 3) 让模型结合创新点 + 原评论 + 评论分析，总结可创新处
          let improvement = null;
          let improvementError = null;
          try {
            if (ai.baseUrl && ai.model) {
              improvement = await analyzeImprovement(ai, chat, {
                product: { ...ctx, ...raw.product, novelty: ctx.novelty },
                need: ctx.need,
                quotes: ctx.quotes,
                plan: raw,
              });
            } else {
              improvementError = '未配置模型，跳过了改良分析';
            }
          } catch (e) {
            improvementError = String(e.message || e);
          }

          const record = {
            asin,
            generatedAt: new Date().toLocaleString('zh-CN', { hour12: false }),
            context: ctx,
            plan: raw,
            improvement,
            improvementError,
          };
          await savePlan(cfg, outPath, asin, record);
          planStatus.message = '完成';
          return json(res, 200, { ok: true, plan: record });
        } catch (e) {
          planStatus.message = '失败：' + String(e.message || e);
          return json(res, 500, { error: String(e.message || e) });
        } finally {
          planRunning = false;
          planStatus.running = false;
        }
      }

      if (p === '/api/plan/status') {
        return json(res, 200, { ...planStatus });
      }

      // ---- region analysis: innovative vs ordinary products + creative ideas ----
      if (p === '/api/amazon/analyze' && req.method === 'POST') {
        if (regionAnalyzeRunning) return json(res, 409, { error: '正在分析中' });
        const body = await readBody(req);
        const name = path.basename(String(body.name || ''));
        if (!/\.amazon\.json$/i.test(name)) return json(res, 400, { error: 'bad name' });

        regionAnalyzeRunning = true;
        regionAnalyzeStatus.running = true;
        regionAnalyzeStatus.message = '准备中';
        regionAnalyzeStatus.current = 0;
        regionAnalyzeStatus.total = 0;
        try {
          const ai = await loadAiConfig(cfg);
          if (!ai.baseUrl || !ai.model) throw new Error('未配置模型');
          const result = await loadAmazonResult(cfg, name);
          const models = analysisModels(ai);
          await analyzeRegions(ai, models, result, {
            onProgress: (pr) => {
              regionAnalyzeStatus.message = pr.item ? `${pr.phase === 'novelty' ? '判断创新' : '设计创意'}：${pr.item}` : '完成';
              if (pr.current != null) regionAnalyzeStatus.current = pr.current;
              if (pr.total != null) regionAnalyzeStatus.total = pr.total;
            },
          });
          const file = findReport(cfg, name, 'amazon-products');
          if (file) await fsp.writeFile(file, JSON.stringify(result, null, 2), 'utf8');
          regionAnalyzeStatus.message = '完成';
          return json(res, 200, { ok: true, result });
        } catch (e) {
          regionAnalyzeStatus.message = '失败：' + String(e.message || e);
          return json(res, 500, { error: String(e.message || e) });
        } finally {
          regionAnalyzeRunning = false;
          regionAnalyzeStatus.running = false;
        }
      }

      if (p === '/api/amazon/analyze-status') {
        return json(res, 200, { ...regionAnalyzeStatus });
      }

      json(res, 404, { error: 'not found' });
    } catch (e) {
      json(res, 500, { error: String(e.message || e) });
    }
  });

  return {
    server, runOnce, status, applyPipelineProgress,
    registerPipelineControl,
    // lets the pipeline avoid colliding with a manual run on the same stage
    isBusy: (stage) => {
      if (stage === 'convert') return convertStatus.running;
      if (stage === 'analyze') return aiStatus.running;
      if (stage === 'product') return productStatus.running;
      if (stage === 'amazon') return amazonStatus.running;
      if (stage === 'market') return marketVerifyRunning;
      if (stage === 'trend') return trendRunning;
      if (stage === 'plan') return planRunning;
      return false;
    },
    // The pipeline drives the same stages; without these the panel would keep
    // showing "空闲" while work is actually happening.
    setStageStatus: (stage, patch) => {
      const target = stage === 'convert' ? convertStatus
        : stage === 'analyze' ? aiStatus
        : stage === 'product' ? productStatus
        : stage === 'amazon' ? amazonStatus
        : null;
      if (target) Object.assign(target, patch);
      // market verification keeps its state in marketVerifyStatus
      if (stage === 'market' && patch) {
        if (patch.running != null) marketVerifyStatus.running = !!patch.running;
        if (patch.message) marketVerifyStatus.message = patch.message;
      }
      // search trend keeps its state in trendStatus
      if (stage === 'trend' && patch) {
        if (patch.running != null) trendStatus.running = !!patch.running;
        if (patch.message) trendStatus.message = patch.message;
      }
      // product plan keeps its state in planStatus
      if (stage === 'plan' && patch) {
        if (patch.running != null) planStatus.running = !!patch.running;
        if (patch.message) planStatus.message = patch.message;
      }
      // also mirror into the pipeline's own active map so the flow diagram lights up
      if (patch && (patch.running !== undefined || patch.message)) {
        pipelineStatus.stagesActive = pipelineStatus.stagesActive || {};
        if (patch.running) {
          pipelineStatus.stagesActive[stage] = {
            name: { convert: '插件转化', analyze: 'AI 需求分析', product: 'AI 推测商品', amazon: '亚马逊选品', collect: '采集 URL', market: '市场验证', trend: '搜索趋势', plan: '运营计划' }[stage] || stage,
            detail: patch.message || patch.phase || '',
            at: Date.now(),
          };
        } else {
          delete pipelineStatus.stagesActive[stage];
        }
      }
    },
  };
}

// Date mode scheduler: while the window is active it keeps collecting back to
// back (a new run starts as soon as the previous one finishes). Outside the
// window it stays idle.
export function startScheduler(cfg, runOnce, status) {
  let stopped = false;
  let waiting = false;

  const loop = async () => {
    if (waiting) return;
    if (cfg.mode !== 'date' || !dateModeActive(cfg)) {
      status.nextRunAt = cfg.mode === 'date' ? '不在日期/时间范围（已暂停）' : null;
      return;
    }
    waiting = true;
    try {
      while (!stopped && cfg.mode === 'date' && dateModeActive(cfg)) {
        // a manual run may already be in progress — don't stack on top of it
        if (status.running) {
          status.nextRunAt = '窗口内，等待当前任务结束';
          await new Promise((r) => setTimeout(r, 15000));
          continue;
        }
        status.nextRunAt = '窗口内运行中';
        const r = await runOnce('scheduled');
        if (!r?.ok && r?.error) {
          // transient failure (browser down, not logged in): back off, don't spin
          await new Promise((r2) => setTimeout(r2, 60000));
        }
        if (stopped) break;
        await new Promise((r2) => setTimeout(r2, 3000));
      }
    } finally {
      waiting = false;
      if (!stopped) status.nextRunAt = cfg.mode === 'date' ? '不在日期/时间范围（已暂停）' : null;
    }
  };

  const arm = () => {
    log(cfg.mode === 'date' && cfg.dateMode?.dateStart
      ? `日期模式：${cfg.dateMode.dateStart} ~ ${cfg.dateMode.dateEnd}，每天 ${cfg.dateMode.start}-${cfg.dateMode.end} 连续采集`
      : '数量模式：仅手动运行');
    loop();
  };

  const timer = setInterval(() => { if (!status.running) loop(); }, 60 * 1000);
  arm();

  return {
    arm,
    stop() { stopped = true; clearInterval(timer); },
  };
}
