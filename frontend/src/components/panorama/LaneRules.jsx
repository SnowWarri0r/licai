import { useState, useEffect } from 'react'
import { fetchJSON } from '../../hooks/useApi'

// 仓位规则表: 每行 = 环境 × 情绪 → 三条道的明日仓位上限(%)。从上往下找第一条匹配的行, * 匹配任意。
// 规则完全由你定义, 系统只按表查。
export default function LaneRules({ onSaved }) {
  const [meta, setMeta] = useState(null)
  const [rows, setRows] = useState([])
  const [msg, setMsg] = useState('')
  useEffect(() => {
    fetchJSON('/api/panorama/rules').then(r => { setMeta(r); setRows(r.rules || []) }).catch(e => setMsg(String(e.message || e)))
  }, [])
  if (!meta) return <div className="text-[12px] text-text-muted">{msg || '读取规则…'}</div>

  const set = (i, k, v) => setRows(rs => rs.map((r, j) => (j === i ? { ...r, [k]: v } : r)))
  const move = (i, d) => setRows(rs => {
    const j = i + d
    if (j < 0 || j >= rs.length) return rs
    const c = [...rs]; [c[i], c[j]] = [c[j], c[i]]; return c
  })
  const save = () => fetchJSON('/api/panorama/rules', { method: 'PUT', body: JSON.stringify({ rules: rows }) })
    .then(r => { setRows(r.rules); setMsg('已保存'); onSaved?.() })
    .catch(e => setMsg(String(e.message || e)))
  const sel = 'bg-surface-3 border border-border rounded px-1 py-0.5 text-[12px] text-text'

  return (
    <div className="rounded-lg border border-border bg-surface-2/40 px-3 py-2 space-y-2">
      <div className="text-[11.5px] text-text-dim">从上往下找第一条匹配「已确认的环境 × 情绪」的规则，* 表示任意；格子留空表示这条道不设上限。</div>
      <table className="text-[12px] w-full">
        <thead><tr className="text-text-muted text-[11px]">
          <th className="text-left font-normal w-8">#</th><th className="text-left font-normal">环境</th><th className="text-left font-normal">情绪</th>
          {meta.lanes.map(l => <th key={l.key} className="text-left font-normal">{l.title} %</th>)}<th />
        </tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              <td className="text-text-muted tabular-nums">{i + 1}</td>
              <td><select className={sel} value={r.env || '*'} onChange={e => set(i, 'env', e.target.value)}>
                {['*', ...meta.env_options].map(o => <option key={o}>{o}</option>)}</select></td>
              <td><select className={sel} value={r.mood || '*'} onChange={e => set(i, 'mood', e.target.value)}>
                {['*', ...meta.mood_options].map(o => <option key={o}>{o}</option>)}</select></td>
              {meta.lanes.map(l => (
                <td key={l.key}><input className={`${sel} w-16 tabular-nums`} inputMode="decimal" value={r[l.key] ?? ''}
                  onChange={e => set(i, l.key, e.target.value === '' ? null : e.target.value)} /></td>
              ))}
              <td className="whitespace-nowrap text-text-muted">
                <button onClick={() => move(i, -1)} className="px-1 hover:text-text">↑</button>
                <button onClick={() => move(i, 1)} className="px-1 hover:text-text">↓</button>
                <button onClick={() => setRows(rs => rs.filter((_, j) => j !== i))} className="px-1 hover:text-bear-bright">删</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="flex items-center gap-2">
        <button onClick={() => setRows(rs => [...rs, { env: '*', mood: '*', aggr: null, dip: null, swing: null }])}
          className="text-[12px] px-2 py-0.5 rounded border border-border text-text-dim hover:text-text">加一条</button>
        <button onClick={save} className="text-[12px] px-3 py-0.5 rounded bg-accent/20 text-accent border border-accent/40 hover:bg-accent/30">保存规则</button>
        <span className="text-[11px] text-text-muted">{msg}</span>
      </div>
    </div>
  )
}
