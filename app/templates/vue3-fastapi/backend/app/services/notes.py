"""demo_notes 的业务规则层：语义校验、编排数据访问、把「查不到」翻成对人有用的错误。

分工口径（与平台契约一致）：入参的**形状**（是不是字符串、多长）在路由的入参模型上挡；
**语义**（trim 后是否为空）在这里挡——pydantic 判不了 trim，这一层是它唯一的守门人。
这层不 import FastAPI、不写 SQL：前者让它能在不带 HTTP 的测试里直接跑，后者让换表不动业务。
"""
from app.core.errors import BizError
from app.repositories import notes as notes_repo

TITLE_MAX = 200   # 与 schema/schema.sql 的列宽同源；改列宽时两处一起改


async def list_notes(limit: int = 100) -> list[dict]:
    return await notes_repo.list_notes(limit)


async def get_note(note_id: int) -> dict:
    note = await notes_repo.get_note(note_id)
    if note is None:
        # 「不存在」必须在 service 层表态：路由只认形状，repository 只认行——
        # 三层都装看不见，客人拿到的就是一个 500 或一个空对象
        raise BizError(404, "笔记不存在")
    return note


async def create_note(title: str) -> dict:
    cleaned = (title or "").strip()
    if not cleaned:
        raise BizError(400, "title 不能为空（纯空白也不行）")
    if len(cleaned) > TITLE_MAX:
        raise BizError(400, f"title 最长 {TITLE_MAX} 字")
    return await notes_repo.insert_note(cleaned)
