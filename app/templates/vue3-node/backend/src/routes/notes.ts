// HTTP 边界：入参归一、状态码、调 service。SQL 在 ../repositories/，业务规则在 ../services/。
//
// 它是给 AI 的写法样板：
// - 边界只收**形状**：把 unknown 归一成 string、把路径参数验成合法 id；语义校验（trim/列宽/存在性）
//   一概不做，那是 service 的职责——同一份校验抄两处，早晚改漏一处；
// - 业务错误不在这里捕获：service 抛 AppError，index.ts 的统一错误出口把它翻译成状态码与
//   {"error": ...}（Express 5 会把 async handler 的 rejection 自动转给错误中间件）；
// - 本文件里不许出现 SQL：需要新查询时去 repositories/ 加，路由只消费它的结果。
import { Router } from 'express'
import { AppError } from '../errors.js'
import * as notes from '../services/notes.js'

export const notesRouter = Router()

notesRouter.get('/', async (_req, res) => {
  res.json(await notes.listNotes())
})

notesRouter.get('/:id', async (req, res) => {
  const id = Number(req.params.id)
  if (!Number.isInteger(id) || id <= 0) {
    // 路径参数的形状在边界挡：放过去只会变成 PG 的 22P02，再被兜成 500
    throw new AppError(400, 'id 必须是正整数')
  }
  res.json(await notes.getNote(String(id)))
})

notesRouter.post('/', async (req, res) => {
  const body = req.body as { title?: unknown } | undefined
  const title = typeof body?.title === 'string' ? body.title : ''
  res.status(201).json(await notes.createNote(title))
})
