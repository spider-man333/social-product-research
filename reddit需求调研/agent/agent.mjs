// Reddit 调研智能体（独立版，不依赖 dsh）：OpenAI 兼容中转 API 的 tool-calling 循环
// + lib/ops.js 工具层。数据落在 $DSH_HOME/reddit-research/<调研名>/（默认 ~/.dsh，与面板共用）。
//
// 用法（PowerShell）：
//   $env:RELAY_BASE_URL = 'https://你的中转站/v1'
//   $env:RELAY_API_KEY  = 'sk-xxx'
//   $env:RELAY_MODEL    = 'deepseek-chat'        # 任何支持 function calling 的模型
//   node agent/agent.mjs "调研一下 r/esp32 最近在抱怨什么"
//   node agent/agent.mjs                        # 无参数 = 交互模式（每行一个任务）
// 可选 env：DSH_HOME（数据根）、RR_STUDIES_ROOT（调研根，优先于 DSH_HOME）、RR_MAX_PAGES。
import { joinUrl, firstLine, argSummary } from './util.mjs'
import { TOOL_NAME, TOOL_DESCRIPTION, TOOL_PARAMETERS, executeRedditResearch } from './tools.mjs'
import { SYSTEM_PROMPT } from './prompt.mjs'

const REQUEST_TIMEOUT_MS = 600000
const TOOL_RESULT_MAX_CHARS = 20000

/** 调一次 chat/completions，返回 assistant message。中转站瞬时错误（5xx/网络抖动）自动重试。 */
async function chat({ baseUrl, apiKey, model, messages, log }) {
  const RETRIES = 3
  const backoff = (i) => new Promise((r) => setTimeout(r, 15000 * (i + 1)))
  let lastErr = null
  for (let attempt = 0; attempt <= RETRIES; attempt++) {
    if (attempt > 0) {
      log(`↺ 请求失败（${lastErr?.message || lastErr}），${attempt}/${RETRIES} 次重试前等待…`)
      await backoff(attempt - 1)
    }
    try {
      const res = await fetch(joinUrl(baseUrl, 'chat/completions'), {
        method: 'POST',
        headers: { 'content-type': 'application/json', authorization: `Bearer ${apiKey}` },
        body: JSON.stringify({
          model,
          messages,
          tools: [{ type: 'function', function: { name: TOOL_NAME, description: TOOL_DESCRIPTION, parameters: TOOL_PARAMETERS } }],
          tool_choice: 'auto',
          stream: false,
        }),
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
      })
      if (!res.ok) {
        const body = (await res.text().catch(() => '')).slice(0, 500)
        if (res.status === 401 || res.status === 403) throw new Error(`中转站拒绝（HTTP ${res.status}）：检查 RELAY_API_KEY。${body}`)
        if (res.status === 404) throw new Error(`中转站 404：RELAY_BASE_URL 通常要以 /v1 结尾（当前 ${baseUrl}）。${body}`)
        if (/tool|function/i.test(body) && res.status === 400) throw new Error(`中转站/模型似乎不支持 function calling（HTTP 400）：换支持工具调用的模型（如 deepseek-chat、gpt-4o）。${body}`)
        const err = new Error(`中转站 HTTP ${res.status}：${body}`)
        err.transient = res.status >= 500
        throw err
      }
      const data = await res.json().catch(() => { throw new Error('中转站返回非 JSON') })
      const msg = data?.choices?.[0]?.message
      if (!msg) throw new Error(`中转站响应缺少 choices[0].message：${JSON.stringify(data).slice(0, 300)}`)
      return msg
    } catch (e) {
      // 401/403/404/不支持工具 = 配置错误，重试无意义；5xx 与网络抖动才重试
      lastErr = e
      const transient = e.transient === true || /fetch failed|timeout|aborted|ECONNRESET|UND_ERR|socket|HTTP 5\d\d/i.test(String(e?.message || e))
      if (!transient || attempt === RETRIES) throw e
    }
  }
  throw lastErr
}

/**
 * 跑一个调研任务到结束（verify 通过后模型给出总结，或轮数耗尽）。
 * @returns { finalText, rounds, actions }
 */
