// 数字闭环校验器（verify_citations.py 移植 + 两查扩展）：
// 帖级三查：引用帖 ID 是否在数据集、score/comments/日期是否一致。
// 评论级查：来源清单的评论引语是否逐字存在于 comments.json（permalink 末段 = 评论 ID）。
// 评分卡查：报告痛点条目的主题名/命中数/评分必须逐字对上 analysis.json 评分卡（防自创主题拼数字）。
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { basename, dirname, join as joinPath } from 'node:path'
import { dayOf } from './analyze.js'

const LINK_RX = /https?:\/\/(?:www\.)?reddit\.com\/r\/[^/\s]+\/comments\/([A-Za-z0-9]+)(?:\/[^/\s]*)?\/?/g
const CLAIM_RX = /score\s*[:：]?\s*(\d+)\s*[,，/·\s]+comments\s*[:：]?\s*(\d+)/gi
const FMT2_RX = /score\s+(\d+)\s*·\s*(\d+)\s*评论/gi
const DATE_RX = /(\d{4}-\d{2}-\d{2})/g
const BRACKET_ID_RX = /\[([A-Za-z0-9]{6,10})\](?!\()/g
// 评论级 permalink（无歧义短式 /comments/<pid>/_/<cid>）
const COMMENT_SHORT_RX = /https?:\/\/(?:www\.)?reddit\.com\/(?:r\/[^/\s]+\/)?comments\/([A-Za-z0-9]+)\/_\/([A-Za-z0-9]{5,})/g
// 评论级 permalink（深链式 /comments/<pid>/<slug>/<cid>）——只在带引语的行上检查；
// 三段路径结构本身已排除"帖链接+slug"（两段）的误判
const COMMENT_DEEP_RX = /https?:\/\/(?:www\.)?reddit\.com\/(?:r\/[^/\s]+\/)?comments\/([A-Za-z0-9]+)\/[^/\s]+\/([A-Za-z0-9]{5,})/g
const QUOTE_RX = /"([^"\n]{20,})"/g

const normText = (s) => String(s || '').toLowerCase()
  .replace(/[’‘]/g, "'").replace(/[“”]/g, '"')
  .replace(/\s+/g, ' ').trim()

export function loadPostsSameAs(dataDir) {
  const posts = []
  const seen = new Set()
  const patterns = []
  try {
    if (statSync(dataDir).isDirectory()) {
      patterns.push(...readdirSync(dataDir).filter((f) => /\.json$/i.test(f)).sort().map((f) => joinPath(dataDir, f)))
      patterns.push(...readdirSync(dataDir).filter((f) => /\.jsonl$/i.test(f)).sort().map((f) => joinPath(dataDir, f)))
    } else patterns.push(String(dataDir))
  } catch { /* 空 */ }
  for (const f of patterns) {
    if (/\.meta$/.test(f)) continue
    let cut = null
    const metaFile = joinPath(dirname(f), basename(f).replace(/\.jsonl?$/i, '') + '.meta')
    try {
      if (existsSync(metaFile)) cut = Number(JSON.parse(readFileSync(metaFile, 'utf8')).cutoff) || null
    } catch { /* ignore */ }
    let items = null
    try {
      if (/\.jsonl$/i.test(f)) {
        items = []
        for (const line of readFileSync(f, 'utf8').split('\n')) {
          const s = line.trim()
          if (!s) continue
          try { items.push(JSON.parse(s)) } catch { /* ignore */ }
        }
      } else {
        const d = JSON.parse(readFileSync(f, 'utf8'))
        if (Array.isArray(d)) items = d
      }
    } catch { continue }
    if (!items) continue
    for (const p of items) {
      if (!p || typeof p !== 'object' || !p.id || seen.has(p.id)) continue
      if (cut !== null && (p.created_utc || 0) < cut) continue
      seen.add(p.id)
      posts.push(p)
    }
  }
  return posts
}

