import { describe, it, expect } from 'vitest'
import {
  authLabel, autoPushConfirmText, compactUrl, deriveRepoName, formatSyncStatus,
  providerLabel, pullFailText,
  pushFailText,
  scanConfirmText, tokenProviderLabel,
} from './gitRemote'

describe('gitRemote 展示纯函数', () => {
  it('providerLabel：已知平台给名字，未知回落到其它主机', () => {
    expect(providerLabel('gitee')).toBe('Gitee')
    expect(providerLabel('github')).toBe('GitHub')
    expect(providerLabel('gitlab')).toBe('GitLab')
    expect(providerLabel('custom')).toBe('其它 HTTPS 主机')
    expect(providerLabel('')).toBe('其它 HTTPS 主机')
  })

  it('tokenProviderLabel 与 authLabel：只有 custom 需要展示令牌归属', () => {
    expect(tokenProviderLabel('gitee')).toBe('Gitee 令牌')
    expect(tokenProviderLabel('github')).toBe('GitHub 令牌')
    expect(tokenProviderLabel('gitlab')).toBe('GitLab 令牌')
    expect(authLabel({ provider: 'gitee', auth_provider: 'gitee' })).toBe('')
    expect(authLabel({ provider: 'gitlab', auth_provider: 'gitlab' })).toBe('')
    expect(authLabel({ provider: 'custom', auth_provider: 'github' })).toBe('令牌：GitHub 令牌')
  })

  it('compactUrl 去协议、超长截断', () => {
    expect(compactUrl('https://gitee.com/u/r.git')).toBe('gitee.com/u/r.git')
    const long = compactUrl(`https://github.com/${'a'.repeat(60)}/repo.git`)
    expect(long.startsWith('github.com/')).toBe(true)
    expect(long).toContain('…')
    expect(long.length).toBeLessThanOrEqual(46)
    expect(compactUrl('')).toBe('')
  })
})

describe('同步状态 / 失败文案 / 扫描确认', () => {
  it('formatSyncStatus：已同步、领先落后、尚未推送、未知原因', () => {
    expect(formatSyncStatus({ known: true, ahead: 0, behind: 0, remote_has_branch: true })).toBe('已同步')
    expect(formatSyncStatus({ known: true, ahead: 2, behind: 1, remote_has_branch: true })).toBe('领先 2 · 落后 1')
    expect(formatSyncStatus({ known: true, ahead: 3, behind: 0, remote_has_branch: false }))
      .toBe('尚未推送到远端（领先 3）')
    expect(formatSyncStatus({ known: false, code: 'no_token' })).toBe('状态未知：未配置令牌，无法查询远端状态')
    expect(formatSyncStatus({ known: false, detail: '网络错误' })).toBe('状态未知：网络错误')
    expect(formatSyncStatus(null)).toBe('')
  })

  it('pushFailText：后端 detail 优先，缺省按 code 兜底', () => {
    expect(pushFailText('non_fast_forward', '')).toContain('先拉取')
    expect(pushFailText('unknown', '具体原因')).toBe('具体原因')
    expect(pushFailText('whatever', '')).toBe('操作失败')
  })

  it('scanConfirmText：列路径并截断，不展示原文', () => {
    const many = Array.from({ length: 10 }, (_, i) => `f${i}.py`)
    const text = scanConfirmText(many)
    expect(text).toContain('f0.py')
    expect(text).toContain('等 10 个')
    expect(text).not.toContain('f9.py')
  })
})

describe('pullFailText', () => {
  it('分叉与本地领先带出领先/落后数；其余兜底', () => {
    expect(pullFailText('diverged', '', { ahead: 2, behind: 3 }))
      .toBe('本地与远端已分叉（领先 2 · 落后 3），需人工处理，不会自动合并')
    expect(pullFailText('ahead', '', { ahead: 4 })).toBe('本地有未推送的提交（领先 4），请先推送')
    expect(pullFailText('no_remote_branch', '远端还没有可拉取的分支')).toBe('远端还没有可拉取的分支')
  })
})

describe('deriveRepoName', () => {
  it('应用名 → 合法仓库名；非法 / 过短回落到 app-repo；超长截断', () => {
    expect(deriveRepoName('My App')).toBe('my-app')
    expect(deriveRepoName('  Todo_List 2.0 ')).toBe('todo_list-2.0')
    expect(deriveRepoName('应用')).toBe('app-repo')
    expect(deriveRepoName('a')).toBe('app-repo')
    expect(deriveRepoName('')).toBe('app-repo')
    expect(deriveRepoName('-lead')).toBe('lead')
    const long = deriveRepoName('x'.repeat(120))
    expect(long.length).toBeLessThanOrEqual(80)
  })
})

describe('autoPushConfirmText', () => {
  it('确认卡正文含仓库地址（去协议），不含无关信息', () => {
    const text = autoPushConfirmText({ url: 'https://gitee.com/u/r.git', sha: 'abc' })
    expect(text).toContain('gitee.com/u/r.git')
    expect(text).toContain('每轮收口自动推')
  })
})
