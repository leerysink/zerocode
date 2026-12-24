// demo_notes 的业务规则层：语义校验、编排数据访问、把「查不到」翻成对人有用的错误。
//
// 分工口径：入参的**形状**（是不是字符串）在路由边界归一；**语义**（trim 后是否为空、列宽）
// 在这里挡——边界归一不了语义，这一层是它唯一的守门人。这层不 import Express、不写 SQL：
// 前者让它能在不起服务的测试里直接跑，后者让换表不动业务。
import { AppError } from '../errors.js'
import * as repo from '../repositories/notes.js'

export const TITLE_MAX = 200   // 与 schema/schema.sql 的列宽同源；改列宽时两处一起改

export async function listNotes(limit = 100) {
  return repo.listNotes(limit)
}

export async function getNote(id: string) {
  const note = await repo.getNote(id)
  if (!note) {
    // 「不存在」必须在 service 层表态：路由只认形状，repository 只认行——
    // 三层都装看不见，客人拿到的就是一个 500 或一个空对象
    throw new AppError(404, '笔记不存在')
  }
  return note
}

export async function createNote(titleRaw: string) {
  const title = titleRaw.trim()
  if (!title) {
    throw new AppError(400, 'title 不能为空')
  }
  if (title.length > TITLE_MAX) {
    throw new AppError(400, `title 最长 ${TITLE_MAX} 字`)
  }
  return repo.insertNote(title)
}