export async function runAgent({ baseUrl, apiKey, model, task, maxRounds = 40, log = () => {} }) {
  const messages = [
    { role: 'system', content: SYSTEM_PROMPT },
    { role: 'user', content: task },
  ]
  const actions = new Set()
  let nudged = false
  for (let round = 1; round <= maxRounds; round++) {
    let msg
    try {
      msg = await chat({ baseUrl, apiKey, model, messages, log })
    } catch (e) {
      throw new Error(`第 ${round} 轮请求失败：${e.message}`)
    }
    const toolCalls = Array.isArray(msg.tool_calls) ? msg.tool_calls : []
    if (!toolCalls.length) {
      const text = typeof msg.content === 'string' ? msg.content : JSON.stringify(msg.content ?? '')
      // 纪律兜底：跑了采集/分析却没 verify 就收尾 → 追一次提醒，让它补 report+verify
      if (!actions.has('verify') && (actions.has('fetch') || actions.has('analyze')) && !nudged) {
        nudged = true
        messages.push({ role: 'assistant', content: text })
        messages.push({ role: 'user', content: '纪律⑤：报告写完必须 verify 数字闭环后才能交付。请补 action="verify"（报告未落盘则先 action="report"），通过后再给出最终总结。' })
        log('↺ 未闭环，已提醒补 verify')
        continue
      }
      return { finalText: text, rounds: round, actions: [...actions] }
    }
    // 回填 assistant 消息：只保留标准字段（reasoning_content 等扩展字段不能回传）
    messages.push({ role: 'assistant', content: msg.content ?? '', tool_calls: toolCalls })
    for (const tc of toolCalls) {
      const fn = tc?.function
      if (fn?.name !== TOOL_NAME) {
        messages.push({ role: 'tool', tool_call_id: tc.id || '', content: `未知工具 ${fn?.name}——只有 ${TOOL_NAME} 可用` })
        continue
      }
      let args
      try { args = JSON.parse(fn.arguments || '{}') } catch (e) {
        messages.push({ role: 'tool', tool_call_id: tc.id || '', content: `arguments 不是合法 JSON：${e.message}` })
        continue
      }
      log(`↻ [round ${round}] ${argSummary(args)}`)
      const r = await executeRedditResearch(args)
      actions.add(args.action)
      log(`${r.ok ? '✓' : '✗'} ${firstLine(r.summary)}`)
      const payload = r.data ? `${r.summary}\n\n${r.data}` : r.summary
      messages.push({ role: 'tool', tool_call_id: tc.id || '', content: payload.slice(0, TOOL_RESULT_MAX_CHARS) })
    }
  }
  throw new Error(`已达最大轮数（${maxRounds}）仍未收尾。可用 --max-rounds 调大，或用 action=read 检查调研进度后重入。`)
}

export { SYSTEM_PROMPT }

// ── CLI（仅直接运行本文件时执行）───────────────────────────────────────────
async function main() {
  const argv = process.argv.slice(2)
  const getFlag = (name) => {
    const i = argv.indexOf(name)
    return i >= 0 && argv[i + 1] ? argv[i + 1] : undefined
  }
  const baseUrl = getFlag('--base-url') || process.env.RELAY_BASE_URL || process.env.OPENAI_BASE_URL || process.env.OPENAI_API_BASE
  const apiKey = getFlag('--api-key') || process.env.RELAY_API_KEY || process.env.OPENAI_API_KEY
  const model = getFlag('--model') || process.env.RELAY_MODEL || process.env.OPENAI_MODEL || process.env.AGENT_MODEL
  const maxRounds = Number(getFlag('--max-rounds')) || 40
  const task = argv.filter((a, i) => !a.startsWith('--') && argv[i - 1] !== '--base-url' && argv[i - 1] !== '--api-key' && argv[i - 1] !== '--model' && argv[i - 1] !== '--max-rounds').join(' ').trim()

  if (!baseUrl || !apiKey || !model) {
    console.error('缺少中转站配置。设置环境变量后再运行：')
    console.error('  $env:RELAY_BASE_URL = "https://中转站/v1"   # OpenAI 兼容根路径')
    console.error('  $env:RELAY_API_KEY  = "sk-xxx"')
    console.error('  $env:RELAY_MODEL    = "deepseek-chat"      # 需支持 function calling')
    console.error('或用 --base-url / --api-key / --model 传入。')
    process.exit(1)
  }

  console.error(`[agent] model=${model}  base=${baseUrl}`)
  console.error(`[agent] 数据目录：${process.env.RR_STUDIES_ROOT || joinHome('reddit-research')}（可用 DSH_HOME / RR_STUDIES_ROOT 改）`)

  if (task) {
    const { finalText, rounds, actions } = await runAgent({ baseUrl, apiKey, model, task, maxRounds, log: console.error })
    console.log('\n──────── 调研结论 ────────')
    console.log(finalText)
    console.error(`\n[agent] 完成：${rounds} 轮，actions: ${actions.join(' → ') || '无'}`)
    return
  }

  // 交互模式：每行一个任务，exit/quit 退出
  const readline = await import('node:readline/promises')
  const rl = readline.createInterface({ input: process.stdin, output: process.stdout })
  console.error('[agent] 交互模式：输入调研任务（如 调研一下 r/esp32 最近在抱怨什么），exit 退出。')
  for (;;) {
    const line = (await rl.question('调研> ')).trim()
    if (!line) continue
    if (line === 'exit' || line === 'quit') break
    try {
      const { finalText } = await runAgent({ baseUrl, apiKey, model, task: line, maxRounds, log: console.error })
      console.log('\n──────── 调研结论 ────────')
      console.log(finalText)
      console.log()
    } catch (e) {
      console.error(`[agent] 任务失败：${e.message}`)
    }
  }
  rl.close()
}

import { homedir } from 'node:os'
import { join } from 'node:path'
const joinHome = (p) => join(process.env.DSH_HOME || join(homedir(), '.dsh'), p)

const isMain = process.argv[1] && import.meta.url === new URL(`file:///${String(process.argv[1]).replace(/\\/g, '/')}`).href
if (isMain) main().catch((e) => { console.error(`[agent] ${e.message}`); process.exit(1) })
