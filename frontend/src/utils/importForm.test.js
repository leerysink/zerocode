import { describe, expect, it } from 'vitest'
import {
  cardStackTag, confirmCount, createPayload, draftRows, formatBytes, isImported,
  skippedGroups, validateDraft,
} from './importForm.js'

describe('cardStackTag', () => {
  it('存量应用保持原样（标签格式是既有约定，不顺手改）', () => {
    expect(cardStackTag({ scale: 'large', stack: 'vue3-springboot' })).toBe('大型 · vue3-springboot')
    expect(cardStackTag({ scale: 'small', stack: 'vue3-fastapi' })).toBe('小型 · vue3-fastapi')
  })

  it('导入应用不再渲染「imported · imported」', () => {
    // 导入应用的 scale 与 stack 两个字段同值，照存量模板拼就是重复且无信息量
    const got = cardStackTag({ scale: 'imported', stack: 'imported' })
    expect(got).toBe('导入的外部项目')
    expect(got).not.toContain('imported')
  })

  it('字段缺失时不炸出 undefined，也不留悬空分隔符', () => {
    expect(cardStackTag({})).toBe('小型')
    expect(cardStackTag(undefined)).toBe('小型')
  })
})

describe('isImported', () => {
  it('只认 stack，不看 origin（origin 是来源事实，stack 才是能力分派的依据）', () => {
    expect(isImported({ stack: 'imported', origin: 'import:zip' })).toBe(true)
    expect(isImported({ stack: 'vue3-fastapi', origin: null })).toBe(false)
    // 商店安装的应用带 origin，但它仍是自建形态的栈，能力不许被这条误伤
    expect(isImported({ stack: 'vue3-springboot', origin: 'store:12' })).toBe(false)
    expect(isImported(undefined)).toBe(false)
  })
})

const DRAFT = {
  services: [
    { name: 'backend', context: 'backend', expose: false, container_port: 8000,
      dev_mode: 'mount', health: ['/api/health'], needs_confirm: ['command'] },
    { name: 'frontend', context: 'frontend', expose: true, container_port: 80,
      dev_mode: 'mount', health: ['/'], needs_confirm: [] },
  ],
  infra: [{ name: 'appredis', image: 'redis:7-alpine', needs_confirm: ['image', 'version'] }],
  sql: [{ path: 'db/init.sql', bytes: 10 }],
  skipped: [],
}

describe('skippedGroups', () => {
  it('按处置原因分组，三类都给全键', () => {
    const got = skippedGroups([
      { path: 'node_modules/x', kind: 'artifact' },
      { path: '.env', kind: 'secret' },
      { path: 'app.json', kind: 'reserved' },
    ])
    expect(got.artifact).toHaveLength(1)
    expect(got.secret).toHaveLength(1)
    expect(got.reserved).toHaveLength(1)
  })

  it('未知 kind 归入产物组，不丢条目', () => {
    const got = skippedGroups([{ path: 'weird', kind: 'whatever' }])
    expect(got.artifact).toEqual([{ path: 'weird', kind: 'whatever' }])
  })

  it('空输入也给三组，模板可以无条件取用', () => {
    expect(skippedGroups()).toEqual({ artifact: [], secret: [], reserved: [] })
  })
})

describe('draftRows', () => {
  it('入口服务排最前', () => {
    expect(draftRows(DRAFT).map((r) => r.name)).toEqual(['frontend', 'backend', 'appredis'])
  })

  it('基础设施行走镜像列而不是源码目录列', () => {
    const row = draftRows(DRAFT).find((r) => r.kind === 'infra')
    expect(row.context).toBe('redis:7-alpine')
    expect(row.devMode).toBe('—')
  })

  it('行 key 带类型前缀，服务与基础设施重名也不会撞 key', () => {
    const rows = draftRows({ services: [{ name: 'x', context: 'x', expose: true }],
                             infra: [{ name: 'x', image: 'i' }] })
    expect(rows.map((r) => r.key)).toEqual(['svc:x', 'infra:x'])
  })

  it('未声明健康路径时给的是缺省说明，不是空白格', () => {
    const rows = draftRows({ services: [{ name: 'a', context: 'a', expose: true }] })
    expect(rows[0].health).toContain('缺省')
  })
})

