"""demo_notes 的数据访问层：SQL 只住这里，表结构的权威在 `schema/schema.sql`（写查询前先读它）。

这一层的约定：
- 只做「取数/写数 + 行→字典」，不做业务判断——查不到就返回 None，"不存在"该怎么对客人说是
  services/ 的事；
- SQL 一律具名参数（:name），字符串永不进 SQL 文本，拼接就是注入的入口；
- 单条写显式 commit；将来一个接口要写多张表时，把整段事务收进同一个函数，别让半截状态漏出去。
"""
from sqlalchemy import text

from app.core.db import Session

_LIST_SQL = text("SELECT id, title, created_at FROM demo_notes ORDER BY id DESC LIMIT :limit")
_GET_SQL = text("SELECT id, title, created_at FROM demo_notes WHERE id = :id")
_INSERT_SQL = text(
    "INSERT INTO demo_notes (title) VALUES (:title) RETURNING id, title, created_at")


async def list_notes(limit: int = 100) -> list[dict]:
    async with Session() as s:
        rows = (await s.execute(_LIST_SQL, {"limit": limit})).mappings().all()
    return [dict(r) for r in rows]


async def get_note(note_id: int) -> dict | None:
    async with Session() as s:
        row = (await s.execute(_GET_SQL, {"id": note_id})).mappings().first()
    return dict(row) if row else None


async def insert_note(title: str) -> dict:
    async with Session() as s:
        row = (await s.execute(_INSERT_SQL, {"title": title})).mappings().first()
        await s.commit()
    return dict(row)
