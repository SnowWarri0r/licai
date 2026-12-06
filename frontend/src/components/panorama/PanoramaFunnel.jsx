import { useMemo, useRef, useState, useEffect } from 'react'

// 选股漏斗: 四列节点(范围 / 扫描 / 选择 / 计划), 节点高度与流向带宽度都按只数。
// 点节点 → 上层列出这一格的票; 选中一只票 → 只高亮它走过的那条路。
const COLS = ['范围', '扫描', '选择', '计划']
const COLOR = {
  雷区标记: 'var(--color-bear)', 主线内: 'var(--color-bull)', 非主线: 'var(--color-text-muted)',
  激进: 'var(--color-bear)', 低吸: 'var(--color-bull)', 波段: 'var(--color-info)',
  待选: 'var(--color-accent)', 已建计划: 'var(--color-bull)', 未建计划: 'var(--color-warn)',
}
const H = 300, NODE_W = 12, GAP = 8, TOP = 22
// 标签宽度估算(11.5px 字号: 中文约一个字号宽, 数字与字母约 0.6 个): 流出的带子从标签右边起画, 不穿过文字
const textW = (t) => [...String(t)].reduce((w, ch) => w + (ch.charCodeAt(0) < 256 ? 6.9 : 11.5), 0)

export default function PanoramaFunnel({ nodes, links, stocks, selectedNode, selectedCode, onNode }) {
  // 宽度跟容器走、按 1:1 像素画: 占满整行时不会把字号和节点跟着等比放大
  const boxRef = useRef(null)
  const [W, setW] = useState(760)
  useEffect(() => {
    const el = boxRef.current
    if (!el) return
    const ro = new ResizeObserver(([e]) => setW(Math.max(560, Math.round(e.contentRect.width))))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  const layout = useMemo(() => {
    const byCol = COLS.map(c => nodes.filter(n => n.col === c).sort((a, b) => b.count - a.count))
    const maxTotal = Math.max(1, ...byCol.map(ns => ns.reduce((s, n) => s + n.count, 0)))
    const maxGaps = Math.max(...byCol.map(ns => ns.length - 1), 0)
    const k = (H - TOP - 4 - maxGaps * GAP) / maxTotal
    const pos = {}
    byCol.forEach((ns, ci) => {
      const x = 8 + ci * ((W - 8 - 170) / (COLS.length - 1))
      let y = TOP
      ns.forEach(n => {
        const h = Math.max(3, n.count * k)
        pos[n.id] = { x, y, h, out: y, in: y, n, lw: textW(`${n.name} ${n.count}`) }
        y += h + GAP
      })
    })
    // 流向带: 按目标/来源节点的纵向顺序依次占位, 避免交叉过多
    const sorted = [...links].sort((a, b) => (pos[a.to]?.y ?? 0) - (pos[b.to]?.y ?? 0))
    const bands = sorted.map(l => {
      const s = pos[l.from], t = pos[l.to]
      if (!s || !t) return null
      const w = Math.max(1, l.count * k)
      const y0 = s.out; s.out += w
      const y1 = t.in; t.in += w
      return { ...l, x0: s.x + NODE_W + 5 + s.lw + 6, x1: t.x, y0, y1, w }
    }).filter(Boolean)
    return { pos, bands, byCol }
  }, [nodes, links, W])

  const path = selectedCode ? (stocks[selectedCode]?.path || []) : null
  const onPath = (id) => {
    if (!path) return true
    const [c, name] = id.split(':')
    return path[COLS.indexOf(c)] === name
  }
  const nodeColor = (n) => COLOR[n.name] || 'var(--color-accent)'

  return (
    <div className="rounded-lg border border-border bg-surface-2/30 px-2 pt-1 pb-2 overflow-x-auto">
      <div ref={boxRef} className="w-full" />
      <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} className="block select-none" role="img" aria-label="选股漏斗">
        {COLS.map((c, i) => (
          <text key={c} x={8 + i * ((W - 8 - 170) / (COLS.length - 1))} y={13} fontSize="11" fill="var(--color-text-muted)">{c}</text>
        ))}
        {!layout.byCol[3].length && (
          <text x={8 + 3 * ((W - 8 - 170) / (COLS.length - 1))} y={TOP + 12} fontSize="11" fill="var(--color-text-muted)">放进三条道的票才进这一列</text>
        )}
        {layout.bands.map((b, i) => {
          const hot = onPath(b.from) && onPath(b.to)
          const mx = (b.x0 + b.x1) / 2
          const d = `M${b.x0},${b.y0} C${mx},${b.y0} ${mx},${b.y1} ${b.x1},${b.y1}`
            + ` L${b.x1},${b.y1 + b.w} C${mx},${b.y1 + b.w} ${mx},${b.y0 + b.w} ${b.x0},${b.y0 + b.w} Z`
          return <path key={i} d={d} fill={nodeColor(layout.pos[b.to].n)}
            opacity={path ? (hot ? 0.55 : 0.06) : 0.22}><title>{`${b.from} → ${b.to}：${b.count} 只`}</title></path>
        })}
        {Object.entries(layout.pos).map(([id, p]) => {
          const sel = id === selectedNode
          const dim = path && !onPath(id)
          return (
            <g key={id} onClick={() => onNode(id)} className="cursor-pointer" opacity={dim ? 0.35 : 1}>
              <rect x={p.x} y={p.y} width={NODE_W} height={p.h} rx="2" fill={nodeColor(p.n)}
                stroke={sel ? 'var(--color-text-bright)' : 'none'} strokeWidth="1.5" />
              <rect x={p.x + NODE_W} y={p.y - 2} width={168} height={Math.max(p.h + 4, 16)} fill="transparent" />
              <text x={p.x + NODE_W + 5} y={p.y + Math.min(p.h / 2, 9) + 4} fontSize="11.5"
                fill={sel ? 'var(--color-text-bright)' : 'var(--color-text)'}
                stroke="var(--color-surface)" strokeWidth="3" paintOrder="stroke" strokeLinejoin="round">
                {p.n.name} <tspan fill="var(--color-text-muted)">{p.n.count}</tspan>
              </text>
            </g>
          )
        })}
      </svg>
      <div className="text-[11px] text-text-muted px-1">点节点看这一格的票，点票看它的流转路径和原因；一只票有多个来源时，按 连板 → 首板 → 反复板 → 成交额 → 自选 → 清单 的顺序归到一个来源。</div>
    </div>
  )
}
