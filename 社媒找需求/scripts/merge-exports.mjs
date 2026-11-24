// CLI: merge this run's extension exports (or all recent ones) into one doc.
//   node scripts/merge-exports.mjs                  # merge all reddit-export-*.md
//   node scripts/merge-exports.mjs a.md b.md        # merge only these files
import fs from 'node:fs/promises';
import path from 'node:path';
import { loadConfig } from '../src/config.mjs';
import { mergeExports } from '../src/plugin.mjs';

const cfg = loadConfig();
const dir = path.join(process.env.USERPROFILE || '', 'Downloads');

let files = process.argv.slice(2).filter((a) => /\.md$/i.test(a));
if (!files.length) {
  files = (await fs.readdir(dir).catch(() => []))
    .filter((f) => /^reddit-export-\d{4}-\d{2}-\d{2}-\d{4}\.md$/.test(f))
    .sort();
}

if (!files.length) { console.error('没有找到可合并的 reddit-export-*.md'); process.exit(1); }

const merged = await mergeExports(cfg, files);
console.log(`合并 ${merged.mergedFiles} 个文件，${merged.posts} 个帖子（去重 ${merged.duplicates}）`);
console.log(`-> reports/${merged.name}`);
process.exit(0);
