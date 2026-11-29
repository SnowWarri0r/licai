// 分时图上的标注: 问答组件标记里的文字 → 结构化标注。
//
// 写法(多条用 ; 或 ；分隔, 每条以类型字开头; 「｜」(全角竖线)后面是补充说明, 显示在第二行):
//   线 27.10 当日最高,观察突破后回踩                 水平价位线
//   区 26.19-26.48 13:01-13:30 午后上攻前的整理区       价格带(时段可省, 省了横贯全天)
//   点 13:13 26.18 涨停观察｜炸板才考虑卖出              观察点(琥珀)
//   卖 09:32 24.60 早盘破均价线｜防御减仓               复盘卖点(红, 自动编号 S1 S2…)
//   买 09:46 24.10 企稳接回                           复盘买回点(绿, 自动编号 B1 B2…)
//   题 12月2日底仓做T复盘                              图的标题
// 点/卖/买 的价格可省(省了取该分钟的价)。解析不了的条目直接跳过, 不影响其余标注与底图。

const NUM = String.raw`(\d+(?:\.\d+)?)`
const TIME = String.raw`(\d{1,2}:\d{2})`
const SEP = String.raw`\s*[-~～–—至]\s*`

const LINE_RE = new RegExp(String.raw`^线\s*${NUM}\s*(.*)$`)
const ZONE_RE = new RegExp(String.raw`^区\s*${NUM}${SEP}${NUM}(?:\s+${TIME}${SEP}${TIME})?\s*(.*)$`)
const POINT_RE = new RegExp(String.raw`^([点卖买])\s*${TIME}(?:\s+${NUM})?\s*(.*)$`)
const TITLE_RE = /^题\s*(.+)$/

const label = (s) => String(s || '').replace(/^[\s,，、:：]+/, '').trim()
const hhmm = (t) => t.padStart(5, '0')
const ROLE = { 点: 'watch', 卖: 'sell', 买: 'buy' }

export function parseMarks(text) {
  const out = []
  for (const raw of String(text || '').split(/[;；]/)) {
    const s = raw.trim()
    if (!s) continue
    let m
    if ((m = s.match(ZONE_RE))) {
      const a = parseFloat(m[1]), b = parseFloat(m[2])
      out.push({ type: 'zone', lo: Math.min(a, b), hi: Math.max(a, b),
        from: m[3] ? hhmm(m[3]) : null, to: m[4] ? hhmm(m[4]) : null, label: label(m[5]) })
    } else if ((m = s.match(LINE_RE))) {
      out.push({ type: 'line', price: parseFloat(m[1]), label: label(m[2]) })
    } else if ((m = s.match(POINT_RE))) {
      const [title, sub = ''] = label(m[4]).split('｜').map(x => x.trim())
      out.push({ type: 'point', role: ROLE[m[1]], time: hhmm(m[2]), price: m[3] ? parseFloat(m[3]) : null, label: title, sub })
    } else if ((m = s.match(TITLE_RE))) {
      out.push({ type: 'title', label: m[1].trim() })
    }
  }
  // 卖点、买回点按时间先后编号
  for (const [role, pre] of [['sell', 'S'], ['buy', 'B']]) {
    out.filter(k => k.type === 'point' && k.role === role).sort((a, b) => a.time.localeCompare(b.time))
      .forEach((k, i) => { k.tag = `${pre}${i + 1}` })
  }
  // 观察点用圈号 ① ② …
  out.filter(k => k.type === 'point' && k.role === 'watch').sort((a, b) => a.time.localeCompare(b.time))
    .forEach((k, i) => { k.tag = String.fromCharCode(0x2460 + Math.min(i, 19)) })
  return out
}

// 组件标记里 | 后的某一段是不是标注(以 线/区/点 开头)
export const looksLikeMarks = (s) => /^\s*([线区点卖买]\s*\d|题\s*\S)/.test(String(s || ''))

// 标注涉及的价格范围: 让纵轴把它们都纳入, 价位线在当天高低之外时也看得见
export function marksPriceRange(marks) {
  const ps = []
  for (const k of marks || []) {
    if (k.type === 'line' && k.price > 0) ps.push(k.price)
    if (k.type === 'zone') ps.push(k.lo, k.hi)
    if (k.type === 'point' && k.price > 0) ps.push(k.price)
  }
  return ps.length ? { min: Math.min(...ps), max: Math.max(...ps) } : null
}

// 竖向错开说明框, 避免叠在一起: 按 y 排序后保证相邻至少 gap 像素
export function spreadY(items, gap = 24, minY = 0, maxY = Infinity) {
  const sorted = [...items].sort((a, b) => a.y - b.y)
  let prev = -Infinity
  for (const it of sorted) {
    it.y = Math.max(it.y, prev + gap, minY)
    prev = it.y
  }
  // 超出底部时整体往上推
  const over = sorted.length ? sorted[sorted.length - 1].y - maxY : 0
  if (over > 0) for (const it of sorted) it.y -= over
  return sorted
}

// 说明框摆放: 在若干候选位置里挑「压到价格线的点最少、与已摆好的框重叠最少、不出界」的那个。
//   path: [{x,y}] 价格线的像素点; placed: 已摆好的框 [{x,y,w,h}]; bounds: {w,h}
export function pickSpot(cands, w, h, path, placed, bounds) {
  let best = null, bestScore = Infinity
  for (const c of cands) {
    const r = { x: c.x, y: c.y, w, h }
    let score = c.cost || 0
    if (r.x < 0 || r.y < 0 || r.x + w > bounds.w || r.y + h > bounds.h) score += 1e6
    for (const p of path) if (p.x >= r.x - 2 && p.x <= r.x + w + 2 && p.y >= r.y - 2 && p.y <= r.y + h + 2) score += 10
    for (const o of placed) {
      const ox = Math.max(0, Math.min(r.x + w, o.x + o.w) - Math.max(r.x, o.x))
      const oy = Math.max(0, Math.min(r.y + h, o.y + o.h) - Math.max(r.y, o.y))
      score += ox * oy
    }
    if (score < bestScore) { bestScore = score; best = r }
  }
  return best
}
