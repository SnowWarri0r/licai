import { useState, useEffect, useCallback, useMemo } from 'react'
import { fetchJSON } from '../../hooks/useApi'
import PanoramaFunnel from './PanoramaFunnel'
import LaneRules from './LaneRules'
import ProKline from '../ProKline'
import { MinuteChart } from '../kline/MinuteChart'

// 复盘全景: 左侧八步清单(系统标签 → 你确认), 中间选股漏斗(范围 → 扫描 → 选择 → 计划),
// 下方三条道与仓位上限。数据与口径见 services/review_panorama.py。

const STATUS_TONE = {
  待确认: 'text-warn border-warn/40 bg-warn/10',
  已确认: 'text-bull-bright border-bull/40 bg-bull/10',
  已改写: 'text-accent border-accent/40 bg-accent/10',
  已生成: 'text-text-dim border-border bg-surface-3',
  未选: 'text-text-muted border-border bg-surface-3',
  规则未设: 'text-text-muted border-border bg-surface-3',
}
const tone = (s) => STATUS_TONE[s] || 'text-info border-info/40 bg-info/10'
const LANE_TONE = { aggr: 'bg-bear/15 text-bear-bright border-bear/40', dip: 'bg-bull/15 text-bull-bright border-bull/40', swing: 'bg-info/15 text-info border-info/40' }

function labelText(v) {
  if (Array.isArray(v)) return v.join('、')
  return v || ''
}

function StepDetail({ step, onSave }) {
  const isTheme = step.key === 'theme'
  const current = step.label ?? step.auto
  // 换步骤或存档后由父组件换 key 重新挂载, 草稿从最新判定重新初始化
  const [draft, setDraft] = useState(labelText(current))
  const [note, setNote] = useState(step.note || '')
  const save = (label) => onSave(step.key, isTheme ? String(label).split(/[、,，\s]+/).filter(Boolean) : label, note)

  return (
    <div className="space-y-2">
      <div className="text-[11px] text-text-muted">依据</div>
      <ul className="text-[12px] text-text-dim space-y-0.5 max-h-40 overflow-y-auto">
        {(step.facts || []).map((f, i) => <li key={i} className="leading-relaxed">{f}</li>)}
        {!(step.facts || []).length && <li className="text-text-muted">暂无</li>}
      </ul>
      {step.kind === 'confirm' && (
        <>
          <div className="text-[11px] text-text-muted pt-1">
            系统标签：<span className="text-text">{labelText(step.auto) || '（无）'}</span>
          </div>
          {isTheme ? (
            <input value={draft} onChange={e => setDraft(e.target.value)}
              placeholder="主线, 用顿号分隔"
              className="w-full text-[12px] px-2 py-1 rounded bg-surface-3 border border-border text-text outline-none focus:border-accent/50" />
          ) : (
            <div className="flex flex-wrap gap-1.5">
              {step.options.map(o => (
                <button key={o} onClick={() => setDraft(o)}
                  className={`text-[11.5px] px-2 py-0.5 rounded border ${draft === o ? 'bg-accent/20 text-accent border-accent/40' : 'bg-surface-3 text-text-dim border-transparent hover:text-text'}`}>
                  {o}{o === step.auto ? ' ·系统' : ''}
                </button>
              ))}
            </div>
          )}
          <textarea value={note} onChange={e => setNote(e.target.value)} rows={2} placeholder="备注(可空)"
            className="w-full text-[12px] px-2 py-1 rounded bg-surface-3 border border-border text-text outline-none resize-none focus:border-accent/50" />
          <div className="flex gap-2">
            <button onClick={() => save(draft)} disabled={!draft}
              className="text-[12px] px-3 py-1 rounded bg-accent/20 text-accent border border-accent/40 hover:bg-accent/30 disabled:opacity-40">
              {step.label ? '更新判定' : '确认'}
            </button>
          </div>
        </>
      )}
    </div>
  )
}

