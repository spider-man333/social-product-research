// State persistence.
//
// Two things matter at volume:
//  1. Writing the whole state on every collected post is O(n) per post — at
//     100k posts that is ~400ms of stringify per write. We batch instead.
//  2. One file per month keeps every read/write bounded (a month caps at a few
//     thousand posts), so parse cost never grows with total history.
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';

const DIR = (cfg) => path.dirname(cfg.stateFile);
const monthKey = (d = new Date()) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;

const shardPath = (cfg, month) => path.join(DIR(cfg), `collected-${month}.json`);
const indexPath = (cfg) => path.join(DIR(cfg), 'collected-index.json');

function readJson(file, fallback) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8').replace(/^﻿/, '')); }
  catch { return fallback; }
}

async function atomicWrite(file, data) {
  await fsp.mkdir(path.dirname(file), { recursive: true });
  const tmp = `${file}.tmp`;
  await fsp.writeFile(tmp, JSON.stringify(data, null, 2), 'utf8');
  await fsp.rename(tmp, file);
}

// One-time move of the legacy single file into monthly shards.
export async function migrateLegacyState(cfg) {
  const legacy = cfg.stateFile;
  if (!fs.existsSync(legacy)) return { migrated: false };
  const data = readJson(legacy, null);
  if (!data || !data.seen) return { migrated: false };

  const byMonth = new Map();
  for (const [id, rec] of Object.entries(data.seen)) {
    const at = rec.collectedAt || rec.firstSeen || '';
    const m = /^(\d{4})\/(\d{1,2})/.exec(at);
    const key = m ? `${m[1]}-${String(Number(m[2])).padStart(2, '0')}` : monthKey();
    if (!byMonth.has(key)) byMonth.set(key, { seen: {}, runs: [], documents: [] });
    byMonth.get(key).seen[id] = rec;
  }
  // documents (the 20-item chunks) belong with the newest shard: they are the
  // running "current chunk" rather than historical records
  const newest = [...byMonth.keys()].sort().at(-1) || monthKey();
  if (!byMonth.has(newest)) byMonth.set(newest, { seen: {}, runs: [], documents: [] });
  byMonth.get(newest).documents = data.documents || [];

  if (data.runs?.length) {
    const key = monthKey();
    if (!byMonth.has(key)) byMonth.set(key, { seen: {}, runs: [], documents: [] });
    byMonth.get(key).runs = data.runs;
  }

  for (const [month, shard] of byMonth) {
    const existing = readJson(shardPath(cfg, month), { seen: {}, runs: [], documents: [] });
    await atomicWrite(shardPath(cfg, month), {
      seen: { ...existing.seen, ...shard.seen },
      runs: [...(shard.runs || []), ...(existing.runs || [])].slice(0, 200),
      documents: (shard.documents?.length ? shard.documents : existing.documents) || [],
    });
  }
  await atomicWrite(indexPath(cfg), { months: [...byMonth.keys()].sort(), migratedAt: new Date().toISOString() });
  await fsp.rename(legacy, `${legacy}.migrated`);
  return { migrated: true, months: [...byMonth.keys()], count: Object.keys(data.seen).length };
}

export function listMonths(cfg) {
  const idx = readJson(indexPath(cfg), null);
  if (idx?.months?.length) return idx.months;
  try {
    return fs.readdirSync(DIR(cfg))
      .map((f) => /^collected-(\d{4}-\d{2})\.json$/.exec(f)?.[1])
      .filter(Boolean).sort();
  } catch { return []; }
}

// Load a single month (or all months when `month` is omitted).
export function loadState(cfg, month = null) {
  const months = month ? [month] : listMonths(cfg);
  const seen = {};
  const runs = [];
  let documents = [];
  // newest first so the first shard with documents wins (the "open" chunk
  // lives in the most recent month)
  for (const m of [...months].sort().reverse()) {
    const shard = readJson(shardPath(cfg, m), { seen: {}, runs: [], documents: [] });
    Object.assign(seen, shard.seen || {});
    runs.push(...(shard.runs || []));
    if (!documents.length && shard.documents?.length) documents = shard.documents;
  }
  runs.sort((a, b) => String(b.startedAt || '').localeCompare(String(a.startedAt || '')));
  return { seen, runs: runs.slice(0, 200), documents };
}

// Write only the months present in `state` — callers own the sharding.
export async function saveState(cfg, state, month = monthKey()) {
  await atomicWrite(shardPath(cfg, month), state);
}

export async function appendRun(cfg, run) {
  const month = monthKey();
  const shard = readJson(shardPath(cfg, month), { seen: {}, runs: [], documents: [] });
  shard.runs = [run, ...(shard.runs || [])].slice(0, 200);
  await atomicWrite(shardPath(cfg, month), shard);
}

// Buffered writer: collects records and flushes on size or time, so a long
// collection run does not rewrite the state file per post.
export function createBufferedSaver(cfg, { everyN = 20, everyMs = 120000 } = {}) {
  const month = monthKey();
  let pending = null;
  let count = 0;
  let last = Date.now();
  let flushing = null;

  const doFlush = async () => {
    if (!pending) return;
    const snapshot = pending;
    pending = null;
    count = 0;
    last = Date.now();
    await saveState(cfg, snapshot, month);
  };

  return {
    push(state) {
      pending = state;
      count++;
      if (count >= everyN || Date.now() - last >= everyMs) {
        flushing = (flushing || Promise.resolve()).then(doFlush);
      }
    },
    async flush() {
      flushing = (flushing || Promise.resolve()).then(doFlush);
      await flushing;
    },
    get month() { return month; },
  };
}

export { monthKey, shardPath };
