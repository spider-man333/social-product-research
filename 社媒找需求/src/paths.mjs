// Report paths.
//
// Everything produced for a run goes under reports/<YYYY-MM>/, so no single
// directory ever accumulates tens of thousands of files. Readers take a name
// (or a month + name) and fall back to the legacy flat layout, so old outputs
// keep working without a migration step.
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';

const MONTH_RE = /^\d{4}-\d{2}$/;

export const currentMonth = (d = new Date()) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;

// reports/<month>/<kinds...>
export function monthDir(cfg, month = currentMonth()) {
  return path.join(cfg.reportDir, month);
}

export function kindDir(cfg, kind, month = currentMonth()) {
  return path.join(cfg.reportDir, month, kind);
}

// A write target: always in the current month's folder.
export async function outPath(cfg, kind, name, month = currentMonth()) {
  const dir = kind ? kindDir(cfg, kind, month) : monthDir(cfg, month);
  await fsp.mkdir(dir, { recursive: true });
  return path.join(dir, name);
}

// Resolve an existing file by name: try current month, then every month, then
// the legacy flat location (and legacy/<kind>).
export function findReport(cfg, name, kind = '') {
  const safe = path.basename(name);
  const candidates = [];
  if (kind) {
    candidates.push(path.join(cfg.reportDir, kind, safe));       // legacy flat
    for (const m of listReportMonths(cfg)) candidates.push(path.join(cfg.reportDir, m, kind, safe));
  } else {
    candidates.push(path.join(cfg.reportDir, safe));             // legacy flat
    for (const m of listReportMonths(cfg)) candidates.push(path.join(cfg.reportDir, m, safe));
  }
  return candidates.find((p) => fs.existsSync(p)) || null;
}

export function listReportMonths(cfg) {
  try {
    return fs.readdirSync(cfg.reportDir, { withFileTypes: true })
      .filter((e) => e.isDirectory() && MONTH_RE.test(e.name))
      .map((e) => e.name)
      .sort().reverse();
  } catch { return []; }
}

// List files of a kind across all months (newest month first), plus the legacy
// flat directory. Returns absolute paths.
export function listKindFiles(cfg, kind, filter = () => true) {
  const out = [];
  const legacyDir = path.join(cfg.reportDir, kind);
  if (fs.existsSync(legacyDir)) {
    for (const f of fs.readdirSync(legacyDir)) {
      if (filter(f)) out.push(path.join(legacyDir, f));
    }
  }
  for (const m of listReportMonths(cfg)) {
    const d = path.join(cfg.reportDir, m, kind);
    if (!fs.existsSync(d)) continue;
    for (const f of fs.readdirSync(d)) {
      if (filter(f)) out.push(path.join(d, f));
    }
  }
  return out;
}

// For files that live directly under reports/ (combined threads, all-posts).
export function listRootFiles(cfg, filter = () => true) {
  const out = [];
  for (const f of fs.readdirSync(cfg.reportDir).filter((x) => !MONTH_RE.test(x))) {
    const p = path.join(cfg.reportDir, f);
    if (fs.statSync(p).isFile() && filter(f)) out.push(p);
  }
  for (const m of listReportMonths(cfg)) {
    const d = path.join(cfg.reportDir, m);
    for (const f of fs.readdirSync(d)) {
      const p = path.join(d, f);
      if (fs.statSync(p).isFile() && filter(f)) out.push(p);
    }
  }
  return out;
}
