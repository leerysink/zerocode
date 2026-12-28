import { describe, it, expect } from 'vitest'
import { groupProcessItems, summarizeProcessGroup } from './processGroupModel'

const thinking = (i) => ({ i, m: { role: 'assistant', reasoning: '想', content: '' } })
const tool = (i, name = 'read_file') => ({ i, m: { role: 'tool', name } })
const content = (i) => ({ i, m: { role: 'assistant', content: '结论' } })
const user = (i) => ({ i, m: { role: 'user', content: '问题' } })

describe('summarizeProcessGroup', () => {
  it('有思考也有工具：思考 · N 个工具', () => {
    expect(summarizeProcessGroup([thinking(0), tool(1), tool(2), tool(3)])).toBe('思考 · 3 个工具')
  })

  it('只有思考：思考', () => {
    expect(summarizeProcessGroup([thinking(0)])).toBe('思考')
  })

  it('只有工具：N 个工具', () => {
    expect(summarizeProcessGroup([tool(0), tool(1)])).toBe('2 个工具')
  })
})

describe('groupProcessItems', () => {
  // 判定函数：思考行与普通工具行可入组；其余单条并断开
  const isProcessable = (m) => m.role === 'tool' || (m.role === 'assistant' && !m.content)

  it('相邻的思考与工具并成一个组，摘要按组内条目算', () => {
    const out = groupProcessItems([thinking(0), tool(1), tool(2), thinking(3), tool(4)], isProcessable)
    expect(out).toHaveLength(1)
    expect(out[0].kind).toBe('process')
    expect(out[0].items.map((x) => x.i)).toEqual([0, 1, 2, 3, 4])
    expect(out[0].summary).toBe('思考 · 3 个工具')
  })

  it('遇到正文 / 用户消息即断开，按原顺序输出单条与组', () => {
    const out = groupProcessItems(
      [tool(0), content(1), tool(2), tool(3), user(4), thinking(5)],
      isProcessable,
    )
    expect(out.map((e) => e.kind)).toEqual(['process', 'single', 'process', 'single', 'process'])
    expect(out[0].items.map((x) => x.i)).toEqual([0])
    expect(out[1].item.i).toBe(1)
    expect(out[2].items.map((x) => x.i)).toEqual([2, 3])
    expect(out[3].item.i).toBe(4)
    expect(out[4].items.map((x) => x.i)).toEqual([5])
    expect(out[4].summary).toBe('思考')
  })

  it('判定函数拿到原始 view 下标（不是分组内序号）', () => {
    const seen = []
    groupProcessItems([tool(7), content(9), tool(12)], (m, i) => {
      seen.push(i)
      return m.role === 'tool'
    })
    expect(seen).toEqual([7, 9, 12])
  })

  it('空列表返回空数组；每组有唯一 key', () => {
    expect(groupProcessItems([], isProcessable)).toEqual([])
    const out = groupProcessItems([tool(0), content(1), tool(2)], isProcessable)
    const keys = out.map((e) => e.key)
    expect(new Set(keys).size).toBe(keys.length)
  })
})
