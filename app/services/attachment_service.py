"""聊天图片附件：落盘、元数据、与消息绑定。

文件存在平台数据区而不是用户工作区——避免污染文件树、应用打包与 source_hash。
"""
import asyncio
import base64
import logging
import re
import shutil
import time
import uuid
from pathlib import Path

from sqlalchemy import bindparam, text as _sql

from app.config import data_dir

logger = logging.getLogger(__name__)

ALLOWED_IMAGE_MIMES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
FILE_MIME = "application/octet-stream"
# 分档（ADR-0076）：魔数命中即图片附件，其余一律文件附件。类型不再作为准入条件。
KIND_IMAGE = "image"
KIND_FILE = "file"
MAX_ATTACHMENTS_PER_MESSAGE = 4
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
MAX_FILES_PER_MESSAGE = 4
MAX_FILE_BYTES = 20 * 1024 * 1024
# 合计预算只约束图片（文件不进上下文，不吃 token）
MAX_MESSAGE_BYTES = 10 * 1024 * 1024
MAX_INLINE_BYTES = 10 * 1024 * 1024
ORPHAN_TTL_HOURS = 24
IMAGE_CHAR_EQUIVALENT = 4000


def kind_for_mime(mime: str) -> str:
    return KIND_IMAGE if mime in ALLOWED_IMAGE_MIMES else KIND_FILE


def max_bytes_for(kind: str) -> int:
    # 读模块全局而非快照常量：测试用 monkeypatch 改上限时这条链路必须跟着变
    return MAX_ATTACHMENT_BYTES if kind == KIND_IMAGE else MAX_FILE_BYTES


def per_message_for(kind: str) -> int:
    return MAX_ATTACHMENTS_PER_MESSAGE if kind == KIND_IMAGE else MAX_FILES_PER_MESSAGE


def total_bytes_for(kind: str) -> int | None:
    return MAX_MESSAGE_BYTES if kind == KIND_IMAGE else None


def kind_noun(kind: str) -> str:
    return "图片" if kind == KIND_IMAGE else "文件"


class AttachmentError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def sniff_image_mime(head: bytes) -> str | None:
    """魔数嗅探：命中即图片 MIME，未命中返回 None（调用方据此归入文件附件）。

    职责已从「准入的闸」变成「分档的判据」——类型以魔数为准、不信任客户端声明，
    但不再有人因为返回 None 被拒（ADR-0076 决策 1）。
    """
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None


def safe_filename(name: str | None, mime: str) -> str:
    base = re.split(r"[\\/]", (name or "").strip())[-1]
    base = re.sub(r"[\x00-\x1f\x7f]", "", base).strip()
    if base in ("", ".", ".."):
        # 文件附件无从得知格式（不判类型），兜底名不带扩展名
        base = ("image" + ALLOWED_IMAGE_MIMES[mime]) if mime in ALLOWED_IMAGE_MIMES else "file"
    return base[:120]


def session_upload_dir(uid: int, session_id: int) -> Path:
    return Path(data_dir()) / "users" / str(uid) / "chat_uploads" / str(session_id)


def resolve_storage_path(storage_path: str) -> Path | None:
    root = Path(data_dir()).resolve()
    p = (root / storage_path).resolve()
    try:
        p.relative_to(root)
    except ValueError:
        return None
    return p


def format_attachment(row) -> dict:
    return {
        "id": row["id"],
        "filename": row["filename"],
        "mime": row["mime"],
        "kind": row["kind"],
        "size_bytes": row["size_bytes"],
        "url": f"/api/attachments/{row['id']}",
    }


def fmt_size(n: int) -> str:
    return f"{n // 1048576}MB" if n >= 1048576 else f"{max(1, n // 1024)}KB"


async def create_attachment(sf, uid: int, session_id: int, filename: str,
                            data: bytes, mime: str) -> dict:
    kind = kind_for_mime(mime)
    limit = max_bytes_for(kind)
    if len(data) > limit:
        raise AttachmentError(f"单个{kind_noun(kind)}不能超过 {fmt_size(limit)}", 413)
    folder = session_upload_dir(uid, session_id)
    folder.mkdir(parents=True, exist_ok=True)
    # 图片用嗅探出的规范扩展名；文件沿用原名后缀（不判类型，但磁盘上留个可读线索）
    ext = ALLOWED_IMAGE_MIMES.get(mime) or Path(filename).suffix[:16]
    disk_name = uuid.uuid4().hex + ext
    path = folder / disk_name
    path.write_bytes(data)
    rel = f"users/{uid}/chat_uploads/{session_id}/{disk_name}"
    try:
        async with sf() as s:
            row = (await s.execute(_sql(
                "INSERT INTO message_attachment "
                "(session_id, filename, mime, kind, size_bytes, storage_path) "
                "VALUES (:sid, :f, :m, :k, :n, :p) "
                "RETURNING id, filename, mime, kind, size_bytes, storage_path"),
                {"sid": session_id, "f": filename, "m": mime, "k": kind,
                 "n": len(data), "p": rel})).mappings().first()
            await s.commit()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return format_attachment(row)


