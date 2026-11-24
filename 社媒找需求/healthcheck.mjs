// 健康检查 + 自动修复。定时任务跑起来后循环调用。
import { execSync } from 'node:child_process';

const BASE = 'http://127.0.0.1:8787';
const results = [];
let fixed = null;

async function get(path, ms = 20000) {
  const r = await fetch(BASE + path, { signal: AbortSignal.timeout(ms) });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

// 1) 服务是否活着
let alive = false;
try {
  await get('/api/status', 8000);
  alive = true;
} catch {}

if (!alive) {
  results.push('❌ 服务无响应，尝试重启');
  try {
    execSync('powershell -NoProfile -Command "Start-ScheduledTask -TaskName RedditCollectorPanel"', { timeout: 60000 });
    await new Promise((r) => setTimeout(r, 15000));
    await get('/api/status', 10000);
    results.push('✅ 重启成功');
    fixed = 'restart';
  } catch (e) {
    results.push('❌ 重启失败：' + String(e.message || e).slice(0, 120));
  }
}

if (!alive && !fixed) {
  console.log(JSON.stringify({ ok: false, results }, null, 1));
  process.exit(1);
}

// 2) 各阶段状态
try {
  const [ps, cs, as, prs, ams] = await Promise.all([
    get('/api/pipeline/status'), get('/api/convert/status'),
    get('/api/ai/status'), get('/api/product/status'), get('/api/amazon/status'),
  ]);
  const active = Object.keys(ps.stagesActive || {});
  results.push(`运行中: ${active.length ? active.join(',') : '（空闲）'}`);

  // AI 阶段报错检查
  for (const [name, s] of [['转化', cs], ['分析', as], ['推品', prs], ['选品', ams]]) {
    if (s.phase === 'error' && s.lastError) {
      results.push(`⚠ ${name} 错误：${String(s.lastError).slice(0, 100)}`);
    }
  }
} catch (e) {
  results.push('⚠ 状态查询失败：' + String(e.message || e).slice(0, 80));
}

// 3) 积压情况
try {
  const [conv, pool, pendingProd] = await Promise.all([
    get('/api/convert/docs'), get('/api/ai/pool'), get('/api/product/pending'),
  ]);
  const convFresh = (conv.docs || []).filter((d) => d.fresh > 0).length;
  results.push(`积压: 待转化 ${convFresh} | 待分析 ${pool.docs?.length || 0} | 待推品 ${pendingProd.pending?.length || 0}`);
} catch {}

// 4) 市场区服务
try {
  const mh = await get('/api/market/health', 8000);
  results.push(`市场区服务: ${mh.ok ? '✅' : '❌ 未启动'}`);
} catch {
  results.push('市场区服务: ❌ 查询失败');
}

// 5) 模型可用性（轻量测试）
try {
  const t = await fetch(BASE + '/api/ai/test', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: '{}',
    signal: AbortSignal.timeout(120000),
  });
  const j = await t.json();
  results.push(`模型: ${j.ok ? '✅ ' + (j.reply || '') : '❌ ' + (j.error || '')}`);
  if (j.model2) results.push(`副模型 ${j.model2}: ${j.model2Ok ? '✅' : '❌'}`);
} catch (e) {
  results.push('模型测试超时或失败：' + String(e.message || e).slice(0, 80));
}

console.log(JSON.stringify({ ts: new Date().toLocaleString('zh-CN', { hour12: false }), results }, null, 1));
process.exit(0);
