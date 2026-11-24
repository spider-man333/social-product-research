// 清理旧数据里残留的 inferredCategory（模型推测的类目名）。
// 现在真实类目写在 amazonCategory，页面读的是它；inferredCategory 只会误导。
import fsp from 'node:fs/promises';
import path from 'node:path';

const dir = 'reports/2026-11/amazon-products';
let files = 0;
let removed = 0;

for (const f of await fsp.readdir(dir)) {
  if (!f.endsWith('.amazon.json')) continue;
  const p = path.join(dir, f);
  const j = JSON.parse(await fsp.readFile(p, 'utf8'));
  let changed = false;
  for (const n of j.needs || []) {
    for (const pr of n.products || []) {
      if ('inferredCategory' in pr) {
        // 只有在已经有真实类目时才删；没有的话留着也无意义，一并删掉
        delete pr.inferredCategory;
        removed++;
        changed = true;
      }
    }
  }
  if (changed) {
    await fsp.writeFile(p, JSON.stringify(j, null, 2), 'utf8');
    files++;
  }
}
console.log(`清理 ${removed} 个 inferredCategory 字段，涉及 ${files} 份文件`);
