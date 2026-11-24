// One-off: backfill Chinese translations for existing amazon results.
// Translates the original comments and the search keywords; no re-search.
import fs from 'node:fs/promises';
import path from 'node:path';
import { loadConfig } from '../src/config.mjs';
import { loadAiConfig, chat } from '../src/ai.mjs';
import { amazonDir } from '../src/amazon-pick.mjs';

const cfg = loadConfig();
const ai = await loadAiConfig(cfg);
if (!ai.baseUrl || !ai.model) throw new Error('未配置模型');

const dir = amazonDir(cfg);
const files = (await fs.readdir(dir)).filter((f) => f.endsWith('.amazon.json'));
const quotes = new Set();
const keywords = new Set();

const parsed = [];
for (const f of files) {
  const j = JSON.parse(await fs.readFile(path.join(dir, f), 'utf8'));
  parsed.push({ f, j });
  for (const n of j.needs || []) {
    for (const q of n.quotes || []) if (q.text && !q.zh) quotes.add(q.text);
    for (const p of n.products || []) if (p.keyword && !p.keywordZh) keywords.add(p.keyword);
  }
}

console.log(`待翻译：${quotes.size} 条评论、${keywords.size} 个关键词`);
if (!quotes.size && !keywords.size) { console.log('无需翻译'); process.exit(0); }

const prompt = `把下面的英文翻译成简体中文。要求：
- 评论是 Reddit 用户的原话，要保留口语感和语气，不要润色成书面语
- 关键词是亚马逊搜索词，译成产品品类的常用中文说法
- 保持原意，不要添加解释
- 严格输出 JSON，不要 markdown 代码块，不要任何多余文字

输出格式：
{"quotes":{"英文原文":"中文翻译"},"keywords":{"英文关键词":"中文翻译"}}

待翻译：
${JSON.stringify({ quotes: [...quotes], keywords: [...keywords] }, null, 2)}`;

const { content } = await chat(ai, [
  { role: 'system', content: '你是翻译，只输出合法 JSON。' },
  { role: 'user', content: prompt },
]);

const s = content.trim().replace(/^```(?:json)?\s*/, '').replace(/```\s*$/, '');
const a = s.indexOf('{'); const b = s.lastIndexOf('}');
const map = JSON.parse(s.slice(a, b + 1));
const qMap = map.quotes || {};
const kMap = map.keywords || {};
console.log(`模型返回：${Object.keys(qMap).length} 条评论、${Object.keys(kMap).length} 个关键词`);

let updated = 0;
for (const { f, j } of parsed) {
  let changed = false;
  for (const n of j.needs || []) {
    for (const q of n.quotes || []) {
      if (!q.zh && qMap[q.text]) { q.zh = qMap[q.text]; changed = true; }
    }
    for (const p of n.products || []) {
      if (!p.keywordZh && kMap[p.keyword]) { p.keywordZh = kMap[p.keyword]; changed = true; }
    }
  }
  if (changed) {
    await fs.writeFile(path.join(dir, f), JSON.stringify(j, null, 2), 'utf8');
    updated++;
  }
}
console.log(`已更新 ${updated} 个结果文件`);

// show a couple of samples
for (const { j } of parsed.slice(0, 2)) {
  const n = (j.needs || []).find((x) => (x.quotes || []).some((q) => q.zh));
  if (n) {
    console.log('\n' + n.need.slice(0, 30));
    for (const q of n.quotes.filter((x) => x.zh).slice(0, 2)) console.log('  EN:', q.text.slice(0, 60), '\n  ZH:', q.zh);
  }
}