/** 评论引语校验：引语必须逐字出自 comments.json 中的原评论。 */
function checkCommentQuotes(reportText, comments) {
  COMMENT_SHORT_RX.lastIndex = 0
  COMMENT_DEEP_RX.lastIndex = 0
  const problems = []
  const seen = new Set()
  for (const line of reportText.split('\n')) {
    const hasQuotes = QUOTE_RX.test(line)
    QUOTE_RX.lastIndex = 0
    const hits = [
      ...[...line.matchAll(COMMENT_SHORT_RX)].map((m) => m[2]),
      ...(hasQuotes ? [...line.matchAll(COMMENT_DEEP_RX)].map((m) => m[2]) : []),
    ]
    if (!hits.length) continue
    const quotes = hasQuotes ? [...line.matchAll(QUOTE_RX)].map((m) => normText(m[1])) : []
    for (const cid of hits) {
      if (seen.has(cid)) continue
      seen.add(cid)
      if (!comments) continue // 调用方决定 warning
      const c = comments.get(cid)
      if (!c) {
        problems.push(`✗ 评论 ${cid} 不在评论集中（comments 未覆盖该帖，或 ID 编造/抄错）`)
        continue
      }
      if (!quotes.length) continue
      const body = normText(c.body)
      const ok = quotes.some((q) => q.length >= 20 && (body.includes(q) || (q.length >= 40 && body.includes(q.slice(0, 40)))))
      if (!ok) problems.push(`✗ 评论 ${cid} 的引语与原文不符——引语必须逐字引用，禁止改写拼凑`)
    }
  }
  return problems
}

/** 评分卡一致性：报告痛点条目的主题名/命中数/评分必须对上 analysis.json。 */
function checkScorecard(reportText, scorecard) {
  if (!Array.isArray(scorecard) || !scorecard.length) return []
  const problems = []
  for (const raw of reportText.split('\n')) {
    if (!/命中\s*\d+\s*帖/.test(raw)) continue
    if (/^#{1,6}\s/.test(raw)) continue
    const m = raw.match(/命中\s*(\d+)\s*帖/)
    const sm = raw.match(/评分\s*[:：]?\s*(\d+)/)
    let seg = (raw.split(/——|—|--/)[0] || '').replace(/\*\*/g, '').replace(/^\s*\d+\s*[.、)）]\s*/, '').trim()
    const base = seg.replace(/[（(][^）)]*[）)]\s*$/, '').trim()
    const pm = seg.match(/[（(]([^）)]+)[）)]\s*$/)
    const cands = [...new Set([base, pm ? pm[1].trim() : '', seg].filter((s) => s && s.length >= 2))]
    const row = scorecard.find((r) => cands.some((c) => c === r.theme
      || (c.includes(r.theme) && r.theme.length >= 2)
      || (r.theme.includes(c) && c.length >= 2)
      || (c.split('/')[0] === r.theme.split('/')[0] && c.split('/')[0].length >= 2)))
    if (!row) {
      problems.push(`✗ 报告痛点条目「${base}」不在评分卡中（评分卡共 ${scorecard.length} 主题）——条目必须逐字取自评分卡，禁止自创主题拼数字`)
      continue
    }
    const n = Number(m[1])
    if (row.n !== n) problems.push(`✗ 主题「${row.theme}」命中数不符: 报告=${n} 评分卡=${row.n}`)
    if (sm) {
      const score = Number(sm[1])
      if (row.score !== score) problems.push(`✗ 主题「${row.theme}」评分不符: 报告=${score} 评分卡=${row.score}`)
    }
  }
  return problems
}

/**
 * 校验报告 markdown vs 数据目录。
 * @param opts { scoreTol=0, commentsFile?, analysisFile? }
 * @returns { ok, checked, dataset, problems[], warnings[] }
 */
