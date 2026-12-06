import { useState } from 'react'

// 复盘页: 两个标签。收盘后先看盘面、定明天(盘面 → 明日), 再回头看自己的操作(我的交易)。
// deep-link: #review?t=market / #review?t=trades; 旧链接 #review?p=week 等(交易复盘的周期)落到「我的交易」。
const TABS = [
  { key: 'market', label: '盘面 → 明日' },
  { key: 'trades', label: '我的交易' },
]

function initialTab() {
  const q = new URLSearchParams(window.location.hash.split('?')[1] || '')
  const t = q.get('t')
  if (TABS.some(x => x.key === t)) return t
  return q.get('p') ? 'trades' : 'market'
}

export default function ReviewPage({ market, trades }) {
  const [tab, setTab] = useState(initialTab)
  const pick = (k) => {
    setTab(k)
    try { window.history.replaceState(null, '', `#review?t=${k}`) } catch { /* 视图已切, 地址栏不同步无妨 */ }
  }
  return (
    <>
      <div className="flex gap-1 border-b border-border">
        {TABS.map(t => (
          <button key={t.key} onClick={() => pick(t.key)}
            className={`text-[13px] px-3 py-1.5 -mb-px border-b-2 ${tab === t.key ? 'border-accent text-text-bright font-semibold' : 'border-transparent text-text-dim hover:text-text'}`}>
            {t.label}
          </button>
        ))}
      </div>
      {tab === 'market' ? market() : trades()}
    </>
  )
}