describe('confirmCount', () => {
  it('服务与基础设施的待确认字段一起算', () => {
    expect(confirmCount(DRAFT)).toBe(3)   // backend.command + appredis 两项
  })

  it('空草稿是 0 而不是 NaN', () => {
    expect(confirmCount(null)).toBe(0)
    expect(confirmCount({})).toBe(0)
  })
})

describe('validateDraft', () => {
  const ok = { name: '订单中心', slug: 'order' }

  it('完整草稿没有问题', () => {
    expect(validateDraft(DRAFT, ok)).toEqual([])
  })

  it('缺名称与非法 slug 都报', () => {
    const problems = validateDraft(DRAFT, { name: '  ', slug: 'Bad_Slug' })
    expect(problems.some((p) => p.includes('名称'))).toBe(true)
    expect(problems.some((p) => p.includes('标识'))).toBe(true)
  })

  it('没有服务时给出可执行的下一步，而不是「校验失败」', () => {
    expect(validateDraft({ services: [] }, ok).join()).toContain('补全清单')
  })

  it('零入口与多入口都拦：清单校验要求入口恰好一个', () => {
    expect(validateDraft({ services: [{ name: 'a', context: 'a' }] }, ok).join())
      .toContain('入口服务')
    const two = { services: [{ name: 'a', context: 'a', expose: true },
                             { name: 'b', context: 'b', expose: true }] }
    const problems = validateDraft(two, ok)
    expect(problems.join()).toContain('入口服务只能有一个')
    expect(problems.join()).toContain('a、b')
  })

  it('服务重名要报——它是 compose 的服务键，撞了就是后者覆盖前者', () => {
    const dup = { services: [{ name: 'a', context: 'a', expose: true },
                             { name: 'a', context: 'b' }] }
    expect(validateDraft(dup, ok).join()).toContain('服务名重复')
  })

  it('缺源码目录要指名是哪个服务', () => {
    const bad = { services: [{ name: 'gateway', context: '', expose: true }] }
    expect(validateDraft(bad, ok).join()).toContain('gateway')
  })
})

describe('createPayload', () => {
  it('剥掉 needs_confirm：那是向导的提示位，不是清单事实', () => {
    const got = createPayload({ probeId: 't1', name: ' 订单中心 ', slug: 'order', draft: DRAFT })
    expect(got.services.map((s) => s.name).sort()).toEqual(['backend', 'frontend'])
    expect(got.services.every((s) => !('needs_confirm' in s))).toBe(true)
    expect(got.infra.every((i) => !('needs_confirm' in i))).toBe(true)
  })

  it('键名保持 snake_case，与 zc-app/2 清单同一套', () => {
    const got = createPayload({ probeId: 't1', name: 'n', slug: 's', draft: DRAFT })
    expect(got.services[0]).toHaveProperty('container_port')
    expect(got.services[0]).toHaveProperty('dev_mode')
    expect(got).toHaveProperty('probe_id')
  })

  it('名称去首尾空格，slug 原样（后端还会再判一次）', () => {
    expect(createPayload({ probeId: 't', name: ' 名字 ', slug: 'x1', draft: {} }).name).toBe('名字')
  })

  it('未选数据库模式时落 null，不落 undefined 让后端分不出「没填」和「填了空」', () => {
    expect(createPayload({ probeId: 't', name: 'n', slug: 's', draft: {} }).db_mode).toBeNull()
  })

  it('载荷里没有 sql 相关键：平台不从导入包里挑一份 SQL 去执行（ADR-0083）', () => {
    const got = createPayload({ probeId: 't1', name: 'n', slug: 's', draft: DRAFT })
    expect(got).not.toHaveProperty('sql')
    expect(got).not.toHaveProperty('sql_file')
    expect(Object.keys(got).sort()).toEqual(['db_mode', 'infra', 'name', 'probe_id', 'services', 'slug'])
  })
})

describe('formatBytes', () => {
  it.each([[0, '0 B'], [999, '999 B'], [2048, '2 KB'], [5 * 1024 * 1024, '5 MB'],
    [1536, '1.5 KB']])('%i → %s', (n, want) => {
    expect(formatBytes(n)).toBe(want)
  })

  it('非数字不炸成 NaN B', () => {
    expect(formatBytes(undefined)).toBe('0 B')
  })
})