// 复盘日当天的分时(1 分钟), 基准用后端还原的当日真实昨收
function DayMinute({ code, day }) {
  const [m, setM] = useState(null)
  const [msg, setMsg] = useState('加载分时…')
  useEffect(() => {
    let alive = true
    fetchJSON(`/api/market/tdx/minute/${encodeURIComponent(code)}?date=${day}`)
      .then(r => {
        if (!alive) return
        if (!r?.enabled) setMsg('分时需启用 TDX 数据源(设置→TDX)')
        else if (!r?.data?.points?.length) setMsg('这一天的分时取不到')
        else setM(r.data)
      })
      .catch(e => alive && setMsg(String(e.message || e)))
    return () => { alive = false }
  }, [code, day])
  if (!m) return <div className="h-[260px] flex items-center justify-center text-[12px] text-text-muted">{msg}</div>
  return <MinuteChart points={m.points} prevClose={m.prev_close_raw} day={m.date || day} height={260} />
}

// 选中的票: 依据 + 放进三条道 + 复盘日分时 + 日 K, 上下分开各自完整显示
function StockPanel({ stock, lanes, onPick, day, onStep }) {
  if (!stock) return null
  return (
    <div className="min-w-0 rounded-lg border border-border bg-surface-2/60 px-3 py-2 space-y-1.5">
      <div className="flex items-baseline gap-2 flex-wrap">
        {onStep && (
          <span className="flex gap-1 shrink-0">
            <button onClick={() => onStep(-1)} title="上一只(↑)" className="text-[11px] px-1.5 rounded border border-border text-text-dim hover:text-text">↑</button>
            <button onClick={() => onStep(1)} title="下一只(↓)" className="text-[11px] px-1.5 rounded border border-border text-text-dim hover:text-text">↓</button>
          </span>
        )}
        <span className="text-[13px] text-text-bright font-medium">{stock.name}</span>
        <span className="text-[11px] text-text-muted tabular-nums">{stock.code}</span>
        {stock.jj && <span className="text-[11px] text-text-dim">{stock.jj}</span>}
        {(stock.theme || stock.industry) && <span className="text-[11px] text-text-muted truncate max-w-[50%]">{stock.theme || stock.industry}</span>}
      </div>
      <div className="text-[11.5px] text-text-dim">
        流转：{stock.path.join(' → ')}
      </div>
      <div className="text-[11.5px] text-text-dim">来源：{stock.sources.join('、')}</div>
      <ul className="text-[11.5px] text-text-dim list-disc pl-4">
        {stock.why.map((w, i) => <li key={i}>{w}</li>)}
      </ul>
      <div className="flex items-center gap-1.5 pt-0.5">
        <span className="text-[11px] text-text-muted">放进</span>
        {lanes.map(l => (
          <button key={l.key} onClick={() => onPick(stock, stock.lane === l.key ? null : l.key)}
            className={`text-[11.5px] px-2 py-0.5 rounded border ${stock.lane === l.key ? LANE_TONE[l.key] : 'bg-surface-3 text-text-dim border-transparent hover:text-text'}`}>
            {l.title}
          </button>
        ))}
        {stock.planned && <span className="text-[11px] text-bull-bright ml-1">已建计划</span>}
      </div>
      {/^\d{6}$/.test(stock.code) && (
        <div className="pt-1 space-y-2">
          <div>
            <div className="text-[11px] text-text-muted mb-0.5">{day} 分时</div>
            <DayMinute key={`${stock.code}|${day}`} code={stock.code} day={day} />
          </div>
          <div>
            <div className="text-[11px] text-text-muted mb-0.5">日 K（点蜡烛看其他日子的分时）</div>
            <ProKline key={stock.code} code={stock.code} height={440} />
          </div>
        </div>
      )}
    </div>
  )
}

