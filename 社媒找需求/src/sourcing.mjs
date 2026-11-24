// 供应商阶段（找商品模式）：对市场验证通过的商品，调 1688 官方网关的
// find_product 接口按关键词搜同款货源商品，每个商品保存 3 款——带图片、
// 批发价、起批量、销量和供应商公司名。
// 签名与「家居选品/ali1688.py」同款（x-csk-* HMAC-SHA256，版本 1.7.0）；
// AK 读 ~/.openclaw/openclaw.json（cli.py configure 写入）或 ALI_1688_AK 环境变量。
import fsp from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import crypto from 'node:crypto';
import { findReport, listKindFiles, outPath } from './paths.mjs';
import { listAmazonDocs } from './amazon-pick.mjs';

const GATEWAY = process.env['1688_GATEWAY_URL'] || 'https://skills-gateway.1688.com';
const FIND_PRODUCT_API = '/api/find_product/1.0.0';
const SKILL_VERSION = '1.7.0';
const MATCH_COUNT = 3;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
let pendingCache = { at: 0, value: null, pending: null };
let akCache = { at: 0, raw: null };

function openClawConfigPath() {
  const dir = process.env.OPENCLAW_CONFIG_DIR || path.join(os.homedir(), '.openclaw');
  return path.join(dir, 'openclaw.json');
}

async function loadRawAk() {
  if (akCache.raw && Date.now() - akCache.at < 60000) return akCache.raw;
  const env = (process.env.ALI_1688_AK || '').trim();
  if (env) { akCache = { at: Date.now(), raw: env }; return env; }
  try {
    const cfg = JSON.parse(await fsp.readFile(openClawConfigPath(), 'utf8'));
    const entry = cfg?.skills?.entries?.['1688-shopkeeper'] || {};
    const raw = String(entry.apiKey || entry?.env?.ALI_1688_AK || '').trim();
    akCache = { at: Date.now(), raw };
    return raw;
  } catch { akCache = { at: Date.now(), raw: '' }; return ''; }
}

function splitAk(raw) {
  // base64url 解码后：前 32 位是 secret，其余是 ID；解不开则按前 32 位硬切
  try {
    const decoded = Buffer.from(raw, 'base64url').toString('utf8');
    if (decoded && decoded.length > 32) return { akId: decoded.slice(32), akSecret: decoded.slice(0, 32) };
  } catch {}
  if (raw.length > 32) return { akId: raw.slice(32), akSecret: raw.slice(0, 32) };
  return null;
}

function contentMd5(body) {
  return crypto.createHash('md5').update(body, 'utf8').digest('base64');
}

