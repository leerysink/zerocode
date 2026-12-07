"""数据引用解析单点（规格 docs/specs/2026-12-01-cross-tool-data-flow.md）。

引用只定位、不构成授权：归属一律按 ctx.session_id 判定（会话即用户边界，
与 browser_shots 读取接口同口径）。类型白名单在此一处，新增来源须登记适配器。
"""
from __future__ import annotations

from app.services import browser_shot_service as shots


class ArtifactError(ValueError):
    """引用非法/失效/越权——调用方转成 ToolError 给模型可读原因。"""


async def resolve(ctx, ref: str) -> dict:
    """把数据引用解析成 {name, data}；name 为来源文件名（供物化缺省目标名）。"""
    if not isinstance(ref, str) or ":" not in ref:
        raise ArtifactError("数据引用格式非法：应为 shot:<文件名> 或 upload:<附件ID>")
    kind, _, payload = ref.partition(":")
    if kind == "shot":
        return _resolve_shot(ctx, payload)
    if kind == "upload":
        return await _resolve_upload(ctx, payload)
    raise ArtifactError(f"未知数据引用类型：{kind}（本期仅 shot / upload）")


def _resolve_shot(ctx, filename: str) -> dict:
    p = shots.resolve(ctx.session_id, filename)
    if p is None:
        raise ArtifactError("截图不存在或已随会话清理/配额淘汰，请重新截图")
    data = p.read_bytes()
    if len(data) > shots.MAX_SHOT_BYTES:
        raise ArtifactError(f"截图超过 {shots.MAX_SHOT_BYTES // (1024 * 1024)}MB 上限")
    return {"name": filename, "data": data}


async def _resolve_upload(ctx, payload: str) -> dict:
    from sqlalchemy import text

    from app.services import attachment_service as att

    if not payload.isdigit():
        raise ArtifactError("upload 引用必须是附件数字 ID")
    if ctx.session_factory is None:
        raise ArtifactError("当前上下文没有会话库，附件引用无处解析")
    async with ctx.session_factory() as s:
        row = (await s.execute(text(
            "SELECT filename, kind, storage_path FROM message_attachment "
            "WHERE id=:i AND session_id=:sid"),
            {"i": int(payload), "sid": ctx.session_id})).mappings().first()
    if row is None:
        raise ArtifactError("附件不存在或不属于当前会话，请重新上传")
    p = att.resolve_storage_path(row["storage_path"])
    if p is None or not p.is_file():
        raise ArtifactError("附件文件已清理，请重新上传")
    data = p.read_bytes()
    # 上限按档取：文件附件（20MB）与图片附件（5MB）不是一个预算，
    # 写死单一常量会让大 pptx「能传进来、喂不进沙箱」（ADR-0076 决策 5）
    limit = att.max_bytes_for(row["kind"])
    if len(data) > limit:
        raise ArtifactError(f"单个{att.kind_noun(row['kind'])}附件不能超过 {att.fmt_size(limit)}")
    return {"name": row["filename"], "data": data}
