import fs from 'node:fs';
import path from 'node:path';

const dir = 'reports/product-guess';
for (const f of fs.readdirSync(dir).filter((x) => x.endsWith('.products.md'))) {
  const t = fs.readFileSync(path.join(dir, f), 'utf8');
  const stat = (t.match(/【统计】[^\n]*/) || ['?'])[0];
  const kws = [...t.matchAll(/```[\w-]*\n([\s\S]*?)```/g)]
    .flatMap((m) => m[1].split('\n').map((l) => l.trim()))
    .filter((k) => k && !k.includes(' '));
  console.log(f.name.slice(0, 52).padEnd(54), stat.replace('【统计】', '').padEnd(26), 'kw:', kws.length);
}
