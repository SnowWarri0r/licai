import { useEffect, useRef, useState, useCallback } from 'react'
import { createChart, LineSeries, HistogramSeries, LineStyle, CrosshairMode, createSeriesMarkers } from 'lightweight-charts'
import { ACQUIRE, BUY_COLOR, SELL_COLOR, UP, DOWN, colorPct, fmtHand, fmtPct, fmtVal } from './shared'
import { US_TZ, bjToEtTime, usTodayDate } from '../../helpers'
import { marksPriceRange, pickSpot } from './minuteMarks'

// ---------------------------------------------------------------------------
// 分时图 (lightweight-charts) — 价格线 + 均价线 + 昨收基准 + 量柱(红买绿卖) + 买卖点
// ---------------------------------------------------------------------------
// 用图表库画, 所以自带**滚轮缩放 / 拖动平移 / 十字光标**, 与 K线(ProKline)同一套手感。
//
// 时间轴用**序号(ordinal)**而非真实时间戳: lightweight-charts 本就是按数据点等距排布
// (跟 K线按交易日等距、自动并拢非交易日一样), 序号 → 真实 HH:MM 由 tickMarkFormatter
// 查表还原。这样两件事顺带解决: ①逐笔精绘里同一分钟有多笔, 真实时间戳会重复(库不允许),
// 序号天然唯一; ②午休(11:30-13:00)无数据段自动并拢不留白。
// Y 轴范围库自适应可见区间(缩放到某段自动贴合该段高低) —— 正是"闪电图"要的铺满效果。

// 量柱红买绿卖(带透明度, 别盖过价格线)
const volColor = (up) => (up ? 'rgba(207,92,92,0.55)' : 'rgba(95,168,108,0.55)')

// 关键价位标注的配色: 价位线红、观察区蓝、关键点琥珀(与买卖点的绿/红区分开)
const MARK_LINE = '#e06666', MARK_ZONE = '#5b8def', MARK_POINT = '#e8a33d'
// 点的角色: 观察(琥珀) / 复盘卖点(红) / 复盘买回点(绿)
const ROLE_COLOR = { watch: MARK_POINT, sell: '#ef5b5b', buy: '#3fbf7f' }