export function verifyCitations(reportText, dataDir, { scoreTol = 0, commentsFile = null, analysisFile = null } = {}) {
  const posts = loadPostsSameAs(dataDir)
  if (!posts.length) throw new Error(`数据目录没有可用数据: ${dataDir}`)
  const byId = new Map(posts.map((p) => [p.id, p]))
  const problems = []
  const warnings = []
  const checked = new Set()

  // 评论数据：存在才查引语；报告引了评论而数据缺失 → warning（纪律上 comments 先于 report，一般不该缺）
  let comments = null
  if (commentsFile && existsSync(commentsFile)) {
    try {
      const d = JSON.parse(readFileSync(commentsFile, 'utf8'))
      comments = Array.isArray(d) ? new Map(d.filter((c) => c?.id).map((c) => [c.id, c])) : null
    } catch { comments = null }
  }
  let scorecard = null
  if (analysisFile && existsSync(analysisFile)) {
    try { scorecard = JSON.parse(readFileSync(analysisFile, 'utf8'))?.scorecard || null } catch { scorecard = null }
  }

  let pendingClaim = null // analyze fmt 风格：score 行在链接上一行
  let pendingDate = null
  for (const line of reportText.split('\n')) {
    const links = [...line.matchAll(LINK_RX)]
    const claims = [...line.matchAll(CLAIM_RX), ...line.matchAll(FMT2_RX)].sort((a, b) => a.index - b.index)
    const dates = [...line.matchAll(DATE_RX)]

    if (!links.length) {
      pendingClaim = claims.length ? [Number(claims[claims.length - 1][1]), Number(claims[claims.length - 1][2])] : null
      pendingDate = dates.length ? dates[dates.length - 1][1] : null
      continue
    }
    const n = claims.length ? Math.min(links.length, claims.length) : 0
    links.forEach((m, i) => {
      const pid = m[1]
      checked.add(pid)
      const p = byId.get(pid)
      if (!p) {
        problems.push(`✗ 帖 ${pid} 不在数据集中（疑似编造引用或数据目录给错）`)
        problems.push(`    行: ${line.trim().slice(0, 120)}`)
        return
      }
      let claim = null
      if (i < n) claim = [Number(claims[i][1]), Number(claims[i][2])]
      else if (!claims.length && pendingClaim && i === 0) claim = pendingClaim
      if (claim) {
        const [cs, cc] = claim
        if (p.score !== null && p.score !== undefined && Math.abs(cs - p.score) > scoreTol) {
          problems.push(`✗ 帖 ${pid} score 不符: 报告=${cs} 数据=${p.score}`)
        }
        if (p.num_comments !== null && p.num_comments !== undefined && cc !== p.num_comments) {
          problems.push(`✗ 帖 ${pid} comments 不符: 报告=${cc} 数据=${p.num_comments}`)
        }
      }
      const dm = i < dates.length ? dates[i][1] : (i === 0 && !dates.length ? pendingDate : null)
      if (dm && p.created_utc && dm !== dayOf(p.created_utc)) {
        problems.push(`✗ 帖 ${pid} 日期不符: 报告=${dm} 数据=${dayOf(p.created_utc)}`)
      }
    })
    pendingClaim = null
    pendingDate = null
  }

  // 强制格式里的 [帖ID]（防只写 ID 不写链接漏检）
  for (const m of reportText.matchAll(BRACKET_ID_RX)) {
    const pid = m[1]
    if (checked.has(pid)) continue
    if (!/^[a-z0-9]{6,10}$/.test(pid)) continue
    checked.add(pid)
    if (!byId.has(pid)) problems.push(`✗ 引用 [${pid}] 不在数据集中（疑似编造或 ID 抄错）`)
  }

  // 评论引语查 + 评分卡查
  problems.push(...checkCommentQuotes(reportText, comments))
  if (/命中\s*\d+\s*帖/.test(reportText)) {
    if (scorecard) problems.push(...checkScorecard(reportText, scorecard))
    else warnings.push('报告含「命中 N 帖」条目但无 analysis.json——评分卡一致性未校验')
  }
  COMMENT_SHORT_RX.lastIndex = 0
  COMMENT_DEEP_RX.lastIndex = 0
  QUOTE_RX.lastIndex = 0
  const citesComments = COMMENT_SHORT_RX.test(reportText) || (COMMENT_DEEP_RX.test(reportText) && QUOTE_RX.test(reportText))
  COMMENT_SHORT_RX.lastIndex = 0
  COMMENT_DEEP_RX.lastIndex = 0
  if (citesComments && !comments) warnings.push('报告含评论级引用但无 comments.json——评论引语未校验')

  return { ok: problems.length === 0, checked: checked.size, dataset: posts.length, problems, warnings }
}
