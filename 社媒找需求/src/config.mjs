import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

const DEFAULTS = {
  port: 9222,
  profileDir: '%LOCALAPPDATA%\\ChromeCDPProfile',
  chromePath: 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  profileName: 'Profile 1',
  sourceUrl: 'https://www.reddit.com/',
  maxPosts: 40,
  openPostDelayMin: 2500,
  openPostDelayMax: 5500,
  reportChunkSize: 20,
  webPort: 8787,
  reportDir: 'reports',
  stateFile: 'state/collected.json',
  host: '0.0.0.0',
  mode: 'count',
  countMode: { count: 40 },
  dateMode: {
    dateStart: '',
    dateEnd: '',
    start: '09:00',
    end: '18:00',
    countPerRun: 40,
  },
  pipeline: {
    mode: 'count',
    enabled: false,
    count: 20,
    dateStart: '',
    dateEnd: '',
    start: '09:00',
    end: '18:00',
    maxPostsPerRound: 20,
  },
  // 需求验证（Reddit 调研智能体）的时间窗
  demand: { days: 90 },
  // 「家居选品」项目根目录：市场区数据库、深挖/评论/关键词等缓存都直接共用它。
  homeDir: '../家居选品',
};

export function expandVars(p) {
  return p.replace(/%([^%]+)%/g, (_, name) =>
    process.env[name] ?? process.env[`${name.toUpperCase()}`] ?? '');
}

export function loadConfig(overrides = {}) {
  const file = path.join(ROOT, 'config.json');
  let raw = {};
  if (fs.existsSync(file)) {
    try {
      raw = JSON.parse((fs.readFileSync(file, 'utf8') || '').replace(/^﻿/, ''));
    } catch (e) {
      // a broken config must be visible, not silently replaced by defaults
      throw new Error(`config.json 解析失败：${e.message}。请检查该文件是否为合法 JSON。`);
    }
  }
  const cfg = { ...DEFAULTS, ...raw, ...overrides };
  cfg.profileDir = path.resolve(expandVars(cfg.profileDir));
  cfg.reportDir = path.resolve(ROOT, cfg.reportDir);
  cfg.stateFile = path.resolve(ROOT, cfg.stateFile);
  cfg.homeDir = path.resolve(ROOT, cfg.homeDir || DEFAULTS.homeDir);
  cfg.baseUrl = `http://127.0.0.1:${cfg.port}`;
  return cfg;
}

export async function ensureDirs(cfg) {
  await fsp.mkdir(cfg.reportDir, { recursive: true });
  await fsp.mkdir(path.dirname(cfg.stateFile), { recursive: true });
}

// Persist the user-editable mode blocks back into config.json.
export async function saveModes(cfg) {
  const file = path.join(ROOT, 'config.json');
  let raw = {};
  if (fs.existsSync(file)) {
    try { raw = JSON.parse((fs.readFileSync(file, 'utf8') || '').replace(/^﻿/, '')); } catch { raw = {}; }
  }
  raw.mode = cfg.mode;
  raw.countMode = cfg.countMode;
  raw.dateMode = cfg.dateMode;
  if (cfg.pipeline) raw.pipeline = cfg.pipeline;
  if (cfg.demand) raw.demand = cfg.demand;
  // atomic write: a crash mid-write must not truncate the user's config
  const tmp = `${file}.tmp`;
  await fsp.writeFile(tmp, JSON.stringify(raw, null, 2) + '\n', 'utf8');
  await fsp.rename(tmp, file);
}

export function log(...args) {
  const ts = new Date().toLocaleString('zh-CN', { hour12: false });
  console.log(`[${ts}]`, ...args);
}
