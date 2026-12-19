import { describe, expect, it } from 'vitest'
import {
  cardStackTag, compDrafts, compPayload, compProblems, compReportLines, confirmCount,
  connectionPayload, connectionProblems, createPayload, draftRows, emptyComp, emptyCompConn,
  emptyConn, engineOf, formatBytes, isBuiltinEngine, isImported, preflightLines, sameTarget,
  skippedGroups, targetKey,
  validateDraft,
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

// ---------- 外部直连的连接表单（票 010-E / ADR-0084）----------

function conn(over = {}) {
  return { ...emptyConn(), host: '10.0.0.5', port: '5432', database: 'orders_dev',
    user: 'ro', ...over }
}

describe('targetKey / sameTarget', () => {
  it('三元组一致才算同库，且大小写与尾点不算差异', () => {
    expect(targetKey(conn({ host: 'DB.Internal.' })))
      .toBe(targetKey(conn({ host: 'db.internal' })))
    expect(sameTarget(conn({ database: 'a' }), conn({ database: 'a' }))).toBe(true)
  })

  it('同库名但不同实例是合法场景，不许误拒（后端 ADR-0084 决策 3 同口径）', () => {
    expect(sameTarget(conn({ host: 'h1' }), conn({ host: 'h2' }))).toBe(false)
  })

  it('端口缺省按引擎补默认值，MySQL 与 PG 默认端口不同', () => {
    expect(targetKey(conn({ port: '', engine: 'postgres', database: 'a' })))
      .toBe(targetKey(conn({ port: 5432, database: 'a' })))
    expect(sameTarget(
      conn({ port: '', engine: 'mysql' }), conn({ port: 3306, engine: 'mysql' }))).toBe(true)
    expect(sameTarget(
      conn({ port: '', engine: 'postgres' }), conn({ port: 3306, engine: 'mysql' }))).toBe(false)
  })

  it('地址没填时不判同库（必填项另有报错，不该叠一条误导）', () => {
    expect(sameTarget(conn({ host: '' }), conn({ host: '' }))).toBe(false)
  })
})

describe('connectionProblems', () => {
  it('齐备且不同库时无问题', () => {
    expect(connectionProblems(
      { dev: conn(), prod: conn({ database: 'orders_prod' }) },
      { dev: 'p1', prod: 'p2' })).toEqual([])
  })

  it('缺字段与缺口令都报，且报的是看得懂的说法', () => {
    const bad = connectionProblems(
      { dev: conn({ database: '' }), prod: conn({ database: 'p', host: 'h2' }) },
      { dev: 'p1', prod: '' })
    expect(bad.join('；')).toContain('库名')
    expect(bad.join('；')).toContain('口令')
  })

  it('同库立刻报——这是全流程唯一能造成不可逆损失的一条，不等后端', () => {
    const bad = connectionProblems(
      { dev: conn(), prod: conn() }, { dev: 'p1', prod: 'p2' })
    expect(bad.join('；')).toContain('同一个库')
  })

  it('端口非数字要拦住（否则提交后被后端 400 打回，用户看不到是哪个框）', () => {
    const bad = connectionProblems(
      { dev: conn({ port: 'abc' }), prod: conn({ port: '5433', database: 'p', host: 'h2' }) },
      { dev: 'p1', prod: 'p2' })
    expect(bad.join('；')).toContain('端口')
  })
})

describe('connectionPayload', () => {
  it('载荷里没有口令，口令单独走 db_passwords', () => {
    const got = connectionPayload({ dev: conn(), prod: conn({ database: 'p' }) },
      { dev: 's3cr3t', prod: 'p2' })
    expect(JSON.stringify(got.dbs)).not.toContain('s3cr3t')
    expect(got.db_passwords.dev).toBe('s3cr3t')
  })

  it('空串字段被丢掉，白名单外的键不会带过去', () => {
    const got = connectionPayload({
      dev: { ...conn(), container_port: '', password: 'nope', note: 'x' },
      prod: conn({ database: 'p', host: 'h2' }),
    }, { dev: 'a', prod: 'b' })
    expect('container_port' in got.dbs.dev).toBe(false)
    expect('password' in got.dbs.dev).toBe(false)
    expect('note' in got.dbs.dev).toBe(false)
    expect(got.dbs.dev.engine).toBe('postgres')
  })
})

describe('createPayload 的库模式载荷', () => {
  it('平台托管档不带 dbs/db_passwords（后端按缺省走平台库）', () => {
    const got = createPayload({ probeId: 't', name: 'n', slug: 's', draft: {} })
    expect(got).not.toHaveProperty('dbs')
    expect(got).not.toHaveProperty('db_passwords')
  })

  it('外部直连带上两个库的描述，且载荷里搜不到口令', () => {
    const got = createPayload({
      probeId: 't', name: 'n', slug: 's', draft: {}, dbMode: 'external',
      conns: { dev: conn(), prod: conn({ database: 'p', host: 'h2' }) },
      passwords: { dev: 'pw1', prod: 'pw2' },
    })
    expect(got.db_mode).toBe('external')
    expect(got.dbs.dev.database).toBe('orders_dev')
    // 口令只在 db_passwords 这一个键里；dbs 会原样进 app.json（工作区里 AI 读得到）
    expect(JSON.stringify(got.dbs)).not.toContain('pw1')
    expect(JSON.stringify(got.dbs)).not.toContain('pw2')
    expect(got.db_passwords.dev).toBe('pw1')
  })
})

describe('preflightLines', () => {
  const report = {
    ok: false,
    message: 'dev 侧的库预检没通过（来源没放开，应用容器这一侧）',
    fix: '在 pg_hba.conf 里放开容器出口地址；平台不会代你执行',
    host: { dev: { ok: true, layer: 'handshake' }, prod: { ok: true, layer: 'handshake' } },
    container: { dev: { ok: false, layer: 'handshake', reason: 'source', detail: 'no pg_hba entry' },
                 prod: { ok: true, layer: 'handshake' } },
  }

  it('摘要、修法与四条分侧结果都要在（少一侧就等于把宿主结论冒充容器结论）', () => {
    const rows = preflightLines(report)
    expect(rows[0].kind).toBe('summary')
    expect(rows.some((r) => r.kind === 'fix')).toBe(true)
    const probes = rows.filter((r) => r.kind === 'probe')
    expect(probes.length).toBe(4)
    expect(probes.map((p) => `${p.env}/${p.label}/${p.ok}`)).toEqual(
      ['dev/平台进程/true', 'prod/平台进程/true', 'dev/应用容器/false', 'prod/应用容器/true'])
  })

  it('失败的行要带原因与原文，不然用户只知道「不行」', () => {
    const bad = preflightLines(report).find((r) => r.kind === 'probe' && !r.ok)
    expect(bad.text).toContain('source')
    expect(bad.text).toContain('no pg_hba entry')
  })

  it('没有报告时返回空数组（未预检不许渲染出一屏假绿）', () => {
    expect(preflightLines(null)).toEqual([])
  })
})

describe('外部组件表单（票 005/006）', () => {
  it('compDrafts 从读面恢复两侧连接，口令永远从空开始（只写不读）', () => {
    const comps = {
      mq: {
        dev: { engine: 'rabbitmq', host: '10.0.0.5', port: 5672, user: 'app',
          vhost: '/dev', container_host: 'mq-dev.internal' },
        prod: { engine: 'rabbitmq', host: '10.0.1.5', port: 5672, user: 'app',
          vhost: '/prod', container_host: 'mq-prod.internal' },
      },
    }
    const drafts = compDrafts(comps, { mq: { dev: true, prod: false } })
    expect(drafts).toHaveLength(1)
    expect(drafts[0].name).toBe('mq')
    expect(drafts[0].dev.host).toBe('10.0.0.5')
    expect(drafts[0].dev.vhost).toBe('/dev')
    expect(drafts[0].passwords).toEqual({ dev: '', prod: '' })
    expect(drafts[0].hasPassword).toEqual({ dev: true, prod: false })
  })

  it('compPayload 口令不进 comps，只把非空口令放进 comp_passwords（留空=不改）', () => {
    const d = emptyComp()
    d.name = 'mq'
    d.dev.host = ' 10.0.0.5 '
    d.dev.vhost = '/dev'
    d.prod.host = '10.0.1.5'
    d.prod.vhost = '/prod'
    d.passwords.dev = 'secret'
    const { comps, comp_passwords } = compPayload([d])
    expect(comps.mq.dev).toEqual({
      host: '10.0.0.5', port: 5672, vhost: '/dev',
      container_host: 'host.docker.internal', engine: 'rabbitmq',
    })
    expect(JSON.stringify(comps)).not.toContain('secret')
    expect(comp_passwords).toEqual({ mq: { dev: 'secret' } })
  })

  it('compProblems 拦缺名 / 缺地址 / 端口非数字 / 重名', () => {
    const bad = emptyComp()
    expect(compProblems([bad])).toContain('每个外部组件都要有名字')
    bad.name = 'mq'
    bad.dev.host = ''
    bad.dev.port = 'abc'
    const ps = compProblems([bad])
    expect(ps.some((p) => p.includes('dev 侧缺少地址'))).toBe(true)
    expect(ps.some((p) => p.includes('端口要是数字'))).toBe(true)
    const two = [emptyComp(), emptyComp()].map((d) => ({ ...d, name: 'dup', dev: { ...d.dev, host: '1.1.1.1' }, prod: { ...d.prod, host: '2.2.2.2' } }))
    expect(compProblems(two).some((p) => p.includes('组件名重复'))).toBe(true)
  })

  it('隔离单位字段跟着引擎走（mongodb → database，kafka → 无）', () => {
    expect(Object.keys(emptyCompConn('mongodb'))).toContain('database')
    expect(Object.keys(emptyCompConn('kafka'))).not.toContain('vhost')
    expect(Object.keys(emptyCompConn('rabbitmq'))).toContain('vhost')
  })

  it('自定义引擎：engineOf 未知值回退成自定义形状（不错染成第一个内置）', () => {
    const e = engineOf('ollama')
    expect(e.isoKey).toBe('')
    expect(e.port).toBe('')
    expect(e.label).toBe('自定义')
    expect(engineOf('custom').value).toBe('custom')
    expect(isBuiltinEngine('ollama')).toBe(false)
    expect(isBuiltinEngine('rabbitmq')).toBe(true)
  })

  it('自定义引擎连接草稿：无默认端口、无隔离字段', () => {
    const c = emptyCompConn('custom')
    expect(c.port).toBe('')
    expect(c).not.toHaveProperty('vhost')
    expect(c).not.toHaveProperty('database')
  })

  it('compDrafts 恢复自定义引擎：标识回填、端口用已存值、不冒隔离字段', () => {
    const comps = {
      cache: {
        dev: { engine: 'ollama', host: '10.0.0.11', port: 11434, user: 'app',
          container_host: 'host.docker.internal' },
        prod: { engine: 'ollama', host: '10.0.1.11', port: 11434, user: 'app',
          container_host: 'host.docker.internal' },
      },
    }
    const [d] = compDrafts(comps, {})
    expect(d.engine).toBe('ollama')
    expect(d.dev.port).toBe('11434')
    expect(d.dev).not.toHaveProperty('vhost')
    const { comps: out } = compPayload([d])
    expect(out.cache.dev.engine).toBe('ollama')
    expect(out.cache.dev.port).toBe(11434)
  })

  it('compProblems：自定义引擎拦未填标识 / 非法形状 / 缺端口；内置不受影响', () => {
    const d = emptyComp()
    d.name = 'cache'
    d.engine = 'custom'
    d.dev.host = '1.1.1.1'
    d.prod.host = '2.2.2.2'
    d.dev.port = '11434'
    d.prod.port = '11434'
    expect(compProblems([d]).some((p) => p.includes('没填引擎标识'))).toBe(true)
    d.engine = 'Ollama'
    expect(compProblems([d]).some((p) => p.includes('引擎标识非法'))).toBe(true)
    d.engine = 'ollama'
    d.dev.port = ''
    expect(compProblems([d]).some((p) => p.includes('缺端口'))).toBe(true)
    d.dev.port = '11434'
    expect(compProblems([d])).toEqual([])
    const builtin = emptyComp()
    builtin.name = 'mq'
    builtin.dev.host = '1.1.1.1'
    builtin.prod.host = '2.2.2.2'
    builtin.dev.port = ''
    expect(compProblems([builtin])).toEqual([])   // 内置引擎缺端口仍靠默认值放行
  })

  it('compReportLines 把分侧预检行拼成可读文本', () => {
    const rows = compReportLines({
      ok: false, message: '组件 mq 的 dev 侧预检没通过', fix: '核对地址',
      host: { dev: { ok: true, layer: 'tcp' } },
      container: { dev: { ok: false, layer: 'tcp', reason: 'container_address', detail: 'refused' } },
    })
    expect(rows[0].text).toContain('mq')
    expect(rows.some((r) => r.text.includes('dev · 应用容器'))).toBe(true)
  })
})
