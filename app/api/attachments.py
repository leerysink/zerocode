"""聊天附件上传/读取。

上传走原始字节（不引入 python-multipart）；类型以魔数为准，不信任客户端声明。
"""
from urllib.parse import quote

import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy import text

from app.services import app_service, attachment_service as att

logger = logging.getLogger(__name__)

router = APIRouter()


async def _session_access(request: Request, session_id: int) -> str | None:
    """会话级判权单点（ADR-0102）：附件按「所聊会话的可见性」判，
    读写权限判定走 `app_service.session_access`，不在本模块另拼归属查询。"""
    return await app_service.session_access(
        request.app.state.session_factory, session_id, request.state.actor["id"])


@router.post("/api/sessions/{session_id}/attachments", status_code=201)
async def upload_attachment(request: Request, session_id: int, filename: str = ""):
    uid = request.state.actor["id"]
    sf = request.app.state.session_factory
    async with sf() as s:
        access = await _session_access(request, session_id)
        if access is None:
            raise HTTPException(404, "会话不存在")
        if access != "full":
            # 上传要求会话全权（ADR-0102）：旁观会话（watch）→ 403
            raise HTTPException(403, "共享旁观为只读")

    # 类型不再准入（ADR-0076 决策 1）：先按较大档收字节，拿到头部才能用魔数定档。
    # 这个顺序是刻意的——图片的 5MB 闸因此是后置的，别当 bug 挪到流式循环里。
    chunks, total = [], 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > att.MAX_FILE_BYTES:
            raise HTTPException(413, f"单个文件不能超过 {att.fmt_size(att.MAX_FILE_BYTES)}")
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise HTTPException(400, "文件内容为空")

    mime = att.sniff_image_mime(data[:32]) or att.FILE_MIME
    kind = att.kind_for_mime(mime)
    if len(data) > att.max_bytes_for(kind):
        raise HTTPException(
            413, f"单个{att.kind_noun(kind)}不能超过 {att.fmt_size(att.max_bytes_for(kind))}")
    total_limit = att.total_bytes_for(kind)
    if total_limit is not None:
        staged = await att.staged_bytes(sf, session_id, kind)
        if staged + len(data) > total_limit:
            raise HTTPException(413, "单条消息图片合计不能超过 10MB")

    try:
        return await att.create_attachment(
            sf, uid, session_id, att.safe_filename(filename, mime), data, mime)
    except att.AttachmentError as e:
        raise HTTPException(e.status_code, str(e))
    except OSError:
        # 只记日志，不回显：OSError 文案带数据区绝对路径，泄露给 owner 也无必要
        logger.exception("附件落盘失败 session=%s", session_id)
        raise HTTPException(500, "数据区不可写，请稍后重试")


@router.get("/api/attachments/{attachment_id}")
async def get_attachment(request: Request, attachment_id: int):
    sf = request.app.state.session_factory
    async with sf() as s:
        row = (await s.execute(text(
            "SELECT a.storage_path, a.mime, a.filename, a.kind, a.session_id "
            "FROM message_attachment a WHERE a.id=:i"), {"i": attachment_id})).mappings().first()
        role = await _session_access(request, row["session_id"]) if row else None
    if not row or role is None:
        raise HTTPException(404, "附件不存在")
    path = att.resolve_storage_path(row["storage_path"])
    if path is None or not path.is_file():
        raise HTTPException(404, "附件不存在")
    # 只有图片附件允许同源 inline：文件附件（html / svg 等）按真实类型回显就是
    # 同域存储型 XSS——读取侧对被共享者开放，见 ADR-0076 决策 4。
    is_image = row["kind"] == att.KIND_IMAGE
    media_type = row["mime"] if is_image else att.FILE_MIME
    mode = "inline" if is_image else "attachment"
    disposition = f"{mode}; filename*=UTF-8''{quote(row['filename'])}"
    return FileResponse(
        path, media_type=media_type,
        headers={
            "Content-Disposition": disposition,
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=31536000, immutable",
        })
