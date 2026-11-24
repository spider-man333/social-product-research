// Archive legacy flat files into their month folder.
// Files whose name carries a date (YYYY-MM-DD) go to that month; the rest go
// to the month derived from their mtime.
import fs from 'node:fs/promises';
import path from 'node:path';
import { loadConfig } from '../src/config.mjs';

const cfg = loadConfig();
const MONTH_RE = /^\d{4}-\d{2}$/;

const monthOf = (name, st) => {
  const m = /(\d{4})-(\d{2})-\d{2}/.exec(name);
  if (m) return `${m[1]}-${m[2]}`;
  const d = st.mtime;
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
};

const KINDS = ['ai-analysis', 'product-guess', 'amazon-products'];
let moved = 0;

// flat files directly under reports/
for (const f of await fs.readdir(cfg.reportDir)) {
  if (MONTH_RE.test(f)) continue;
  const p = path.join(cfg.reportDir, f);
  const st = await fs.stat(p);
  if (!st.isFile()) continue;
  if (f === 'combined-urls.txt') continue; // keep the index at the root
  const dest = path.join(cfg.reportDir, monthOf(f, st), f);
  await fs.mkdir(path.dirname(dest), { recursive: true });
  if (!(await fs.stat(dest).catch(() => null))) {
    await fs.rename(p, dest);
    moved++;
  }
}

// legacy kind folders: reports/ai-analysis/** -> reports/<month>/ai-analysis/**
for (const kind of KINDS) {
  const dir = path.join(cfg.reportDir, kind);
  if (!(await fs.stat(dir).catch(() => null))) continue;
  for (const f of await fs.readdir(dir)) {
    const p = path.join(dir, f);
    const st = await fs.stat(p);
    if (!st.isFile()) continue;
    const dest = path.join(cfg.reportDir, monthOf(f, st), kind, f);
    await fs.mkdir(path.dirname(dest), { recursive: true });
    if (!(await fs.stat(dest).catch(() => null))) {
      await fs.rename(p, dest);
      moved++;
    }
  }
  const left = await fs.readdir(dir);
  if (!left.length) await fs.rmdir(dir).catch(() => {});
}

console.log(`归档了 ${moved} 个文件`);
for (const d of await fs.readdir(cfg.reportDir)) {
  if (!MONTH_RE.test(d)) continue;
  const n = (await fs.readdir(path.join(cfg.reportDir, d), { recursive: true })).length;
  console.log(`  ${d}: ${n} 项`);
}