export default function ReviewPanorama() {
  const [date, setDate] = useState('')
  const [dates, setDates] = useState([])
  const [d, setD] = useState(null)
  const [err, setErr] = useState('')
  const [loading, setLoading] = useState(true)
  const [stepKey, setStepKey] = useState('env')
  const [nodeId, setNodeId] = useState(null)
  const [code, setCode] = useState(null)
  const [showRules, setShowRules] = useState(false)

  // 只在回调里 setState: 首次加载的 effect 里同步 setState 会多渲一轮
  const request = useCallback((dt, refresh) => {
    fetchJSON('/api/panorama/dates').then(r => setDates(r.dates || [])).catch(() => {})
    return fetchJSON(`/api/panorama?${dt ? `date=${dt}&` : ''}${refresh ? 'refresh=1' : ''}`)
      .then(r => { if (r.error) setErr(r.error); else { setErr(''); setD(r); setDate(r.date) } })
      .catch(e => setErr(String(e.message || e)))
      .finally(() => setLoading(false))
  }, [])
  const load = (dt, refresh) => { setLoading(true); request(dt, refresh) }
  useEffect(() => { request('') }, [request])

  const refreshDates = () => fetchJSON('/api/panorama/dates').then(r => setDates(r.dates || [])).catch(() => {})
  const saveStep = (key, label, note) =>
    fetchJSON(`/api/panorama/${date}/step/${key}`, { method: 'PUT', body: JSON.stringify({ label, note }) })
      .then(r => { setD(r); refreshDates() }).catch(e => setErr(String(e.message || e)))
  const pick = (s, lane) =>
    fetchJSON(`/api/panorama/${date}/pick/${s.code}`, { method: 'PUT', body: JSON.stringify({ lane, name: s.name }) })
      .then(r => { setD(r); refreshDates() }).catch(e => setErr(String(e.message || e)))

  const step = d?.steps.find(s => s.key === stepKey)
  const node = d?.nodes.find(n => n.id === nodeId)
  const stock = code ? d?.stocks[code] : null
  const nodeStocks = useMemo(() => (node ? node.codes.map(c => d.stocks[c]).filter(Boolean) : []), [node, d])

  // 在节点列表里逐只翻看: 按钮与 ↑ ↓ 键共用
  const step1 = useCallback((dir) => {
    if (!nodeStocks.length) return
    const i = nodeStocks.findIndex(s => s.code === code)
    const j = Math.min(nodeStocks.length - 1, Math.max(0, (i < 0 ? -1 : i) + dir))
    setCode(nodeStocks[j].code)
  }, [nodeStocks, code])
  useEffect(() => {
    if (!node) return
    const onKey = (e) => {
      const t = e.target?.tagName
      if (t === 'INPUT' || t === 'TEXTAREA' || t === 'SELECT') return
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); step1(e.key === 'ArrowDown' ? 1 : -1) }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [node, step1])

  if (err && !d) return <div className="text-[12px] text-bear-bright">{err}</div>
  if (!d) return <div className="text-[12px] text-text-muted">{loading ? '正在生成复盘全景…' : ''}</div>

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2 flex-wrap text-[12px]">
        <span className="text-text-muted">复盘日</span>
        <select value={date} onChange={e => { setNodeId(null); setCode(null); load(e.target.value) }}
          className="bg-surface-3 border border-border rounded px-1.5 py-0.5 text-text">
          {[...new Set([d.date, ...dates.map(x => x.date)])].sort().reverse().map(x => {
            const m = dates.find(y => y.date === x)
            return <option key={x} value={x}>{x}{m ? ` · 已定 ${m.confirmed} 步${m.picks ? ` · 选 ${m.picks}` : ''}` : ''}</option>
          })}
        </select>
        <span className="text-text-dim">环境 <b className="text-text">{d.env || '—'}</b> · 情绪 <b className="text-text">{d.mood || '—'}</b> · 主线 <b className="text-text">{(d.themes || []).join('、') || '—'}</b></span>
        <button onClick={() => load(date, true)} className="ml-auto text-[11px] px-2 py-0.5 rounded border border-border text-text-dim hover:text-text">
          {loading ? '重算中…' : '重算自动部分'}
        </button>
      </div>
      {err && <div className="text-[12px] text-bear-bright">{err}</div>}

      <div className="grid grid-cols-1 lg:grid-cols-[230px_1fr] gap-3">
        {/* 步骤清单 */}
        <div className="space-y-1">
          {d.steps.map((s, i) => (
            <button key={s.key} onClick={() => setStepKey(s.key)}
              className={`w-full text-left px-2.5 py-1.5 rounded-lg border flex items-center gap-2 ${stepKey === s.key ? 'border-accent/50 bg-accent/8' : 'border-border bg-surface-2/40 hover:bg-surface-2'}`}>
              <span className="text-[11px] text-text-muted tabular-nums w-3">{i + 1}</span>
              <span className="text-[12.5px] text-text-bright">{s.title}</span>
              <span className="text-[11px] text-text-dim truncate flex-1 min-w-0">{labelText(s.label ?? s.auto)}</span>
              <span className={`text-[10px] px-1.5 rounded border shrink-0 ${tone(s.status)}`}>{s.status}</span>
            </button>
          ))}
          {step && (
            <div className="mt-2 rounded-lg border border-border bg-surface-2/40 px-2.5 py-2">
              <div className="text-[12px] text-text-bright mb-1">{step.title}</div>
              <StepDetail key={`${step.key}|${labelText(step.label)}|${step.note || ''}|${d.date}`} step={step} onSave={saveStep} />
            </div>
          )}
        </div>

        {/* 漏斗 + 选中节点/票 */}
        <div className="min-w-0 space-y-2">
          <PanoramaFunnel nodes={d.nodes} links={d.links} stocks={d.stocks}
            selectedNode={nodeId} selectedCode={code}
            onNode={id => { setNodeId(id === nodeId ? null : id); setCode(null) }} />
        </div>
      </div>

      {/* 选中节点: 左边票列表, 右边这只票的依据与 K 线/分时, 占满整行宽度 */}
      {node ? (
        <div className="grid grid-cols-1 md:grid-cols-[250px_1fr] gap-2 items-start">
          <div className="rounded-lg border border-border bg-surface-2/40 md:sticky md:top-2">
            <div className="px-3 py-1.5 border-b border-border text-[12px] text-text-bright">
              {node.col} · {node.name} <span className="text-text-muted">{node.count} 只</span>
            </div>
            <div className="max-h-[560px] overflow-y-auto divide-y divide-border-subtle">
              {nodeStocks.map(s => (
                <button key={s.code} onClick={() => setCode(s.code)}
                  className={`w-full text-left px-3 py-1 flex items-center gap-2 text-[12px] ${code === s.code ? 'bg-accent/10' : 'hover:bg-surface-2'}`}>
                  <span className="text-text w-[4.5rem] truncate">{s.name}</span>
                  <span className="text-text-dim truncate flex-1 min-w-0">{s.jj || (s.lb ? `${s.lb}板` : '')} {s.theme || s.industry}</span>
                  {s.lane && <span className={`text-[10px] px-1 rounded border shrink-0 ${LANE_TONE[s.lane]}`}>{d.lanes.find(l => l.key === s.lane)?.title}</span>}
                </button>
              ))}
            </div>
          </div>
          {stock
            ? <StockPanel stock={stock} lanes={d.lanes} onPick={pick} day={d.date} onStep={step1} />
            : <div className="text-[12px] text-text-muted px-2 py-6">点左边的票，看它的依据、日 K 和 {d.date.slice(5)} 当天分时；↑ ↓ 键逐只翻看。</div>}
        </div>
      ) : <StockPanel stock={stock} lanes={d.lanes} onPick={pick} day={d.date} />}

      {/* 三条道 + 仓位上限 */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
        {d.lanes.map(l => {
          const picked = Object.values(d.stocks).filter(s => s.lane === l.key)
          const cap = d.caps[l.key]
          return (
            <div key={l.key} className="rounded-lg border border-border bg-surface-2/40 px-3 py-2">
              <div className="flex items-baseline gap-2">
                <span className={`text-[11px] px-1.5 rounded border ${LANE_TONE[l.key]}`}>{l.title}</span>
                <span className="text-[11px] text-text-muted">明日仓位上限</span>
                <span className="text-[15px] text-text-bright tabular-nums ml-auto">{cap == null ? '未设' : `${cap}%`}</span>
              </div>
              <div className="mt-1.5 flex flex-wrap gap-1">
                {picked.map(s => (
                  <button key={s.code} onClick={() => setCode(s.code)}
                    className="text-[11.5px] px-1.5 py-0.5 rounded bg-surface-3 text-text hover:text-text-bright">
                    {s.name}{s.planned ? ' ·计划' : ''}
                  </button>
                ))}
                {!picked.length && <span className="text-[11.5px] text-text-muted">还没有放进这条道的票</span>}
              </div>
            </div>
          )
        })}
      </div>
      <div className="flex items-center gap-2 text-[11px] text-text-muted">
        <span>{d.caps.rule ? `按规则 ${d.caps.rule}（环境=${d.env}，情绪=${d.mood}）推出上限` : '仓位规则还没设，上限显示「未设」'}</span>
        <button onClick={() => setShowRules(v => !v)} className="text-accent hover:underline">{showRules ? '收起规则' : '编辑仓位规则'}</button>
        <span className="ml-auto">{d.note}</span>
      </div>
      {showRules && <LaneRules onSaved={() => load(date)} />}
    </div>
  )
}
