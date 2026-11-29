import { describe, it, expect } from 'vitest'
import { parseMarks, looksLikeMarks, marksPriceRange, spreadY } from '../components/kline/minuteMarks'
import { parseWidget } from '../components/ask/AnswerWidgets'

describe('parseMarks', () => {
  it('三种标注', () => {
    const m = parseMarks('线 27.10 当日最高,观察突破后回踩;区 26.34-26.45 11:30-13:20 午后上攻前的观察区；点 15:00 26.67 收盘,次日强弱参照')
    expect(m).toEqual([
      { type: 'line', price: 27.1, label: '当日最高,观察突破后回踩' },
      { type: 'zone', lo: 26.34, hi: 26.45, from: '11:30', to: '13:20', label: '午后上攻前的观察区' },
      { type: 'point', role: 'watch', time: '15:00', price: 26.67, label: '收盘,次日强弱参照', sub: '', tag: '①' },
    ])
  })
  it('可省部分与容错', () => {
    expect(parseMarks('区 26.45~26.34 观察区')[0]).toMatchObject({ lo: 26.34, hi: 26.45, from: null, to: null, label: '观察区' })
    expect(parseMarks('点 9:45 冲高')[0]).toMatchObject({ time: '09:45', price: null, label: '冲高' })
    expect(parseMarks('线 10.5')[0]).toMatchObject({ price: 10.5, label: '' })
    expect(parseMarks('随便写的;线 abc')).toEqual([])
  })
  it('looksLikeMarks / 价格范围 / 错开', () => {
    expect(looksLikeMarks('线 1.2')).toBe(true)
    expect(looksLikeMarks('2026-12-02')).toBe(false)
    expect(marksPriceRange(parseMarks('线 27.1;区 26.3-26.4'))).toEqual({ min: 26.3, max: 27.1 })
    const s = spreadY([{ y: 10 }, { y: 12 }, { y: 100 }], 24)
    expect(s.map(x => x.y)).toEqual([10, 34, 100])
  })
})

describe('parseWidget 分时', () => {
  it('代码 + 日期 + 标注', () => {
    const w = parseWidget('分时', '123456|2026-12-02|线 27.10 最高;点 15:00 26.67 收盘')
    expect(w).toMatchObject({ kind: '分时', code: '123456', date: '2026-12-02' })
    expect(w.marks).toHaveLength(2)
  })
  it('只有代码 / 只有标注 / 8 位日期', () => {
    expect(parseWidget('分时', 'sz123456')).toMatchObject({ code: '123456', date: '', marks: [] })
    expect(parseWidget('分时', '123456|线 27.1').marks).toHaveLength(1)
    expect(parseWidget('分时', '123456|20261202').date).toBe('2026-12-02')
  })
})

describe('复盘买卖点', () => {
  it('卖/买 编号、补充说明、标题', () => {
    const m = parseMarks('题 12月2日底仓做T复盘;卖 10:09 24.65 反弹受阻｜冲高回落;卖 09:32 24.60 早盘破均价线｜防御减仓;买 09:46 24.10 企稳接回;点 13:13 26.18 涨停观察｜炸板才考虑卖出')
    expect(m[0]).toEqual({ type: 'title', label: '12月2日底仓做T复盘' })
    const s1 = m.find(k => k.time === '09:32'), s2 = m.find(k => k.time === '10:09')
    expect(s1).toMatchObject({ role: 'sell', tag: 'S1', label: '早盘破均价线', sub: '防御减仓' })
    expect(s2.tag).toBe('S2')
    expect(m.find(k => k.role === 'buy')).toMatchObject({ tag: 'B1', price: 24.1, sub: '' })
    expect(m.find(k => k.role === 'watch')).toMatchObject({ sub: '炸板才考虑卖出' })
    expect(m.find(k => k.role === 'watch').tag).toBe('①')
  })
  it('组件标记里能识别卖/买/题', () => {
    const w = parseWidget('分时', '654321|2026-12-02|题 复盘;卖 09:32 早盘破均价线;买 09:46 24.10 企稳接回')
    expect(w.marks.map(k => k.type)).toEqual(['title', 'point', 'point'])
  })
})
