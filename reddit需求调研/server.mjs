// Reddit 调研台 · 集成本地服务：面板（调研库/报告/海外动态）+ 调研对话（中转站模型驱动的智能体）。
//   node server.mjs [port]                       默认 5188
// 模型配置（环境变量）：RELAY_BASE_URL（OpenAI 兼容根路径，通常 /v1 结尾）、RELAY_API_KEY、RELAY_MODEL。
// 数据目录：$DSH_HOME/reddit-research/（默认 ~/.dsh/reddit-research；可用 RR_STUDIES_ROOT 覆盖）。
import { createServer } from 'node:http'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { registerApi } from './lib/api.js'
import { runAgent } from './agent/agent.mjs'

const port = Number(process.argv[2]) || 5188

// ── 面板数据面（lib/api.js：调研 CRUD + 直调 + lab 静态文件）
const routes = {}
const fakeCtx = { get: () => undefined, webServer: { register: (r) => { routes[r.path] = r.handler } } }
registerApi(fakeCtx, { config: {} })

const dataRoot = () => process.env.RR_STUDIES_ROOT || join(process.env.DSH_HOME || join(homedir(), '.dsh'), 'reddit-research')
const relayConfig = () => ({
  baseUrl: process.env.RELAY_BASE_URL || process.env.OPENAI_BASE_URL || process.env.OPENAI_API_BASE || '',
  apiKey: process.env.RELAY_API_KEY || process.env.OPENAI_API_KEY || '',
  model: process.env.RELAY_MODEL || process.env.OPENAI_MODEL || process.env.AGENT_MODEL || '',
})

// ── 智能体：同时只跑一个任务（Arctic Shift 限速友好）
let running = false

function readJsonBody(req, max = 64 * 1024) {
  return new Promise((resolve, reject) => {
    if (req.method !== 'POST') return reject(Object.assign(new Error('method'), { status: 405 }))
    if (!/^application\/json\b/.test(req.headers['content-type'] || '')) return reject(Object.assign(new Error('type'), { status: 415 }))
    let size = 0
    const chunks = []
    req.on('data', (c) => { size += c.length; if (size > max) req.destroy(); else chunks.push(c) })
    req.on('end', () => { try { resolve(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}')) } catch (e) { reject(Object.assign(e, { status: 400 })) } })
    req.on('error', reject)
  })
}

const json = (res, statusCode, value) => {
  res.writeHead(statusCode, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' })
  res.end(JSON.stringify(value))
}

const server = createServer(async (req, res) => {
  const url = new URL(req.url, 'http://x')
  // agent 端点同时接受根路径与 /reddit-research 前缀（面板 api() 助手带前缀，页面内直连 fetch 不带）
  const agentPath = url.pathname.startsWith('/reddit-research/api/agent/')
    ? url.pathname.slice('/reddit-research'.length)
    : url.pathname

  if (url.pathname === '/' && req.method === 'GET') {
    res.writeHead(302, { location: '/reddit-research/' })
    return res.end()
  }

  if (agentPath === '/api/agent/status' && req.method === 'GET') {
    const cfg = relayConfig()
    return json(res, 200, {
      configured: Boolean(cfg.baseUrl && cfg.apiKey && cfg.model),
      model: cfg.model || null,
      baseUrl: cfg.baseUrl || null,
      running,
      dataRoot: dataRoot(),
    })
  }

  if (agentPath === '/api/agent/run' && req.method === 'POST') {
    let body
    try { body = await readJsonBody(req) } catch (e) { return json(res, e.status || 400, { error: e.status === 415 ? 'content-type 须为 application/json' : '请求体不合法' }) }
    const task = String(body.task || '').trim()
    if (!task) return json(res, 400, { error: 'task 不能为空' })
    const cfg = relayConfig()
    if (!cfg.baseUrl || !cfg.apiKey || !cfg.model) {
      return json(res, 400, { error: '中转站未配置：先设置环境变量 RELAY_BASE_URL / RELAY_API_KEY / RELAY_MODEL 再启动本服务' })
    }
    if (running) return json(res, 409, { error: '已有调研任务在跑——等它结束再发（同一时间只跑一个，Arctic Shift 限速友好）' })

    running = true
    res.writeHead(200, {
      'content-type': 'text/event-stream; charset=utf-8',
      'cache-control': 'no-store',
      'connection': 'keep-alive',
      'x-accel-buffering': 'no',
    })
    const send = (obj) => { try { res.write(`data: ${JSON.stringify(obj)}\n\n`) } catch { /* 客户端断开 */ } }
    let closed = false
    res.on('close', () => { closed = true })
    const t0 = Date.now()
    send({ type: 'start', task })
    try {
      const { finalText, rounds, actions } = await runAgent({
        baseUrl: cfg.baseUrl, apiKey: cfg.apiKey, model: cfg.model, task, maxRounds: 60,
        log: (text) => {
          if (closed) throw new Error('客户端已断开——任务已停止（数据已落盘，可稍后在调研库查看）')
          send({ type: 'log', text, at: Date.now() - t0 })
        },
      })
      send({ type: 'final', text: finalText, rounds, actions, at: Date.now() - t0 })
    } catch (e) {
      send({ type: 'error', message: e?.message || String(e), at: Date.now() - t0 })
    } finally {
      running = false
      send({ type: 'done' })
      res.end()
    }
    return
  }

  if (url.pathname.startsWith('/reddit-research')) {
    try {
      await routes['/reddit-research'](req, res)
    } catch (e) {
      json(res, 500, { error: e.message })
    }
    return
  }

  json(res, 404, { error: 'not found' })
})

server.listen(port, () => {
  const cfg = relayConfig()
  console.log(`[server] http://127.0.0.1:${port}/reddit-research/`)
  console.log(`[server] 调研对话：面板左侧「调研对话」，模型 ${cfg.model || '（未配置——设 RELAY_BASE_URL / RELAY_API_KEY / RELAY_MODEL）'}`)
  console.log(`[server] 数据目录：${dataRoot()}`)
})
