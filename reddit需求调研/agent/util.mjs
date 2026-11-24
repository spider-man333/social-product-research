export const joinUrl = (base, path) => String(base || '').replace(/\/+$/, '') + '/' + path

export const firstLine = (s) => String(s || '').split('\n')[0]

export const argSummary = (args) => {
  const a = args || {}
  const bits = [a.action]
  if (a.name) bits.push(`name="${a.name}"`)
  if (a.subs) bits.push(`subs=${String(a.subs).slice(0, 40)}`)
  if (a.days) bits.push(`days=${a.days}`)
  if (a.what) bits.push(`what=${a.what}`)
  if (a.themes) bits.push(`themes(${(a.themes.length / 1024).toFixed(1)}KB)`)
  if (a.report) bits.push(`report(${(a.report.length / 1024).toFixed(1)}KB)`)
  return bits.join(' ')
}
