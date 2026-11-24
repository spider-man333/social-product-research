// 离线自测（零网络、零密钥）：脚本化假 LLM（按剧本回 tool_calls）+ 假 Arctic Shift，
// 验证 agent 循环跑完七步流程且数字闭环通过。运行：node agent/selftest.mjs
const { mkdtempSync, rmSync, readFileSync, existsSync } = await import('node:fs')
const { tmpdir } = await import('node:os')
const { join } = await import('node:path')
const http = await import('node:http')

let failed = 0
const check = (name, cond, detail = '') => {
  console.log(`${cond ? 'PASS' : 'FAIL'}  ${name}${detail ? `  — ${detail}` : ''}`)
  if (!cond) failed++
}

const tmp = mkdtempSync(join(tmpdir(), 'rr-agent-selftest-'))
process.env.DSH_HOME = tmp

// ── 假 Arctic Shift（reddit.js 在 import 时读 BASE，先起服务器设 env 再动态 import agent）
const mkPost = (id, title, score, nc, ageDays) => ({
  id, title, selftext: `${title} body esp32 wifi battery power`, score, num_comments: nc,
  created_utc: Math.floor(Date.now() / 1000) - ageDays * 86400,
  permalink: `/r/esp32/comments/${id}/x/`, author: `u_${id}`, subreddit: 'esp32', link_flair_text: null,
})
const arctic = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://x')
  const reply = (obj) => { res.writeHead(200, { 'content-type': 'application/json' }); res.end(JSON.stringify(obj)) }
  const q = url.searchParams
  if (url.pathname === '/api/posts/search') {
    if (q.get('before')) return reply({ data: [] })
    const data = []
    const t = [
      'My ESP32 keeps rebooting randomly', 'How do I fix brownout after wifi start?',
      'I built an ESP32 weather station!', 'Finally switched to C6, loving it', 'Random other post',
    ]
    for (let i = 0; i < 100; i++) data.push(mkPost(`p0${String(i).padStart(3, '0')}`, `${t[i % 5]} #${i}`, 100 - i % 50, i % 20, 1 + (i % 5)))
    return reply({ data })
  }
  if (url.pathname === '/api/posts/search/aggregate') return reply({ data: [{ key: 'esp32', count: '731' }] })
  if (url.pathname === '/api/comments/tree') {
    const id = (q.get('link_id') || '').replace('t3_', '')
    const now = Math.floor(Date.now() / 1000)
    return reply({ data: [
      { kind: 't1', data: { id: 'c1', body: "I'd pay $50 for an esp32 that doesn't lose wifi connection", score: 30, author: 'payer', created_utc: now - 86400 } },
      { kind: 't1', data: { id: 'c2', body: '[removed]', score: 10, author: 'gone', created_utc: now - 86400 } },
      { kind: 't1', data: { id: 'c3', body: 'AutoModerator sticky', score: 1, author: 'AutoModerator', created_utc: now - 86400 } },
    ] })
  }
  reply({ error: 'not found' })
})
await new Promise((r) => arctic.listen(0, '127.0.0.1', r))
process.env.REDDIT_API_BASE = `http://127.0.0.1:${arctic.address().port}`

const STUDY = '自测调研'
const call = (message) => ({ id: 'm' + Math.random(), object: 'chat.completion', created: 0, model: 'mock',
  choices: [{ index: 0, message, finish_reason: message.tool_calls?.length ? 'tool_calls' : 'stop' }], usage: {} })

