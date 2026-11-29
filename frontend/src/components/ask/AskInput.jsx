import { useLayoutEffect, useRef, useState } from 'react'

// 问答输入框: 自动换行、随内容长高(带高度过渡动画), 最多长到 maxRows 行(且不超过视口高度的 25%), 再多在框内滚动。
// Enter 发送, Shift+Enter 换行; 输入法组字时的 Enter 只是选字, 不发送。
//
// 高度用一个隐藏的「镜像」元素量: 镜像与输入框同宽同字号同内边距, 放入同样的文字,
// 量出的高度就是目标高度。直接把 textarea 设成 auto 再读 scrollHeight 会让高度先塌一下,
// 过渡动画就没了; 用镜像量, textarea 的高度只在两个确定值之间变化, 才能平滑过渡。
export default function AskInput({ value, onChange, onSubmit, onPaste, placeholder, autoFocus, maxRows = 5, disabled }) {
  const taRef = useRef(null)
  const mirrorRef = useRef(null)
  const [h, setH] = useState(null)

  useLayoutEffect(() => {
    const ta = taRef.current, mirror = mirrorRef.current
    if (!ta || !mirror) return
    const measure = () => {
      mirror.style.width = `${ta.clientWidth}px`
      // 末尾补一个零宽字符: 以换行结尾时镜像也要多出那一行
      mirror.textContent = (value || '') + '​'
      const line = parseFloat(getComputedStyle(mirror).lineHeight) || 18
      const pad = parseFloat(getComputedStyle(mirror).paddingTop) + parseFloat(getComputedStyle(mirror).paddingBottom)
      const want = Math.min(mirror.scrollHeight, line * maxRows + pad, Math.max(line + pad, window.innerHeight * 0.25))
      setH(want + 2)   // +2: 上下边框
    }
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(ta)
    return () => ro.disconnect()
  }, [value, maxRows])

  const cls = 'text-[12px] leading-[18px] px-3 py-[7px]'
  return (
    <div className="relative flex-1 min-w-0">
      <div ref={mirrorRef} aria-hidden
        className={`${cls} absolute invisible pointer-events-none whitespace-pre-wrap break-words left-0 top-0`} />
      <textarea ref={taRef} rows={1} value={value} autoFocus={autoFocus} disabled={disabled}
        onChange={e => onChange(e.target.value)} onPaste={onPaste}
        onKeyDown={e => {
          if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
            e.preventDefault()
            onSubmit()
          }
        }}
        placeholder={placeholder}
        style={{ height: h ?? undefined, transition: 'height 160ms ease-out' }}
        className={`${cls} block w-full resize-none overflow-y-auto rounded-lg bg-surface-3 border border-border text-text placeholder:text-text-muted focus:border-accent/50 outline-none disabled:opacity-50`} />
    </div>
  )
}