def _count_phrase(kind: str) -> str:
    return "张图片" if kind == KIND_IMAGE else "个文件"


async def staged_bytes(sf, session_id: int, kind: str | None = None) -> int:
    """kind=None 统计全部；传档时只统计该档——文件字节不得挤占图片的合计预算。"""
    stmt = ("SELECT COALESCE(SUM(size_bytes), 0) FROM message_attachment "
            "WHERE session_id=:s AND message_id IS NULL")
    args: dict = {"s": session_id}
    if kind is not None:
        stmt += " AND kind=:k"
        args["k"] = kind
    async with sf() as s:
        return (await s.execute(_sql(stmt), args)).scalar() or 0


def _in_ids(ids: list[int]):
    return bindparam("ids", expanding=True)


async def load_bindable(sf, session_id: int, ids: list[int]) -> list[dict]:
    ids = list(dict.fromkeys(int(i) for i in (ids or [])))
    if not ids:
        return []
    if len(ids) > MAX_ATTACHMENTS_PER_MESSAGE + MAX_FILES_PER_MESSAGE:
        raise AttachmentError(
            f"单条消息最多 {MAX_ATTACHMENTS_PER_MESSAGE} 张图片和 {MAX_FILES_PER_MESSAGE} 个文件")
    async with sf() as s:
        rows = (await s.execute(_sql(
            "SELECT id, filename, mime, kind, size_bytes, storage_path FROM message_attachment "
            "WHERE session_id=:sid AND message_id IS NULL AND id IN :ids")
            .bindparams(_in_ids(ids)), {"sid": session_id, "ids": ids})).mappings().all()
    by_id = {r["id"]: dict(r) for r in rows}
    out, image_total, counts = [], 0, {}
    for i in ids:
        row = by_id.get(i)
        if row is None:
            raise AttachmentError("附件不存在或已被使用")
        kind = row["kind"]
        counts[kind] = counts.get(kind, 0) + 1
        if counts[kind] > per_message_for(kind):
            raise AttachmentError(f"单条消息最多 {per_message_for(kind)} {_count_phrase(kind)}")
        if row["size_bytes"] > max_bytes_for(kind):
            raise AttachmentError(
                f"单个{kind_noun(kind)}不能超过 {fmt_size(max_bytes_for(kind))}", 413)
        path = resolve_storage_path(row["storage_path"])
        if path is None or not path.is_file():
            raise AttachmentError("附件文件缺失，请重新上传")
        if kind == KIND_IMAGE:
            image_total += row["size_bytes"]
        out.append(row)
    if image_total > MAX_MESSAGE_BYTES:
        raise AttachmentError("单条消息图片合计不能超过 10MB", 413)
    return out


async def for_ids(sf, session_id: int, ids: list[int]) -> dict[int, dict]:
    ids = list(dict.fromkeys(int(i) for i in (ids or [])))
    if not ids:
        return {}
    async with sf() as s:
        rows = (await s.execute(_sql(
            "SELECT id, filename, mime, kind, size_bytes FROM message_attachment "
            "WHERE session_id=:sid AND id IN :ids").bindparams(_in_ids(ids)),
            {"sid": session_id, "ids": ids})).mappings().all()
    return {r["id"]: format_attachment(r) for r in rows}


async def for_messages(sf, session_id: int, message_ids: list[int]) -> dict[int, list[dict]]:
    ids = [int(m) for m in message_ids if m is not None]
    if not ids:
        return {}
    async with sf() as s:
        # ORDER BY id 是契约的一部分：气泡里的附件顺序、模型看到的 image_url 顺序、
        # 「较早的图片已省略」文件名列表都由它决定，不能依赖 Postgres 堆顺序
        rows = (await s.execute(_sql(
            "SELECT id, message_id, filename, mime, kind, size_bytes FROM message_attachment "
            "WHERE session_id=:sid AND message_id IN :mids ORDER BY id")
            .bindparams(bindparam("mids", expanding=True)),
            {"sid": session_id, "mids": ids})).mappings().all()
    out: dict[int, list[dict]] = {}
    for r in rows:
        out.setdefault(r["message_id"], []).append(format_attachment(r))
    return out