export function MinuteChart({ points, prevClose, actions = [], day, height = 410,
                             session = 'cn', volUnit = '手', tickMode = false,  // eslint-disable-line no-unused-vars
                             tz = null,      // 'America/New_York': 轴是美东时间, 成交时刻(北京时间)要先换算再对点
                             marks = [] }) { // 关键价位标注(minuteMarks.parseMarks 的结果): 价位线 / 观察区 / 关键点
  const wrapRef = useRef(null)
  const prevCloseRef = useRef(0)   // 纵轴始终包含昨收: 一字板也能看出离昨收多远
  const chartRef = useRef(null)
  const priceRef = useRef(null)
  const avgRef = useRef(null)
  const volRef = useRef(null)
  const prevLineRef = useRef(null)
  const markersRef = useRef(null)
  const rowsRef = useRef([])                 // 每个序号对应的 {time, price, avg, vol} —— 十字光标查它
  const actionsRef = useRef(actions)
  const dayRef = useRef(day)
  const tzRef = useRef(tz)
  const [legend, setLegend] = useState(null)
  const marksRef = useRef(marks)
  const markLinesRef = useRef([])
  const [overlay, setOverlay] = useState(null)   // 标注的像素位置(随缩放/拖动/尺寸变化重算)
  const [focus, setFocus] = useState(null)       // 鼠标停在哪个点(图上小标签或下方列表行): 只给它弹完整说明

  // 买卖点: 同一分钟同方向合成一个标记(B×3), 落到该分钟第一个序号上。从 ref 读, 可被
  // 数据 effect(画完线后)与流水 effect(actions 变了)各自调用, 不重拉数据。
  const drawMarkers = useCallback(() => {
    const price = priceRef.current
    const rows = rowsRef.current
    if (!price || !rows.length) return
    const norm = s => String(s || '').replace(/\D/g, '').slice(0, 8)
    const isUs = tzRef.current === US_TZ
    const now = new Date()
    const today = isUs ? norm(usTodayDate())
      : `${now.getFullYear()}${String(now.getMonth() + 1).padStart(2, '0')}${String(now.getDate()).padStart(2, '0')}`
    const matchDay = norm(dayRef.current) || today
    // 分钟(HH:MM) → 该分钟第一个序号
    const minIdx = new Map()
    rows.forEach((r, i) => { const m = r.time.slice(0, 5); if (!minIdx.has(m)) minIdx.set(m, i) })
    const byKey = new Map()
    for (const a of (actionsRef.current || [])) {
      if (norm(a.trade_date) !== matchDay || !a.at_time) continue
      // at_time 是北京时间; 美股轴是美东(trade_date 也是美东交易日), 按 Intl 换算(夏令时自动对)。港股与北京同时区
      const t = isUs ? bjToEtTime(String(a.trade_date).slice(0, 10), String(a.at_time)) : a.at_time
      if (!t) continue
      const m = String(t).slice(0, 5)
      const idx = minIdx.has(m) ? minIdx.get(m) : null
      if (idx == null) continue
      const isBuy = ACQUIRE.has(a.action_type)
      const k = `${isBuy ? 'B' : 'S'}@${idx}`
      const g = byKey.get(k)
      if (g) g.n++
      else byKey.set(k, { idx, isBuy, n: 1 })
    }
    // 买卖点: 圆点落在成交那一刻的价格线上(inBar+circle), 带 B/S 与笔数(B2/S3);
    // 旧 arrowUp/Down 只是柱子上下的箭头, 丢了"点在成交价上"这层信息。
    const markers = [...byKey.values()].map(g => ({
      time: g.idx,
      position: 'inBar',
      color: g.isBuy ? BUY_COLOR : SELL_COLOR,
      shape: 'circle',
      text: (g.isBuy ? 'B' : 'S') + (g.n > 1 ? String(g.n) : ''),
    }))
    markers.sort((x, y) => x.time - y.time)
    if (!markersRef.current) markersRef.current = createSeriesMarkers(price, markers)
    else markersRef.current.setMarkers(markers)
  }, [])

  // 标注覆盖层: 把价位/时刻换成像素。价位线画成图表自带的 price line(跟着纵轴走),
  // 说明框、观察区色带、关键点说明用 HTML 叠在图上, 缩放/拖动/尺寸变化时重算位置。
  const layoutMarks = useCallback(() => {
    const chart = chartRef.current, price = priceRef.current
    const rows = rowsRef.current, ms = marksRef.current || []
    if (!chart || !price || !rows.length || !ms.length) { setOverlay(null); return }
    const ts = chart.timeScale()
    const minIdx = new Map()
    rows.forEach((r, i) => { const m = r.time.slice(0, 5); if (!minIdx.has(m)) minIdx.set(m, i) })
    const idxOf = (t, fromEnd) => {
      if (minIdx.has(t)) return minIdx.get(t)
      // 时刻不在分钟表里(午休、写了 11:31): 取最近的分钟
      let best = null, bd = Infinity
      const tm = (s) => { const [h, m] = s.split(':').map(Number); return h * 60 + m }
      for (const [k, i] of minIdx) { const d = Math.abs(tm(k) - tm(t)); if (d < bd || (d === bd && fromEnd)) { bd = d; best = i } }
      return best
    }
    const width = wrapRef.current?.clientWidth || 0
    const plotRight = width - (chart.priceScale('right').width() || 0)
    const plotBottom = (wrapRef.current?.clientHeight || 0) * 0.72   // 量柱区之上
    const lines = [], zones = [], points = []
    for (const k of ms) {
      if (k.type === 'line') {
        const y = price.priceToCoordinate(k.price)
        if (y != null && k.label) lines.push({ y, text: `${k.price} ${k.label}` })
      } else if (k.type === 'zone') {
        const y1 = price.priceToCoordinate(k.hi), y2 = price.priceToCoordinate(k.lo)
        if (y1 == null || y2 == null) continue
        const i1 = k.from ? idxOf(k.from, false) : 0, i2 = k.to ? idxOf(k.to, true) : rows.length - 1
        let x1 = ts.logicalToCoordinate(i1), x2 = ts.logicalToCoordinate(i2)
        if (x1 == null || x2 == null) continue
        x1 = Math.max(0, x1); x2 = Math.min(plotRight, x2)
        zones.push({ x1, x2, y1: Math.min(y1, y2), y2: Math.max(y1, y2) + 1,
          text: k.label ? `${k.lo}–${k.hi} ${k.label}` : '' })
      } else if (k.type === 'point') {
        const i = idxOf(k.time, false)
        if (i == null) continue
        const p = k.price > 0 ? k.price : rows[i].price
        const x = ts.logicalToCoordinate(i), y = price.priceToCoordinate(p)
        if (x == null || y == null) continue
        // 两行说明: 编号+标题 / 时刻 约价 ｜ 补充
        const head = [k.tag, k.label].filter(Boolean).join(' ')
        const sub = `${k.time} 约${+p.toFixed(3)}${k.sub ? ' ｜ ' + k.sub : ''}`
        points.push({ x, y, color: ROLE_COLOR[k.role] || MARK_POINT, tag: k.tag || '', head, sub, text: head || sub })
      }
    }
    // 说明框: 用实际字宽算尺寸, 在候选位置里挑压线最少、互不重叠的
    const ctx = (layoutMarks.cv ||= document.createElement('canvas')).getContext('2d')
    ctx.font = '500 11px ui-sans-serif, system-ui, -apple-system, sans-serif'
    const W = (t) => Math.ceil(ctx.measureText(t).width) + 14, H = 20
    const W2 = (head, sub) => {           // 两行框: 标题 12px 粗体, 第二行 11px
      ctx.font = '600 12px ui-sans-serif, system-ui, -apple-system, sans-serif'
      const a = head ? ctx.measureText(head).width : 0
      ctx.font = '500 11px ui-sans-serif, system-ui, -apple-system, sans-serif'
      return Math.ceil(Math.max(a, ctx.measureText(sub).width)) + 16
    }
    const bounds = { w: plotRight, h: plotBottom }
    const path = []
    rows.forEach((r, i) => { const x = ts.logicalToCoordinate(i), y = price.priceToCoordinate(r.price); if (x != null && y != null) path.push({ x, y }) })
    // 折线段之间按 3px 插点, 框压在两点之间的线段上也算压线
    const dense = []
    for (let i = 0; i < path.length; i++) {
      dense.push(path[i])
      const n = path[i + 1]
      if (!n) break
      const steps = Math.floor(Math.hypot(n.x - path[i].x, n.y - path[i].y) / 3)
      for (let k = 1; k < steps; k++) dense.push({ x: path[i].x + (n.x - path[i].x) * k / steps, y: path[i].y + (n.y - path[i].y) * k / steps })
    }
    path.length = 0; path.push(...dense)
    // 先占住所有关键点的圆点, 说明框别盖住它们
    const placed = points.map(p => ({ x: p.x - 8, y: p.y - 8, w: 16, h: 16 }))
    placed.push({ x: 0, y: 0, w: 300, h: 20 })   // 左上角的图例/悬浮读数行
    // 图上每个点只挂一个贴着圆圈的小编号标签; 完整说明默认不画, 鼠标停留时才弹出
    ctx.font = '700 11px ui-sans-serif, system-ui, -apple-system, sans-serif'
    for (const p of points) {
      const w = Math.ceil(ctx.measureText(p.tag || '•').width) + 10, h = 16, g = 9
      p.pill = pickSpot([
        { x: p.x + g, y: p.y - h - 2 }, { x: p.x - w - g, y: p.y - h - 2 }, { x: p.x + g, y: p.y + 2 }, { x: p.x - w - g, y: p.y + 2 },
        { x: p.x - w / 2, y: p.y - h - g, cost: 3 }, { x: p.x - w / 2, y: p.y + g, cost: 3 },
        { x: p.x + g, y: p.y - h / 2, cost: 2 }, { x: p.x - w - g, y: p.y - h / 2, cost: 2 },
      ], w, h, path, placed, bounds)
      if (p.pill) placed.push(p.pill)
    }
    ctx.font = '500 11px ui-sans-serif, system-ui, -apple-system, sans-serif'
    const pills = [...placed]
    for (const p of points) {
      p.box = null
      if (!p.text) continue
      const w = W2(p.head, p.sub), g = 18, H = p.head ? 38 : 22
      p.box = pickSpot([
        { x: p.x - w - g, y: p.y - H - g }, { x: p.x + g, y: p.y - H - g },
        { x: p.x - w - g, y: p.y + g }, { x: p.x + g, y: p.y + g },
        { x: p.x - w - g, y: p.y - H / 2, cost: 5 }, { x: p.x + g, y: p.y - H / 2, cost: 5 },
        { x: p.x - w / 2, y: p.y - H - 2 * g, cost: 8 }, { x: p.x - w / 2, y: p.y + 2 * g, cost: 8 },
        { x: p.x - w - 2 * g, y: p.y - H - 2 * g, cost: 12 }, { x: p.x + 2 * g, y: p.y - H - 2 * g, cost: 12 },
        { x: p.x - w - 2 * g, y: p.y + 2 * g, cost: 12 }, { x: p.x + 2 * g, y: p.y + 2 * g, cost: 12 },
        { x: p.x - w / 2, y: p.y + 3.5 * g, cost: 16 }, { x: p.x - w / 2, y: p.y - H - 3.5 * g, cost: 16 },
      ], w, H, path, pills, bounds)
    }
    for (const z of zones) {
      z.box = null
      if (!z.text) continue
      const w = W(z.text)
      // 说明框贴着色带的上沿或下沿, 横向在色带范围内外滑动找空处; 离得越远、偏得越多代价越高,
      // 免得为了躲线跑到很远, 看不出它说的是哪块色带
      const cands = []
      for (const dy of [4, 16, 30]) {
        for (const x of [z.x1, z.x2 - w, (z.x1 + z.x2 - w) / 2, z.x1 - w / 2, z.x2 - w / 2, z.x1 - w + 12, z.x2 - 12]) {
          const off = Math.max(0, z.x1 - (x + w), x - z.x2)   // 框与色带横向不相交的距离
          const cost = dy * 3 + off * 2
          cands.push({ x, y: z.y1 - H - dy, cost }, { x, y: z.y2 + dy, cost })
        }
      }
      z.box = pickSpot(cands, w, H, path, placed, bounds)
      if (z.box) placed.push(z.box)
    }
    for (const l of lines) {
      const w = W(l.text)
      l.box = pickSpot([
        { x: plotRight - w - 6, y: l.y - H - 2 }, { x: plotRight - w - 6, y: l.y + 2 },
        { x: 6, y: l.y - H - 2, cost: 3 }, { x: 6, y: l.y + 2, cost: 3 },
        { x: plotRight / 2 - w / 2, y: l.y - H - 2, cost: 2 }, { x: plotRight / 2 - w / 2, y: l.y + 2, cost: 2 },
      ], w, H, path, placed, bounds)
      if (l.box) placed.push(l.box)
    }
    setOverlay({ plotRight, lines, zones, points })
  }, [])

  // 标注变了: 重画价位线、关键点与覆盖层
  useEffect(() => {
    marksRef.current = marks
    const price = priceRef.current
    if (!price) return
    for (const pl of markLinesRef.current) { try { price.removePriceLine(pl) } catch { /* 已销毁 */ } }
    markLinesRef.current = (marks || []).filter(k => k.type === 'line' && k.price > 0).map(k => price.createPriceLine({
      price: k.price, color: MARK_LINE, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: '',
    }))
    drawMarkers(); layoutMarks()
  }, [marks, drawMarkers, layoutMarks])

  // 建图(一次)
  useEffect(() => {
    if (!wrapRef.current) return
    const chart = createChart(wrapRef.current, {
      autoSize: true,
      layout: { background: { color: 'transparent' }, textColor: '#9aa0a6', fontSize: 11,
        attributionLogo: false,
        fontFamily: 'ui-sans-serif, system-ui, -apple-system, sans-serif' },
      // 十字光标落在时间轴上的标签: 序号 → HH:MM(不设的话库会把序号当时间戳显示成 1970 年)
      localization: { timeFormatter: (t) => { const r = rowsRef.current[t]; return r ? r.time.slice(0, 5) : '' } },
      grid: { vertLines: { color: 'rgba(255,255,255,0.04)' }, horzLines: { color: 'rgba(255,255,255,0.04)' } },
      crosshair: { mode: CrosshairMode.Normal,
        vertLine: { color: 'rgba(200,168,118,0.5)', width: 1, style: 2 },
        horzLine: { color: 'rgba(200,168,118,0.5)', width: 1, style: 2 } },
      rightPriceScale: { borderColor: 'rgba(255,255,255,0.08)', scaleMargins: { top: 0.12, bottom: 0.28 }  /* 顶部留出图例那一行, 涨停封板的价格线不压字 */ },
      timeScale: { borderColor: 'rgba(255,255,255,0.08)', rightOffset: 2, minBarSpacing: 0.05, fixLeftEdge: true, fixRightEdge: true,
        // 序号 → 真实 HH:MM(查 rowsRef); 下标越界给空串
        tickMarkFormatter: (t) => { const r = rowsRef.current[t]; return r ? r.time.slice(0, 5) : '' } },
    })
    chartRef.current = chart
    const price = chart.addSeries(LineSeries, { color: UP, lineWidth: 2, priceLineVisible: false, lastValueVisible: true,
      // 纵轴把标注的价位也纳入, 价位线在当天高低之外时也看得见
      autoscaleInfoProvider: (orig) => {
        const r = orig()
        if (!r) return r
        const mr = marksPriceRange(marksRef.current)
        const pc = prevCloseRef.current
        let lo = r.priceRange.minValue, hi = r.priceRange.maxValue
        if (mr) { lo = Math.min(lo, mr.min); hi = Math.max(hi, mr.max) }
        if (pc > 0) { lo = Math.min(lo, pc); hi = Math.max(hi, pc) }
        return { ...r, priceRange: { minValue: lo, maxValue: hi } }
      } })
    const avg = chart.addSeries(LineSeries, { color: '#c8a876', lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false })
    const vol = chart.addSeries(HistogramSeries, { priceScaleId: 'vol', priceLineVisible: false, lastValueVisible: false })
    vol.priceScale().applyOptions({ scaleMargins: { top: 0.80, bottom: 0 } })
    priceRef.current = price; avgRef.current = avg; volRef.current = vol

    chart.subscribeCrosshairMove(param => {
      const t = param?.time
      const r = (t != null) ? rowsRef.current[t] : null
      if (!r) { setLegend(null); return }
      setLegend(r)
    })

    const relayout = () => requestAnimationFrame(() => layoutMarks())
    chart.timeScale().subscribeVisibleLogicalRangeChange(relayout)
    chart.timeScale().subscribeSizeChange(relayout)

    return () => { chart.remove(); chartRef.current = null; markersRef.current = null; markLinesRef.current = [] }
  }, [layoutMarks])   // layoutMarks 是无依赖的稳定回调, 图只建一次

  // 流水变了只重画买卖点
  useEffect(() => { actionsRef.current = actions; dayRef.current = day; tzRef.current = tz; drawMarkers() }, [actions, day, tz, drawMarkers])

  // 数据: 换点集/昨收/逐笔开关 → 重填
  useEffect(() => {
    const chart = chartRef.current, price = priceRef.current, avg = avgRef.current, vol = volRef.current
    if (!chart || !price) return
    const pts = (points || []).filter(p => p && p.price > 0)
    if (pts.length < 2) { price.setData([]); avg.setData([]); vol.setData([]); rowsRef.current = []; return }

    prevCloseRef.current = prevClose || 0
    let cumPV = 0, cumV = 0, prevPx = prevClose, lastUp = true
    const priceData = [], avgData = [], volData = [], rows = []
    pts.forEach((p, i) => {
      const v = Number(p['手']) || 0
      cumPV += p.price * v; cumV += v
      const av = cumV > 0 ? cumPV / cumV : p.price
      const up = p.price > prevPx ? true : p.price < prevPx ? false : lastUp
      lastUp = up; prevPx = p.price
      priceData.push({ time: i, value: p.price })
      avgData.push({ time: i, value: +av.toFixed(4) })
      volData.push({ time: i, value: v, color: volColor(up) })
      rows.push({ time: String(p.time || ''), price: p.price, avg: av, vol: v })
    })
    rowsRef.current = rows

    // 价格线整体颜色: 收在昨收上方红、下方绿(A股口径, 与旧版一致)
    const last = pts[pts.length - 1].price
    price.applyOptions({ color: last >= prevClose ? UP : DOWN })
    price.setData(priceData)
    avg.setData(avgData)
    vol.setData(volData)

    // 昨收基准线
    if (prevLineRef.current) { try { price.removePriceLine(prevLineRef.current) } catch { /* 已销毁 */ } prevLineRef.current = null }
    if (prevClose > 0) {
      prevLineRef.current = price.createPriceLine({
        price: prevClose, color: 'rgba(200,168,118,0.6)', lineWidth: 1, lineStyle: LineStyle.Dashed,
        axisLabelVisible: true, title: '昨收',
      })
    }
    chart.timeScale().fitContent()   // 默认铺满全天; 用户可再滚轮放大
    drawMarkers()
    requestAnimationFrame(() => layoutMarks())
  }, [points, prevClose, tickMode, drawMarkers, layoutMarks])

  const pct = legend && prevClose > 0 ? ((legend.price / prevClose) - 1) * 100 : null
  const empty = (points || []).filter(p => p && p.price > 0).length < 2

  // 图下方的买卖点列表(按时间): 编号 + 时刻 约价 + 标题 ｜ 补充; 鼠标停留与图上联动
  const pointMarks = (marks || []).filter(k => k.type === 'point').slice().sort((a, b) => a.time.localeCompare(b.time))
  const chartBox = (
    <div className="relative w-full" style={{ height: typeof height === 'number' ? height : '100%' }}>
      <div ref={wrapRef} className="absolute inset-0" />
      {empty && (
        <div className="absolute inset-0 flex items-center justify-center text-text-dim text-[12px]">
          暂无分时(非交易时段, 或该标的的源不提供分时)
        </div>
      )}
      {overlay && (
        // z-index 要高于图表库自己的画布(它们带 z-index), 否则小标签收不到鼠标事件
        <div className="absolute inset-0 pointer-events-none overflow-hidden" style={{ zIndex: 5 }}>
          {overlay.zones.map((z, i) => (
            <div key={`z${i}`} className="absolute rounded-sm" style={{ left: z.x1, top: z.y1, width: Math.max(2, z.x2 - z.x1), height: Math.max(2, z.y2 - z.y1),
              border: `1.5px solid ${MARK_ZONE}`, background: 'rgba(91,141,239,0.12)' }} />
          ))}
          {overlay.zones.map((z, i) => z.box && (
            // 说明框与色带之间的短连线(贴着时长度为 0, 不显示)
            <svg key={`zc${i}`} className="absolute inset-0" width="100%" height="100%">
              <line x1={Math.max(z.x1, Math.min(z.box.x + z.box.w / 2, z.x2))} y1={z.box.y > z.y2 ? z.y2 : z.y1}
                x2={Math.max(z.box.x + 4, Math.min(z.box.x + z.box.w / 2, z.box.x + z.box.w - 4))} y2={z.box.y > z.y2 ? z.box.y : z.box.y + z.box.h}
                stroke={MARK_ZONE} strokeWidth="1" />
            </svg>
          ))}
          <svg className="absolute inset-0" width="100%" height="100%">
            <defs>
              {Object.entries(ROLE_COLOR).map(([r, c]) => (
                <marker key={r} id={`mk-arrow-${r}-${c.slice(1)}`} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                  <path d="M0,0 L10,5 L0,10 z" fill={c} />
                </marker>
              ))}
            </defs>
            {focus != null && overlay.points[focus]?.box && (() => {
              const p = overlay.points[focus]
              // 箭头: 从说明框最近的边指向点, 停在圆圈外沿
              const bx = Math.max(p.box.x, Math.min(p.x, p.box.x + p.box.w))
              const by = p.box.y > p.y ? p.box.y : p.box.y + p.box.h
              const d = Math.hypot(p.x - bx, p.y - by) || 1
              const ex = p.x - (p.x - bx) / d * 8, ey = p.y - (p.y - by) / d * 8
              const role = Object.keys(ROLE_COLOR).find(r => ROLE_COLOR[r] === p.color) || 'watch'
              return <line x1={bx} y1={by} x2={ex} y2={ey} stroke={p.color} strokeWidth="1.5"
                markerEnd={`url(#mk-arrow-${role}-${p.color.slice(1)})`} />
            })()}
            {overlay.points.map((p, i) => (
              // 空心圈 + 白心, 区别于实心的真实成交 B/S 点
              <g key={`r${i}`} opacity={focus == null || focus === i ? 1 : 0.45}>
                <circle cx={p.x} cy={p.y} r="6.5" fill="none" stroke={p.color} strokeWidth="2" />
                <circle cx={p.x} cy={p.y} r="2.6" fill="#ffffff" />
              </g>
            ))}
          </svg>
          {overlay.points.map((p, i) => p.pill && (
            <div key={`pl${i}`} onMouseEnter={() => setFocus(i)} onMouseLeave={() => setFocus(null)}
              className="absolute pointer-events-auto cursor-default rounded-full px-[5px] text-[11px] leading-[16px] font-bold text-white text-center"
              style={{ left: p.pill.x, top: p.pill.y, minWidth: p.pill.w, background: p.color, opacity: focus == null || focus === i ? 1 : 0.45 }}>
              {p.tag || '•'}
            </div>
          ))}
          {focus != null && overlay.points[focus]?.box && (() => {
            const p = overlay.points[focus]
            return (
              <div className="absolute whitespace-nowrap rounded px-2 py-[2px] text-text-bright shadow-lg"
                style={{ left: p.box.x, top: p.box.y, border: `1px solid ${p.color}`, background: 'rgba(17,20,28,0.95)' }}>
                {p.head && <div className="text-[12px] leading-[17px] font-semibold" style={{ color: p.color }}>{p.head}</div>}
                <div className="text-[11px] leading-[16px] text-text">{p.sub}</div>
              </div>
            )
          })()}
          {[...overlay.zones.map(z => [z, MARK_ZONE]), ...overlay.lines.map(l => [l, MARK_LINE])]
            .filter(([o]) => o.box && o.text)
            .map(([o, color], i) => (
              <div key={`b${i}`} className="absolute whitespace-nowrap rounded px-1.5 text-[11px] leading-[18px] font-medium text-text-bright"
                style={{ left: o.box.x, top: o.box.y, border: `1px solid ${color}`, background: 'rgba(17,20,28,0.9)' }}>
                {o.text}
              </div>
            ))}
        </div>
      )}
      {/* 图例 / 悬浮读数 */}
      <div className="absolute top-1 left-1 text-[10.5px] font-mono pointer-events-none flex gap-2.5 items-baseline">
        {legend ? (
          <>
            <span className="text-text-muted">{legend.time}</span>
            <span>价 <span className="text-text-bright">{fmtVal(legend.price)}</span></span>
            {pct != null && <span className={colorPct(pct)}>{fmtPct(pct)}</span>}
            <span className="text-text-dim">均 {fmtVal(legend.avg)}</span>
            <span className="text-text-dim">{fmtHand(legend.vol, volUnit)}</span>
          </>
        ) : (
          <span className="text-text-muted flex gap-2.5">
            <span style={{ color: UP }}>— 价格</span>
            <span style={{ color: '#c8a876' }}>— 均价</span>
            <span style={{ color: '#c8a876' }}>┄ 昨收</span>
            {tickMode && <span className="text-accent">· 逐笔</span>}
            <span>滚轮缩放 · 拖动平移</span>
          </span>
        )}
      </div>
    </div>
  )
  if (!pointMarks.length) return chartBox
  // 列表行顺序按时间; overlay.points 按 marks 原顺序, 用 tag+时刻 对回去
  const ptIndex = (k) => (overlay?.points || []).findIndex(p => p.tag === (k.tag || '') && p.sub.startsWith(k.time))
  return (
    <div className="w-full">
      {chartBox}
      <div className="px-2.5 py-1.5 border-t border-border-subtle grid gap-x-4 gap-y-[3px]" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))' }}>
        {pointMarks.map((k, j) => {
          const i = ptIndex(k), p = overlay?.points?.[i]
          const color = ROLE_COLOR[k.role] || MARK_POINT
          return (
            <div key={j} onMouseEnter={() => i >= 0 && setFocus(i)} onMouseLeave={() => setFocus(null)}
              className={`flex items-baseline gap-1.5 text-[11.5px] leading-[18px] rounded px-1 cursor-default ${focus === i && i >= 0 ? 'bg-surface-3' : ''}`}>
              <span className="shrink-0 rounded-full px-[5px] text-[10.5px] leading-[15px] font-bold text-white" style={{ background: color }}>{k.tag || '•'}</span>
              <span className="shrink-0 font-mono text-text-muted">{k.time}{p ? ' ' + p.sub.split(' ')[1] : (k.price ? ' 约' + k.price : '')}</span>
              <span className="text-text-bright truncate">{k.label}{k.sub ? <span className="text-text-dim"> ｜ {k.sub}</span> : null}</span>
            </div>
          )
        })}
      </div>
    </div>
  )
}
