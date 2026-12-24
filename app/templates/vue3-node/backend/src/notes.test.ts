// 后端用例样板：`run_check(preset=backend_test)` 跑的就是 `npm test`（= vitest run）。
//
// 这里示范本栈最该被钉住的一条红线：**入参只走 $1/$2 占位符，永不进 SQL 文本**。
// 做法是把 db.js 换成探针，断言「发出去的 SQL 长什么样、参数有没有与文本分离」——
// 不起真库也能挡住注入形状的回归。要验真实落库行为时，照 vue3-fastapi 栈的样板再补一条
// 打到 dev 库的用例（dev-compose 里 backend 会等 migrate 跑完，库是真实建好表的库）。
//
// 分层后探针替的是 repositories/ 依赖的 db.js：路由 → service → repository 全链照跑，
// 只有连接这一层是假的，所以 400/404 的语义校验与状态码翻译都会被真实走到。
import type { Server } from 'node:http'
import type { AddressInfo } from 'node:net'
import express, { type NextFunction, type Request, type Response } from 'express'
import { afterAll, beforeAll, expect, it, vi } from 'vitest'
import { toHttpError } from './errors.js'
import { notesRouter } from './routes/notes.js'

const probe = vi.hoisted(() => ({
  calls: [] as Array<{ sql: string; params: unknown[] }>,
  list: [] as Array<Record<string, unknown>>,
  byId: null as Record<string, unknown> | null,
}))

vi.mock('./db.js', () => ({
  requireDb: () => ({
    any: async (sql: string, params: unknown[] = []) => {
      probe.calls.push({ sql, params })
      return probe.list
    },
    oneOrNone: async (sql: string, params: unknown[] = []) => {
      probe.calls.push({ sql, params })
      return probe.byId
    },
    one: async (sql: string, params: unknown[] = []) => {
      probe.calls.push({ sql, params })
      return { id: '9', title: String(params[0] ?? ''), created_at: new Date().toISOString() }
    },
  }),
  db: null,
}))

const app = express()
app.use(express.json())
app.use('/notes', notesRouter)
// 与 index.ts 同一份形状映射：错误中间件替身只做搬运，判定来自 toHttpError
app.use((err: unknown, _req: Request, res: Response, _next: NextFunction) => {
  const { status, body } = toHttpError(err)
  res.status(status).json(body)
})

let server: Server
let base = ''

beforeAll(async () => {
  server = app.listen(0)
  await new Promise<void>((resolve) => server.once('listening', () => resolve()))
  base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`
})

afterAll(() => server?.close())

it('列表接口回真实行形状', async () => {
  probe.list = [{ id: '1', title: '欢迎使用', created_at: new Date().toISOString() }]
  const res = await fetch(`${base}/notes`)
  expect(res.status).toBe(200)
  const rows = await res.json() as Array<Record<string, unknown>>
  expect(rows.length).toBe(1)
  expect(Object.keys(rows[0])).toEqual(['id', 'title', 'created_at'])
})

it('空标题被 service 挡下，一次库都不碰', async () => {
  const before = probe.calls.length
  const res = await fetch(`${base}/notes`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ title: '   ' }),
  })
  expect(res.status).toBe(400)
  expect(await res.json()).toMatchObject({ error: 'title 不能为空' })
  expect(probe.calls.length).toBe(before)
})

it('入参进 params 数组，SQL 文本里不出现它', async () => {
  const title = "拼串试试'; DROP TABLE demo_notes; --"
  const res = await fetch(`${base}/notes`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ title }),
  })
  expect(res.status).toBe(201)
  const call = probe.calls.at(-1)
  expect(call?.sql).toContain('VALUES ($1)')
  expect(call?.params).toEqual([title])
  expect(call?.sql).not.toContain('DROP TABLE')
})

it('不存在的 id 回 404 而不是 500', async () => {
  probe.byId = null
  const res = await fetch(`${base}/notes/999`)
  expect(res.status).toBe(404)
  expect(await res.json()).toMatchObject({ error: '笔记不存在' })
})

it('形状不对的 id 在边界就被挡下', async () => {
  const before = probe.calls.length
  const res = await fetch(`${base}/notes/not-a-number`)
  expect(res.status).toBe(400)
  expect(probe.calls.length).toBe(before)   // 库一次都不碰：坏 id 不会变成 PG 的 22P02 再兜成 500
})
