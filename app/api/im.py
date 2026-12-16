"""IM 渠道配置端点（治理台，规格 2026-12-16 US-02/US-03/US-04/US-21）。

- 仅管理员可读写（`require_admin`，复用治理台门禁）；
- 渠道凭据走既有凭据命名空间 `imcred.<channel>.prod`（app/deploy/creds.py，kind=im）：
  secret 只写不读，任何响应都不回显，只给 `secret_set` 布尔；
- 保存后热重载渠道管理器（不必重启后端）。
"""
import secrets

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text

from app.api.gates import require_admin
from app.deploy import provision
from app.im.protocol import CHANNEL_LABELS, CHANNELS

router = APIRouter(prefix="/api/admin/im-channels")
user_router = APIRouter(prefix="/api/im")
# 应用级：IM 群绑定（US-08/US-23，owner 门禁复用 apps.py 的取应用入口）
apps_router = APIRouter(prefix="/api/apps")

BIND_CODE_TTL_MINUTES = 10


class ChannelIn(BaseModel):
    enabled: bool = False
    client_id: str = ""
    secret: str | None = None  # 空/缺省 = 不改已登记凭据


async def _channel_state(sf, channel: str, row: dict | None) -> dict:
    cred = await provision.read_cred(sf, channel, "prod", kind="im")
    secret_set = bool(isinstance(cred, dict) and cred.get("secret"))
    return {
        "channel": channel,
        "label": CHANNEL_LABELS[channel],
        "enabled": bool(row and row["enabled"]),
        "client_id": (row["client_id"] if row else "") or "",
        "secret_set": secret_set,
    }


@router.get("")
async def list_channels(request: Request):
    require_admin(request.state.actor, "治理台仅管理员可见")
    sf = request.app.state.session_factory
    async with sf() as s:
        rows = (await s.execute(text(
            "SELECT channel, enabled, client_id FROM im_channel"))).mappings().all()
    by_ch = {r["channel"]: r for r in rows}
    channels = [await _channel_state(sf, ch, by_ch.get(ch)) for ch in CHANNELS]
    return {"channels": channels}


@router.put("/{channel}")
async def put_channel(request: Request, channel: str, body: ChannelIn):
    require_admin(request.state.actor, "治理台仅管理员可见")
    if channel not in CHANNELS:
        raise HTTPException(404, f"未知 IM 渠道: {channel}")
    sf = request.app.state.session_factory
    async with sf() as s:
        await s.execute(text(
            "INSERT INTO im_channel (channel, enabled, client_id, updated_at) "
            "VALUES (:c, :e, :cid, now()) "
            "ON CONFLICT (channel) DO UPDATE SET enabled = :e, client_id = :cid, updated_at = now()"),
            {"c": channel, "e": bool(body.enabled), "cid": (body.client_id or "").strip()})
        await s.commit()
    secret = (body.secret or "").strip()
    if secret:
        await provision.register_cred(sf, channel, "prod", {"secret": secret}, kind="im")
    manager = getattr(request.app.state, "im_manager", None)
    if manager is not None:
        await manager.reload()
    async with sf() as s:
        row = (await s.execute(text(
            "SELECT channel, enabled, client_id FROM im_channel WHERE channel=:c"),
            {"c": channel})).mappings().first()
    return await _channel_state(sf, channel, row)


# ---- 账号级：绑定码与绑定状态（设置页「IM 绑定」区，规格 US-05/US-22）----

@user_router.get("/bindings")
async def my_bindings(request: Request):
    actor = request.state.actor
    sf = request.app.state.session_factory
    async with sf() as s:
        rows = (await s.execute(text(
            "SELECT channel FROM im_user_binding WHERE actor_id = :a"),
            {"a": actor["id"]})).scalars().all()
    bound = set(rows)
    return {"channels": [
        {"channel": ch, "label": CHANNEL_LABELS[ch], "bound": ch in bound}
        for ch in CHANNELS
    ]}


@user_router.post("/bind-code")
async def create_bind_code(request: Request):
    """生成一次性绑定码（TTL 10 分钟，绑定当前登录账号）。"""
    actor = request.state.actor
    code = secrets.token_hex(4).upper()
    sf = request.app.state.session_factory
    async with sf() as s:
        await s.execute(text(
            "INSERT INTO im_bind_code (code, actor_id, expires_at) "
            "VALUES (:c, :a, now() + make_interval(mins => :ttl))"),
            {"c": code, "a": actor["id"], "ttl": BIND_CODE_TTL_MINUTES})
        await s.commit()
    return {"code": code, "expires_in_seconds": BIND_CODE_TTL_MINUTES * 60}


# ---- 应用级：群绑定（一个群绑一个应用；应用可绑多个群）----

class GroupBindingIn(BaseModel):
    channel: str
    chat_id: str


async def _require_app_owner_http(request: Request, app_id: int):
    """apps.py 的 owner 门禁把 DeployError 抛出来；这里按 apps.py 的既有口径映射成 HTTP。"""
    from app.api.apps import _require_app_owner
    from app.deploy.errors import DeployError
    try:
        return await _require_app_owner(request, app_id)
    except DeployError as e:
        raise HTTPException(e.status, str(e))


@apps_router.get("/{app_id}/im-groups")
async def list_im_groups(request: Request, app_id: int):
    await _require_app_owner_http(request, app_id)
    sf = request.app.state.session_factory
    async with sf() as s:
        rows = (await s.execute(text(
            "SELECT id, channel, chat_id, session_id, created_at FROM im_group_binding "
            "WHERE app_id = :a ORDER BY id DESC"), {"a": app_id})).mappings().all()
    return {"bindings": [dict(r) for r in rows]}


@apps_router.post("/{app_id}/im-groups")
async def add_im_group(request: Request, app_id: int, body: GroupBindingIn):
    await _require_app_owner_http(request, app_id)
    channel = (body.channel or "").strip()
    chat_id = (body.chat_id or "").strip()
    if channel not in CHANNELS:
        raise HTTPException(422, f"未知 IM 渠道: {channel}")
    if not chat_id:
        raise HTTPException(422, "群 ID 不能为空")
    sf = request.app.state.session_factory
    async with sf() as s:
        row = (await s.execute(text(
            "INSERT INTO im_group_binding (channel, chat_id, app_id, created_by) "
            "VALUES (:c, :ch, :a, :u) "
            "ON CONFLICT (channel, chat_id) DO NOTHING "
            "RETURNING id, channel, chat_id, session_id, created_at"),
            {"c": channel, "ch": chat_id, "a": app_id,
             "u": request.state.actor["id"]})).mappings().first()
        await s.commit()
    if row is None:
        raise HTTPException(409, "该群已绑定到某个应用（一个群只能绑一个应用）")
    return dict(row)


@apps_router.delete("/{app_id}/im-groups/{binding_id}")
async def delete_im_group(request: Request, app_id: int, binding_id: int):
    await _require_app_owner_http(request, app_id)
    sf = request.app.state.session_factory
    async with sf() as s:
        await s.execute(text(
            "DELETE FROM im_group_binding WHERE id = :b AND app_id = :a"),
            {"b": binding_id, "a": app_id})
        await s.commit()
    return {"ok": True}
