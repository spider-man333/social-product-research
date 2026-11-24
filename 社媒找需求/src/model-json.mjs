// 从模型回复里抠出 JSON。中转站和各类模型经常返回：
// - ```json 围栏
// - 前后说明文字
// - 未转义的换行/制表符/引号
// - 尾逗号
// 这里统一兜住，尽量把能用的部分救回来。

export function extractJson(text) {
  let cleaned = String(text || '').trim();
  if (cleaned.startsWith('```')) {
    cleaned = cleaned.includes('\n') ? cleaned.split('\n').slice(1).join('\n') : cleaned;
    if (cleaned.trimEnd().endsWith('```')) cleaned = cleaned.trimEnd().slice(0, -3);
    cleaned = cleaned.trim();
    if (cleaned.toLowerCase().startsWith('json')) cleaned = cleaned.slice(4).trimStart();
  }
  const start = cleaned.indexOf('{');
  const end = cleaned.lastIndexOf('}');
  const body = start >= 0 && end > start ? cleaned.slice(start, end + 1) : cleaned;

  // 1) 直接解析
  try { return JSON.parse(body); } catch {}
  // 2) 去尾逗号
  const noTrailing = body.replace(/,\s*([}\]])/g, '$1');
  try { return JSON.parse(noTrailing); } catch {}
  // 3) 字符串里的裸控制字符转义后再解析
  const escaped = body.replace(/("(?:[^"\\]|\\.)*")/g, (m) =>
    m.replace(/\n/g, '\\n').replace(/\r/g, '\\r').replace(/\t/g, '\\t'));
  try { return JSON.parse(escaped.replace(/,\s*([}\]])/g, '$1')); } catch {}

  if (start < 0 || end <= start) {
    throw new Error(`模型返回的不是 JSON：${String(text).slice(0, 200)}`);
  }
  throw new Error(`模型返回的 JSON 无法解析：${body.slice(0, 200)}`);
}

// 进一步兜底：主体解析失败时，按顶层键把能救的数组元素/标量逐个抠出来。
// 典型场景是「gaps 里有 1 个对象写坏了」，其余 6 条完好——不该整块丢掉。
export function salvageTopLevel(text, keys = []) {
  const out = {};
  for (const key of keys) {
    const arrRe = new RegExp(`"${key}"\\s*:\\s*\\[([\\s\\S]*?)\\]`, 'i');
    const arr = arrRe.exec(text);
    if (arr) {
      const items = [];
      const objRe = /\{(?:[^{}]|\{[^{}]*\})*\}/g;
      let m;
      while ((m = objRe.exec(arr[1]))) {
        try { items.push(JSON.parse(m[0].replace(/,\s*([}\]])/g, '$1'))); } catch {}
      }
      if (items.length) { out[key] = items; continue; }
      const strItems = [...arr[1].matchAll(/"((?:[^"\\]|\\.)*)"/g)].map((x) => x[1]);
      if (strItems.length) { out[key] = strItems; continue; }
    }
    const strRe = new RegExp(`"${key}"\\s*:\\s*"((?:[^"\\\\]|\\\\.)*)"`, 'i');
    const s = strRe.exec(text);
    if (s) out[key] = s[1].replace(/\\n/g, '\n').replace(/\\"/g, '"');
  }
  return out;
}
