// 过程组投影（ADR-0059 / CONTEXT「过程组」）：把相邻的思考行与普通工具行折成一组，
// 摘要只给工具计数、不给耗时（created_at 在归一化阶段已丢，实时与历史同规则）。
// 这是消息行的纯投影，不新增消息角色；交互卡 / 结果卡由调用方判为「不可入组」，自然断开分组。

export function summarizeProcessGroup(items = []) {
  const tools = items.filter((x) => x.m?.role === 'tool').length
  const hasThinking = items.some((x) => x.m?.role === 'assistant')
  if (hasThinking && tools > 0) return `思考 · ${tools} 个工具`
  if (hasThinking) return '思考'
  return `${tools} 个工具`
}

// items: [{ i, m }]（i 必须是该条在归一化 view 里的下标，导航条量测靠它）。
// isProcessable(m, i) 由调用方给出（依赖 ChatMessages 的卡片路由判定，本模块不复制一份名单）。
export function groupProcessItems(items = [], isProcessable = () => false) {
  const out = []
  let cur = null
  for (const item of items) {
    if (isProcessable(item.m, item.i)) {
      if (!cur) {
        cur = { kind: 'process', key: `p-${item.i}`, items: [], summary: '' }
        out.push(cur)
      }
      cur.items.push(item)
    } else {
      cur = null
      out.push({ kind: 'single', key: `s-${item.i}`, item })
    }
  }
  for (const entry of out) {
    if (entry.kind === 'process') entry.summary = summarizeProcessGroup(entry.items)
  }
  return out
}
