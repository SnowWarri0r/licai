// 分时图上的「关键价位」标注: 问答组件标记里的文字 → 结构化标注。
//
// 写法(多条用 ; 或 ；分隔, 每条以类型字开头):
//   线 27.10 当日最高,观察突破后回踩          水平价位线
//   区 26.34-26.45 11:30-13:20 午后上攻前的观察区   价格带(可选时间段; 不写时段则横贯全天)
//   点 15:00 26.67 收盘,次日强弱参照          某一时刻的点(价格可省, 省了取该分钟的价)
// 说明文字可空。解析不了的条目直接跳过, 不影响其余标注与底图。

const NUM = String.raw`(\d+(?:\.\d+)?)`
const TIME = String.raw`(\d{1,2}:\d{2})`
const SEP = String.raw`\s*[-~～–—至]\s*`

const LINE_RE = new RegExp(String.raw`^线\s*${NUM}\s*(.*)$`)
const ZONE_RE = new RegExp(String.raw`^区\s*${NUM}${SEP}${NUM}(?:\s+${TIME}${SEP}${TIME})?\s*(.*)$`)
const POINT_RE = new RegExp(String.raw`^点\s*${TIME}(?:\s+${NUM})?\s*(.*)$`)

const label = (s) => String(s || '').replace(/^[\s,，、:：]+/, '').trim()
const hhmm = (t) => t.padStart(5, '0')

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
      out.push({ type: 'point', time: hhmm(m[1]), price: m[2] ? parseFloat(m[2]) : null, label: label(m[3]) })
    }
  }
  return out
}

// 组件标记里 | 后的某一段是不是标注(以 线/区/点 开头)
export const looksLikeMarks = (s) => /^\s*[线区点]\s*\d/.test(String(s || ''))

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
