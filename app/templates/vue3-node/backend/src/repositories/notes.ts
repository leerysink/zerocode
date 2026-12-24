// demo_notes 的数据访问层：SQL 只住这里，表结构的权威在 ../schema/schema.sql（写查询前先读它）。
//
// 这一层只做「取数/写数 + 行形状」，不做业务判断——查不到就返回 null，「不存在」该怎么对客人说
// 是 ../services/ 的事。取连接只走 ../db.js 的 requireDb()（全工程唯一的连接入口）。
import { requireDb } from '../db.js'

export interface NoteRow {
  id: string
  title: string
  created_at: Date
}

const LIST_SQL = 'SELECT id, title, created_at FROM demo_notes ORDER BY id DESC LIMIT $1'
const GET_SQL = 'SELECT id, title, created_at FROM demo_notes WHERE id = $1'
const INSERT_SQL = 'INSERT INTO demo_notes (title) VALUES ($1) RETURNING id, title, created_at'

export async function listNotes(limit = 100): Promise<NoteRow[]> {
  return requireDb().any<NoteRow>(LIST_SQL, [limit])
}

export async function getNote(id: string): Promise<NoteRow | null> {
  return requireDb().oneOrNone<NoteRow>(GET_SQL, [id])
}

export async function insertNote(title: string): Promise<NoteRow> {
  // one 而不是 any：RETURNING 恰好一行，行数不对就该炸，别把「写失败但没报错」漏给调用方
  return requireDb().one<NoteRow>(INSERT_SQL, [title])
}