// ── 假 LLM：剧本化 tool_calls。report 轮从真实落盘数据取引用值（verify 要逐字节对上）。
let step = 0
const llm = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://x')
  if (!url.pathname.endsWith('/chat/completions')) { res.writeHead(404); res.end(); return }
  step++
  const tc = (args) => call({ role: 'assistant', content: null, tool_calls: [{ id: 'c' + step, type: 'function', function: { name: 'reddit_research', arguments: JSON.stringify(args) } }] })
  let msg
  if (step === 1) msg = tc({ action: 'create', name: STUDY, question: 'ESP32 用户痛点（自测）', subs: 'esp32', days: 30 })
  else if (step === 2) msg = tc({ action: 'probe', name: STUDY, subs: 'esp32', days: 30 })
  else if (step === 3) msg = tc({ action: 'fetch', name: STUDY })
  else if (step === 4) msg = tc({ action: 'themes', name: STUDY, themes: JSON.stringify({ '电源/电池': 'batter|charg|power', '连接稳定性': 'wifi|disconnect|ethernet' }), scope: 'esp32|wifi|batter|power' })
  else if (step === 5) msg = tc({ action: 'analyze', name: STUDY })
  else if (step === 6) msg = tc({ action: 'comments', name: STUDY, top: 3 })
  else if (step === 7) {
    const post = JSON.parse(readFileSync(join(tmp, 'reddit-research', STUDY, 'data', 'esp32.json'), 'utf8'))[0]
    const day = new Date(post.created_utc * 1000).toISOString().slice(0, 10)
    msg = tc({ action: 'report', name: STUDY, report: `## 调研结论
ESP32 用户最大痛点是电源与连接（样本 100 帖 / 30 天窗口，自测冒烟报告）。

## 关键痛点
1. 连接稳定性 — 代表帖：
**${post.title}**
   r/esp32 · score ${post.score} · ${post.num_comments} 评论 · ${day}
   <https://www.reddit.com/r/esp32/comments/${post.id}/>

## 矛盾与不确定
自测数据，仅验证管线。

## 来源清单
- "My ESP32 keeps rebooting" / "ESP32 随机重启" — r/esp32 [${post.id}] (score:${post.score}, comments:${post.num_comments}, ${day}) — https://www.reddit.com/r/esp32/comments/${post.id}/
` })
  }
  else if (step === 8) msg = tc({ action: 'verify', name: STUDY })
  else msg = call({ role: 'assistant', content: '调研完成：连接稳定性是 ESP32 当前最大痛点（自测冒烟结论）。' })
  res.writeHead(200, { 'content-type': 'application/json' })
  res.end(JSON.stringify(msg))
})
await new Promise((r) => llm.listen(0, '127.0.0.1', r))

// ── 跑 agent（env 已就位，此刻才 import；agent.mjs 的 CLI 入口在 import 时不触发）
const { runAgent } = await import('./agent.mjs')
const logs = []
try {
  const { finalText, rounds, actions } = await runAgent({
    baseUrl: `http://127.0.0.1:${llm.address().port}`,
    apiKey: 'mock-key',
    model: 'mock-model',
    task: '自测：走完七步流程',
    maxRounds: 20,
    log: (m) => logs.push(m),
  })
  check('七步全部执行且按序', actions.join(',') === ['create', 'probe', 'fetch', 'themes', 'analyze', 'comments', 'report', 'verify'].join(','), actions.join(' → '))
  check('收尾轮数正确', rounds === 9, `rounds=${rounds}`)
  check('最终总结非空', typeof finalText === 'string' && finalText.includes('调研完成'), finalText.slice(0, 40))
  const studyDir = join(tmp, 'reddit-research', STUDY)
  check('report.md 已落盘', existsSync(join(studyDir, 'report.md')), '')
  const meta = JSON.parse(readFileSync(join(studyDir, 'project.json'), 'utf8'))
  check('数字闭环通过（verified=pass）', meta.verified === 'pass', `verified=${meta.verified}`)
  const data = JSON.parse(readFileSync(join(studyDir, 'data', 'esp32.json'), 'utf8'))
  check('fetch 落盘 100 帖', data.length === 100, `total=${data.length}`)
  const analysis = readFileSync(join(studyDir, 'analysis.md'), 'utf8')
  check('analysis.md 含评分卡', analysis.includes('痛点评分卡'), '')
  const comments = readFileSync(join(studyDir, 'comments.md'), 'utf8')
  check('comments.md 剔除 [removed]/机器人', !comments.includes('[removed]') && !comments.includes('AutoModerator'), '')
  check('评论有付费意愿引语', comments.includes("I'd pay"), '')
} catch (e) {
  check('runAgent 正常结束', false, e.message)
  console.log('--- agent 日志 ---\n' + logs.join('\n'))
}

arctic.close(); llm.close()
rmSync(tmp, { recursive: true, force: true })
console.log(failed ? `\n${failed} 项失败` : '\n自测全部通过')
process.exit(failed ? 1 : 0)