function canonicalResource(uri) {
  const idx = uri.indexOf('?');
  if (idx < 0) return uri;
  const pathname = uri.slice(0, idx);
  const params = [...new URLSearchParams(uri.slice(idx + 1)).entries()]
    .sort((a, b) => (a[0] < b[0] ? -1 : 1))
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`);
  return params.length ? `${pathname}?${params.join('&')}` : pathname;
}

function buildHeaders(method, uri, body, akId, akSecret) {
  const timestamp = String(Math.floor(Date.now() / 1000));
  const nonce = crypto.randomBytes(4).toString('hex');
  const md5 = contentMd5(body);
  const contentType = 'application/json';
  const csk = {
    'x-csk-ak': akId,
    'x-csk-time': timestamp,
    'x-csk-nonce': nonce,
    'x-csk-content-md5': md5,
    'x-csk-version': SKILL_VERSION,
  };
  const canonicalHeaders = Object.keys(csk).sort()
    .map((k) => `${k.toLowerCase()}:${String(csk[k]).trim()}\n`).join('');
  const stringToSign = `${method.toUpperCase()}\n${md5}\n${contentType}\n${timestamp}\n${canonicalHeaders}${canonicalResource(uri)}`;
  const sign = crypto.createHmac('sha256', akSecret).update(stringToSign, 'utf8').digest('base64');
  return { 'Content-Type': contentType, 'x-csk-sign': sign, ...csk };
}

function extractItems(payload) {
  const candidates = [
    payload.model,
    payload.data,
    payload.model && typeof payload.model === 'object' ? payload.model.data : null,
    payload.data && typeof payload.data === 'object' ? payload.data.data : null,
  ];
  for (const cand of candidates) {
    if (Array.isArray(cand) && cand.length && cand[0] && typeof cand[0] === 'object') return cand;
  }
  return [];
}

const toInt = (v) => { const n = Math.round(Number(v)); return Number.isFinite(n) ? n : null; };

async function findProducts(query, { pageSize = 20 } = {}) {
  const raw = (await loadRawAk()).trim();
  if (!raw) {
    const e = new Error('1688 AK 未配置——运行技能的 cli.py configure YOUR_AK，或在面板「供应商」页确认');
    e.needsVerification = true;
    throw e;
  }
  const ak = splitAk(raw);
  if (!ak || !ak.akId) {
    const e = new Error('1688 AK 格式不正确');
    e.needsVerification = true;
    throw e;
  }
  const body = JSON.stringify({
    query,
    pageSize: Math.max(1, Math.min(pageSize, 100)),
    purchaseAmount: 100,
    scoreLevel: 'medium',
    tags: '4306497',
  });
  let lastErr = null;
  for (let attempt = 0; attempt < 3; attempt++) {
    if (attempt > 0) await sleep(Math.min(2000 * attempt, 8000));
    let resp;
    try {
      resp = await fetch(GATEWAY + FIND_PRODUCT_API, {
        method: 'POST',
        headers: buildHeaders('POST', FIND_PRODUCT_API, body, ak.akId, ak.akSecret),
        body,
        signal: AbortSignal.timeout(60000),
      });
    } catch (e) {
      lastErr = e;
      continue;
    }
    if (resp.status === 401) {
      const e = new Error('1688 签名无效或 AK 已失效（401）');
      e.needsVerification = true;
      throw e;
    }
    if (resp.status === 429) {
      const e = new Error('1688 接口限流（429），稍后再试');
      e.rateLimited = true;
      throw e;
    }
    if (!resp.ok) {
      lastErr = new Error(`1688 网关 HTTP ${resp.status}：${(await resp.text().catch(() => '')).slice(0, 200)}`);
      if (resp.status >= 500) continue;
      throw lastErr;
    }
    let payload;
    try { payload = await resp.json(); } catch { throw new Error('1688 网关返回的不是 JSON'); }
    if (payload.success === false) {
      const msg = String(payload.msgInfo || payload.msgCode || '未知业务错误');
      const e = new Error(`1688 接口报错：${msg}`);
      if (/限流|429/.test(msg)) e.rateLimited = true;
      if (/AK 未配置|签名无效|401/.test(msg)) e.needsVerification = true;
      throw e;
    }
    return extractItems(payload);
  }
  throw new Error(`1688 网关重试 3 次仍失败：${lastErr?.message || lastErr}`);
}

export function sourcingInfo() {
  return {
    gateway: GATEWAY,
    api: FIND_PRODUCT_API,
    openclawConfig: openClawConfigPath(),
  };
}

// 市场验证通过的待寻源商品：verifiedAt 存在且商品查到市场区（marketZone 命中），
// 且还没有 sourcing 记录。
export async function listSourcingPending(cfg) {
  if (pendingCache.value && Date.now() - pendingCache.at < 30000) return pendingCache.value;
  if (pendingCache.pending) return pendingCache.pending;
  const pending = (async () => {
    const done = new Set(listKindFiles(cfg, 'sourcing', (f) => /^sourcing-[A-Z0-9]{10}\.json$/i.test(f))
      .map((f) => path.basename(f, '.json').replace(/^sourcing-/i, '').toUpperCase()));
    const map = new Map();
    for (const doc of await listAmazonDocs(cfg)) {
      if (!doc.productCount) continue;
      const file = findReport(cfg, doc.jsonName, 'amazon-products');
      if (!file) continue;
      let data;
      try { data = JSON.parse(await fsp.readFile(file, 'utf8')); } catch { continue; }
      if (!data.verifiedAt) continue; // 市场验证必须先跑完
      for (const n of data.needs || []) {
        for (const p of n.products || []) {
          if (!p.asin || map.has(p.asin.toUpperCase()) || done.has(p.asin.toUpperCase())) continue;
          if (!p.marketZone?.items?.length) continue; // 市场验证未通过（没查到市场区）
          map.set(p.asin.toUpperCase(), {
            asin: p.asin,
            title: clean(p.title),
            image: clean(p.img) || '',
            keyword: clean(p.keywordZh) || clean(p.keyword) || '',
            need: clean(n.need),
            doc: doc.jsonName,
          });
        }
      }
    }
    return [...map.values()];
  })();
  pendingCache = { pending };
  try { return await pending; } catch (e) { pendingCache = { at: 0, value: null, pending: null }; throw e; }
}

// 1688 找同款货源：每个商品保存 3 款（图 + 价 + 供应商公司）
export async function runSourcing(cfg, item, { onProgress = () => {} } = {}) {
  if (!item?.asin) throw new Error('缺少商品');
  const keyword = item.keyword || item.title;
  if (!keyword) throw new Error('商品缺少可用的搜索关键词');
  onProgress({ message: `1688 找同款：${keyword}` });
  const items = await findProducts(keyword);
  const matches = items.slice(0, MATCH_COUNT).map((x) => {
    const pid = String(x.itemId || '');
    const price = Number(x.currentPrice);
    return {
      title: clean(x.title),
      image: clean(x.imageUrl),
      url: clean(x.detailUrl) || (pid ? `https://detail.1688.com/offer/${pid}.html` : ''),
      priceCny: Number.isFinite(price) ? price : null,
      moq: toInt(x.quantityBegin),
      unit: clean(x.unit),
      sold: toInt(x.soldOut) || 0,
      supplier: clean(x.company),
      yxIndex: Number(x.yxIndex) || null,
    };
  }).filter((x) => x.title);
  if (!matches.length) throw new Error(`1688 未找到同款货源（关键词：${keyword}）`);
  const jsonPath = await outPath(cfg, 'sourcing', `sourcing-${item.asin}.json`);
  const mdPath = await outPath(cfg, 'sourcing', `sourcing-${item.asin}.md`);
  const saved = {
    asin: item.asin,
    title: item.title,
    image: item.image || '',
    keyword,
    need: item.need || '',
    doc: item.doc || '',
    generatedAt: new Date().toLocaleString('zh-CN', { hour12: false }),
    matches,
  };
  await fsp.writeFile(jsonPath, JSON.stringify(saved, null, 2), 'utf8');
  const md = [
    `# 1688 同款货源：${item.title}`,
    '',
    item.image ? `![商品图](${item.image})` : '',
    `- ASIN：${item.asin}　关键词：${keyword}`,
    item.need ? `- 所属需求：${item.need}` : '',
    `- 生成时间：${saved.generatedAt}`,
    '',
    ...matches.map((m, i) => [
      `## 货源 ${i + 1}：${m.title}`,
      '',
      m.image ? `![图](${m.image})` : '',
      `- 价格：${m.priceCny != null ? `¥${m.priceCny}` : '—'}　起批量：${m.moq != null ? `${m.moq}${m.unit || ''}` : '—'}　已售：${m.sold}`,
      `- 供应商：${m.supplier || '—'}`,
      m.url ? `- 链接：${m.url}` : '',
      '',
    ].filter(Boolean).join('\n')),
  ].join('\n');
  await fsp.writeFile(mdPath, md, 'utf8');
  pendingCache = { at: 0, value: null, pending: null };
  onProgress({ message: `完成：${matches.length} 款货源` });
  return { file: path.basename(jsonPath), count: matches.length };
}

export async function listSourcingRecords(cfg) {
  const files = listKindFiles(cfg, 'sourcing', (f) => /^sourcing-[A-Z0-9]{10}\.json$/i.test(f));
  const records = [];
  for (const file of files) {
    try {
      const d = JSON.parse(await fsp.readFile(file, 'utf8'));
      records.push({
        file: path.basename(file), asin: d.asin, title: d.title,
        image: d.image || '', keyword: d.keyword,
        need: d.need || '', generatedAt: d.generatedAt,
        matches: Array.isArray(d.matches) ? d.matches : [],
        suppliers: Array.isArray(d.suppliers) ? d.suppliers : [], // 旧版公司列表兼容
      });
    } catch {}
  }
  return records.sort((a, b) => String(b.generatedAt).localeCompare(String(a.generatedAt)));
}

export async function readSourcingReport(cfg, name) {
  const safe = path.basename(String(name || ''));
  if (!/^sourcing-[A-Z0-9]{10}\.md$/i.test(safe)) throw new Error('bad report name');
  const file = findReport(cfg, safe, 'sourcing');
  if (!file) return null;
  return fsp.readFile(file, 'utf8');
}
