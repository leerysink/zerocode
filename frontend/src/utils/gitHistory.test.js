import { describe, expect, it } from 'vitest'
import {
  changedFiles, commitForMessage, groupCommits, historyNotice, originLabel,
} from './gitHistory'

const row = (over = {}) => ({
  sha: 'a'.repeat(40), short: 'abcdef1', origin: 'run', subject: '对话收口',
  date: '2026-12-24T10:30:00+08:00', message_id: '101', ...over,
})

describe('originLabel', () => {
  it('把后端 origin 映射成人话', () => {
    expect(originLabel('run')).toBe('对话收口')
    expect(originLabel('save')).toBe('手动保存')
    expect(originLabel('baseline')).toBe('基线')
    expect(originLabel('revert')).toBe('回滚')
    expect(originLabel('model')).toBe('模型存版')
    expect(originLabel('push')).toBe('推送前快照')
    expect(originLabel('pull')).toBe('拉取前快照')
  })

  it('没带 trailer 的提交一律标成本机提交，不冒充平台产生', () => {
    expect(originLabel('external')).toBe('本机提交')
    expect(originLabel(undefined)).toBe('本机提交')
    expect(originLabel('未来某种新档')).toBe('本机提交')
  })
})

describe('groupCommits', () => {
  const now = new Date('2026-12-24T18:00:00+08:00')

  it('按天分组并标今天/昨天/日期', () => {
    const groups = groupCommits([
      row({ sha: 'a', date: '2026-12-24T10:00:00+08:00' }),
      row({ sha: 'b', date: '2026-12-24T09:00:00+08:00' }),
      row({ sha: 'c', date: '2026-12-23T19:00:00+08:00' }),
      row({ sha: 'd', date: '2026-12-20T08:00:00+08:00' }),
    ], now)
    expect(groups.map((g) => g.label)).toEqual(['今天', '昨天', '2026-12-20'])
    expect(groups[0].items.map((r) => r.sha)).toEqual(['a', 'b'])
  })

  it('保持后端给的倒序，不自己再排一遍', () => {
    const groups = groupCommits([row({ sha: 'new' }), row({ sha: 'old' })], now)
    expect(groups[0].items.map((r) => r.sha)).toEqual(['new', 'old'])
  })

  it('坏时间不落进任何一天，而是单独一档未知时间', () => {
    const groups = groupCommits([row({ date: 'not-a-date' })], now)
    expect(groups[0].label).toBe('未知时间')
  })

  it('空输入返回空数组', () => {
    expect(groupCommits([])).toEqual([])
    expect(groupCommits(null)).toEqual([])
  })
})

describe('commitForMessage', () => {
  it('按 message_id 找提交，字符串比对（大整数 id 不转数值）', () => {
    const rows = [row({ message_id: '9007199254740993' }), row({ message_id: '101' })]
    expect(commitForMessage(rows, '9007199254740993')?.message_id).toBe('9007199254740993')
    expect(commitForMessage(rows, 101)?.message_id).toBe('101')
  })

  it('没有对应提交时返回 null，让宿主收起入口而不是给个死按钮', () => {
    expect(commitForMessage([row({ message_id: '101' })], '999')).toBeNull()
    expect(commitForMessage([], '101')).toBeNull()
    expect(commitForMessage([row()], null)).toBeNull()
    expect(commitForMessage([row()], '')).toBeNull()
  })
})

describe('changedFiles', () => {
  it('从 patch 头行取出受影响文件（改名取 b 侧）', () => {
    const patch = [
      'diff --git a/backend/a.py b/backend/a.py',
      'index 111..222 100644',
      '--- a/backend/a.py',
      '+++ b/backend/a.py',
      '@@ -1 +1 @@',
      '-# old',
      '+# new',
      'diff --git a/old.js b/new.js',
    ].join('\n')
    expect(changedFiles(patch)).toEqual(['backend/a.py', 'new.js'])
  })

  it('删除文件的 +++ /dev/null 不当成文件', () => {
    const patch = 'diff --git a/gone.py b/gone.py\n--- a/gone.py\n+++ /dev/null\n'
    expect(changedFiles(patch)).toEqual(['gone.py'])
  })

  it('空 diff 返回空数组', () => {
    expect(changedFiles('')).toEqual([])
    expect(changedFiles(null)).toEqual([])
  })
})

describe('historyNotice', () => {
  it('健康状态无异常时返回空串', () => {
    expect(historyNotice({ pending: false, blocked: [] })).toBe('')
    expect(historyNotice(null)).toBe('')
  })

  it('落后与被拦文件合并成一句告警', () => {
    expect(historyNotice({ pending: true, blocked: [] })).toBe('最近一次改动还没进版本线')
    expect(historyNotice({ pending: false, blocked: ['a.py', 'b.py'] }))
      .toBe('2 个疑似含凭据的文件未入版本线')
    expect(historyNotice({ pending: true, blocked: ['a.py'] }))
      .toBe('1 个疑似含凭据的文件未入版本线；最近一次改动还没进版本线')
  })
})
