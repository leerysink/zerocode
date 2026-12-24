"""HTTP 边界：入参模型、状态码、调 service。SQL 在 repositories/，业务规则在 services/。

新接口照这个形状加：
- 入参用 pydantic 模型——形状校验（类型、长度）在这里挡，422 由 FastAPI 统一回；
- 业务结论从 service 拿；BizError **不在这里捕获**，main.py 的全局翻译会把它变成对应状态码，
  路由里再 try/except 就是第二套错误口径；
- 路径参数声明成带类型的参数（note_id: int），类型不合法的请求 FastAPI 会替你挡成 422。
"""
from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.services import notes as notes_service

router = APIRouter(tags=["notes"])


class NoteIn(BaseModel):
    # 形状校验在边界：非空与列宽在这里挡（422）；trim 后为空的语义判断在 service（400）
    title: str = Field(min_length=1, max_length=200)


@router.get("/notes")
async def list_notes():
    return await notes_service.list_notes()


@router.get("/notes/{note_id}")
async def get_note(note_id: int):
    return await notes_service.get_note(note_id)


@router.post("/notes")
async def create_note(body: NoteIn):
    return await notes_service.create_note(body.title)