async def for_llm(sf, message_ids: list[int]) -> dict[int, list[dict]]:
    ids = [int(m) for m in message_ids if m is not None]
    if not ids:
        return {}
    async with sf() as s:
        # 与 for_messages 同序：模型收到的图片顺序必须与气泡一致
        rows = (await s.execute(_sql(
            "SELECT id, message_id, filename, mime, kind, size_bytes, storage_path "
            "FROM message_attachment WHERE message_id IN :mids ORDER BY id")
            .bindparams(bindparam("mids", expanding=True)), {"mids": ids})).mappings().all()
    out: dict[int, list[dict]] = {}
    for r in rows:
        data_url = None
        # 只有图片附件进多模态 part：给 20MB 的 pptx 造 base64 既无意义又撑爆请求
        if r["kind"] == KIND_IMAGE:
            path = resolve_storage_path(r["storage_path"])
            if path is not None and path.is_file():
                data = path.read_bytes()
                data_url = f"data:{r['mime']};base64,{base64.b64encode(data).decode()}"
        item = format_attachment(r)
        item["data_url"] = data_url
        out.setdefault(r["message_id"], []).append(item)
    return out


async def bind_to_message(s, session_id: int, message_id: int, ids: list[int]) -> list[dict]:
    ids = list(dict.fromkeys(int(i) for i in (ids or [])))
    if not ids:
        return []
    rows = (await s.execute(_sql(
        "UPDATE message_attachment SET message_id=:m "
        "WHERE id IN :ids AND session_id=:sid AND message_id IS NULL "
        "RETURNING id, filename, mime, kind, size_bytes").bindparams(_in_ids(ids)),
        {"m": message_id, "ids": ids, "sid": session_id})).mappings().all()
    if len(rows) != len(ids):
        raise ValueError("附件不可用或已被使用")
    by_id = {r["id"]: format_attachment(r) for r in rows}
    return [by_id[i] for i in ids]


def remove_session_dir(uid: int, session_id: int) -> None:
    try:
        shutil.rmtree(session_upload_dir(uid, session_id))
    except FileNotFoundError:
        pass
    except OSError:
        logger.exception("删除会话附件目录失败 uid=%s session=%s", uid, session_id)


def remove_session_dirs(session_id: int, uids) -> None:
    """删除一个会话在全部上传者（多个 uid）名下的附件目录（ADR-0102：多人续聊同一会话）。"""
    for uid in uids:
        remove_session_dir(uid, session_id)


async def cleanup_orphans(sf, ttl_hours: int = ORPHAN_TTL_HOURS) -> int:
    removed = 0
    try:
        async with sf() as s:
            rows = (await s.execute(_sql(
                "DELETE FROM message_attachment WHERE message_id IS NULL "
                "AND created_at < now() - make_interval(hours => :h) "
                "RETURNING storage_path"), {"h": int(ttl_hours)})).mappings().all()
            await s.commit()
        for r in rows:
            path = resolve_storage_path(r["storage_path"])
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    logger.exception("删除孤儿附件文件失败 %s", path)
            removed += 1
    except Exception:
        logger.exception("清理未绑定附件失败")

    try:
        root = Path(data_dir()).resolve() / "users"
        if not root.is_dir():
            return removed
        async with sf() as s:
            live_sessions = set((await s.execute(_sql("SELECT id FROM chat_session"))).scalars().all())
            referenced = set((await s.execute(_sql(
                "SELECT storage_path FROM message_attachment"))).scalars().all())
        cutoff = time.time() - int(ttl_hours) * 3600
        for user_dir in root.iterdir():
            uploads = user_dir / "chat_uploads"
            if not uploads.is_dir():
                continue
            for sess_dir in list(uploads.iterdir()):
                # 逐条目隔离：单个坏目录/坏文件（stat 失败、resolve 越界）只跳过自己。
                # 这些异常若冒到外层，整棵树会停摆到下一个 6h tick，后面的孤儿文件全都清不掉。
                try:
                    if not sess_dir.is_dir():
                        continue
                    try:
                        sid = int(sess_dir.name)
                    except ValueError:
                        sid = None
                    if sid is not None and sid not in live_sessions and sess_dir.stat().st_mtime < cutoff:
                        try:
                            shutil.rmtree(sess_dir)
                            continue
                        except OSError:
                            logger.exception("删除已删会话的附件目录失败 %s", sess_dir)
                    for f in sess_dir.iterdir():
                        try:
                            if not f.is_file():
                                continue
                            rel = f.resolve().relative_to(root).as_posix()
                            rel = f"users/{rel}"
                            if rel in referenced:
                                continue
                            if f.stat().st_mtime >= cutoff:
                                continue
                            try:
                                f.unlink()
                            except OSError:
                                logger.exception("删除无主附件文件失败 %s", f)
                        except Exception:
                            logger.exception("处理附件文件失败 %s", f)
                except Exception:
                    logger.exception("处理附件目录失败 %s", sess_dir)
    except Exception:
        logger.exception("扫描附件目录失败")
    return removed


async def cleanup_loop(sf, interval_seconds: int = 6 * 3600):
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await cleanup_orphans(sf)
        except Exception:
            logger.exception("附件清理循环失败")
