import asyncio

from fastapi import APIRouter, Request, HTTPException
from pydantic import BaseModel
from sqlalchemy import text

from app.agent.model_resolver import resolve_model
from app.deploy.errors import DeployError
from app.services import app_service, attachment_service, browser_shot_service, config_service
from app.services.session_title_service import DEFAULT_TITLE

router = APIRouter(prefix="/api/sessions")

class SessionIn(BaseModel):
    workspace_id: int
    title: str | None = None

class TitleIn(BaseModel):
    title: str

class ModelIn(BaseModel):
    model_config_id: int | None = None

async def _require_ws(request: Request, ws_id: int, uid: int) -> str:
    """工作区判权单点（Ticket 000）：不可见/不存在/无主同一 404，返回角色。
    读端点直接用；写端点再过 `_require_owner`（Ticket 007）。"""
    role = await app_service.workspace_role(request.app.state.session_factory, ws_id, uid)
    if role is None:
        raise HTTPException(404, "工作区不存在")
    return role

async def _require_session(request: Request, session_id: int, uid: int) -> str:
    """会话级判权单点（ADR-0102）：返回 full / watch；不可见或不存在 404。"""
    access = await app_service.session_access(
        request.app.state.session_factory, session_id, uid)
    if access is None:
        raise HTTPException(404, "会话不存在")
    return access

def _require_full(access: str) -> None:
    """会话写端点（改名/切模型/删除）要求 full：watch（只读旁观）→ 403。"""
    if access != "full":
        raise HTTPException(403, "共享旁观为只读")

async def _effective_model_of(app, session_id: int, cfg: dict,
                              speaker_user_id: int | None = None) -> dict:
    """前端只关心「这条会话最终会用哪个模型、会不会看图」：只回五个字段，
    base_url/api_key 不下发（档案内部凭证不出后端）。按查看者（发言账号）视角解析。"""
    m = await resolve_model(app.state.session_factory, session_id, cfg,
                            speaker_user_id=speaker_user_id)
    return {k: m.get(k) for k in ("id", "name", "model", "supports_vision", "source")}

async def _pending_steering_of(app, session_id: int, raw: list) -> list[dict]:
    """排队插话带上附件：先批量取被引用的附件，再按条目形状还原。

    hub.pending 里目前混着裸字符串（老接线）与 dict（带 client_msg_id/attachments），
    两种都要认——字符串按「无附件、无客户端 id」的老形状折叠。"""
    ids = [i for it in raw if isinstance(it, dict) for i in (it.get("attachment_ids") or [])]
    atts = await attachment_service.for_ids(app.state.session_factory, session_id, ids)
    out = []
    for it in raw:
        if isinstance(it, str):
            out.append({"content": it, "client_msg_id": None, "attachments": []})
            continue
        out.append({
            "content": it.get("content") or "",
            "client_msg_id": it.get("client_msg_id"),
            "attachments": [atts[i] for i in (it.get("attachment_ids") or []) if i in atts],
        })
    return out

@router.post("")
async def create_session(request: Request, body: SessionIn):
    uid = request.state.actor["id"]
    async with request.app.state.session_factory() as s:
        await _require_ws(request, body.workspace_id, uid)
        row = (await s.execute(text(
            "INSERT INTO chat_session (workspace_id, title, created_by) "
            "VALUES (:w, :t, :u) "
            "RETURNING id, workspace_id, title, status, created_at, updated_at, created_by"),
            {"w": body.workspace_id, "t": body.title or DEFAULT_TITLE, "u": uid})).mappings().first()
        await s.commit()
    out = dict(row)
    out["access"] = "full"
    return out

def _with_access(rows, owner_id: int, uid: int, *, shared: bool) -> list[dict]:
    """给会话行补 access 字段（判据统一走 app_service.session_access_of）。"""
    out = []
    for r in rows:
        d = dict(r)
        d["access"] = app_service.session_access_of(
            d.get("created_by"), owner_id, uid, shared=shared)
        out.append(d)
    return out

@router.get("")
async def list_sessions(request: Request, workspace_id: int):
    uid = request.state.actor["id"]
    async with request.app.state.session_factory() as s:
        role = await _require_ws(request, workspace_id, uid)
        owner_id = (await s.execute(text(
            "SELECT owner_user_id FROM workspace WHERE id=:i"), {"i": workspace_id})).scalar()
        if role == "owner":
            sql = ("SELECT id, workspace_id, title, status, created_at, updated_at, created_by "
                   "FROM chat_session WHERE workspace_id=:w ORDER BY updated_at DESC")
            params = {"w": workspace_id}
        else:
            sql = ("SELECT id, workspace_id, title, status, created_at, updated_at, created_by "
                   "FROM chat_session WHERE workspace_id=:w AND ("
                   "  created_by IS NULL OR created_by = :o OR created_by = :u"
                   ") ORDER BY updated_at DESC")
            params = {"w": workspace_id, "o": owner_id, "u": uid}
        rows = (await s.execute(text(sql), params)).mappings().all()
    return _with_access(rows, owner_id, uid, shared=(role != "owner"))

@router.get("/live-status")
async def live_session_status(request: Request):
    """账号级实时会话状态（会话状态角标数据源）。

    只读 hub 内存：running / 挂起类型 / 最近结果 + 结束时间。不读 chat_session.status——
    完成与用户取消都落 idle，数据库分不出绿/红；进程重启后的残留值还会制造幽灵转圈。
    只返回至少有一样实时事实的会话，侧栏每 5 秒轮询不扫全量历史。
    """
    uid = request.state.actor["id"]
    hub = request.app.state.hub
    async with request.app.state.session_factory() as s:
        # 归属集合 = 自有 + 被共享工作区（Ticket 008 / 规格 §2.4）：被共享者在左栏
        # 也要看到共享会话的运行/等待/完成/失败角标，与所有者侧同一份事实。
        ids = [r[0] for r in (await s.execute(text(
            "SELECT cs.id FROM chat_session cs JOIN workspace w ON w.id = cs.workspace_id "
            "WHERE w.owner_user_id = :u OR cs.created_by = :u OR ("
            "  (cs.created_by IS NULL OR cs.created_by = w.owner_user_id) AND EXISTS ("
            "    SELECT 1 FROM app_share sh JOIN app_project a ON a.id = sh.app_id "
            "    WHERE a.workspace_id = w.id AND sh.user_id = :u))"),
            {"u": uid})).all()]
    out = []
    for sid in ids:
        running = sid in hub.running
        waiting = ("ask" if sid in hub.pending_asks
                   else "confirm" if sid in hub.pending_confirms else "none")
        rec = hub.last_outcome.get(sid)
        if not running and waiting == "none" and rec is None:
            continue
        out.append({
            "session_id": sid,
            "running": running,
            "waiting": waiting,
            "last_outcome": rec["outcome"] if rec else None,
            "finished_at": rec["finished_at"] if rec else None,
        })
    return {"sessions": out}

@router.get("/batch")
async def list_sessions_batch(request: Request, workspace_ids: str = ""):
    """侧栏一次刷新拉全部应用的会话（KEY: `{workspace_id: [session…]}`，格式同单工作区列表）。

    逐应用发 `GET /sessions?workspace_id=` 会随应用数线性变慢（侧栏刷新 = N+1 个并发请求，
    每个都要过鉴权 + 建连）；这里一次查完。判权与 `_require_ws` 同一条：不可见/不存在
    与真的没有会话同样回空列表（不泄露存在性）。
    """
    uid = request.state.actor["id"]
    ids: list[int] = []
    for raw in (workspace_ids or "").split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            ids.append(int(raw))
        except ValueError:
            raise HTTPException(400, "workspace_ids 须为逗号分隔的整数") from None
    ids = list(dict.fromkeys(ids))
    if not ids:
        return {}
    out: dict[str, list[dict]] = {str(i): [] for i in ids}
    async with request.app.state.session_factory() as s:
        ws_rows = (await s.execute(text(
            "SELECT w.id, w.owner_user_id FROM workspace w "
            "WHERE w.id = ANY(:ids) AND (w.owner_user_id = :u OR EXISTS ("
            "  SELECT 1 FROM app_share sh JOIN app_project a ON a.id = sh.app_id "
            "  WHERE a.workspace_id = w.id AND sh.user_id = :u))"),
            {"ids": ids, "u": uid})).all()
        if not ws_rows:
            return out
        allowed = [int(r[0]) for r in ws_rows]
        owner_of = {int(r[0]): r[1] for r in ws_rows}
        rows = (await s.execute(text(
            "SELECT cs.id, cs.workspace_id, cs.title, cs.status, cs.created_at, "
            "       cs.updated_at, cs.created_by FROM chat_session cs "
            "JOIN workspace w ON w.id = cs.workspace_id "
            "WHERE cs.workspace_id = ANY(:wids) AND ("
            "  w.owner_user_id = :u OR cs.created_by IS NULL OR cs.created_by = :u OR "
            "  cs.created_by = w.owner_user_id"
            ") ORDER BY cs.updated_at DESC"), {"wids": allowed, "u": uid})).mappings().all()
    for r in rows:
        d = dict(r)
        owner_id = owner_of.get(int(d["workspace_id"]))
        shared = owner_id != uid
        d["access"] = app_service.session_access_of(
            d.get("created_by"), owner_id, uid, shared=shared)
        out[str(d["workspace_id"])].append(
            {k: d[k] for k in ("id", "workspace_id", "title", "status",
                               "created_at", "updated_at", "created_by", "access")})
    return out


@router.get("/{session_id}")
async def session_detail(request: Request, session_id: int):
    uid = request.state.actor["id"]
    async with request.app.state.session_factory() as s:
        access = await _require_session(request, session_id, uid)
        row = (await s.execute(text(
            "SELECT id, workspace_id, title, status, todo_state, model_config_id, created_by "
            "FROM chat_session WHERE id=:i"), {"i": session_id})).mappings().first()
        cfg = await config_service.get_all(s, owner_user_id=uid)
    if not row:
        raise HTTPException(404, "会话不存在")
    out = dict(row)
    out["access"] = access
    out["effective_model"] = await _effective_model_of(request.app, session_id, cfg, uid)
    # 执行中排队、尚未注入的插话只活在 hub.pending（没落库）：带上它，刷新才不会
    # 把用户刚说出去的话变没（前端还原成「排队中」气泡）
    hub = getattr(request.app.state, "hub", None)
    out["pending_steering"] = await _pending_steering_of(
        request.app, session_id, list(hub.pending.get(session_id, [])) if hub else [])
    return out

@router.patch("/{session_id}")
async def rename_session(request: Request, session_id: int, body: TitleIn):
    uid = request.state.actor["id"]
    async with request.app.state.session_factory() as s:
        _require_full(await _require_session(request, session_id, uid))
        r = await s.execute(text("UPDATE chat_session SET title=:t, updated_at=now() WHERE id=:i"), {"t": body.title, "i": session_id})
        await s.commit()
        if r.rowcount == 0:
            raise HTTPException(404, "会话不存在")
    return {"ok": True}

@router.patch("/{session_id}/model")
async def set_session_model(request: Request, session_id: int, body: ModelIn):
    uid = request.state.actor["id"]
    async with request.app.state.session_factory() as s:
        _require_full(await _require_session(request, session_id, uid))
        if body.model_config_id is not None:
            # 档案存在性按当前账号验（Ticket 007）：别人的档案与不存在同口径 404，不泄露存在性
            # kind 必限 chat（Ticket 005）：会话只能绑对话档案，否则这里返回 ok、
            # resolve_model 随后按 kind='chat' 把它过滤掉静默回落——「已切换」是个假信号。
            ok = (await s.execute(text(
                "SELECT 1 FROM model_config WHERE id=:i AND kind = 'chat' AND owner_user_id=:u"),
                {"i": body.model_config_id, "u": uid})).first()
            if not ok:
                raise HTTPException(404, "模型不存在")
        r = await s.execute(text(
            "UPDATE chat_session SET model_config_id=:m WHERE id=:i"),
            {"m": body.model_config_id, "i": session_id})
        await s.commit()
        if r.rowcount == 0:
            raise HTTPException(404, "会话不存在")
        cfg = await config_service.get_all(s, owner_user_id=uid)
    return {"ok": True,
            "effective_model": await _effective_model_of(request.app, session_id, cfg, uid)}

@router.delete("/{session_id}")
async def delete_session(request: Request, session_id: int):
    uid = request.state.actor["id"]
    async with request.app.state.session_factory() as s:
        _require_full(await _require_session(request, session_id, uid))
        paths = (await s.execute(text(
            "SELECT storage_path FROM message_attachment WHERE session_id=:i"),
            {"i": session_id})).scalars().all()
        await s.execute(text("DELETE FROM chat_session WHERE id=:i"), {"i": session_id})
        await s.commit()
    uids = {uid}
    for p in paths:
        parts = (p or "").split("/")
        if len(parts) >= 2 and parts[0] == "users" and parts[1].isdigit():
            uids.add(int(parts[1]))
    # 兜底删除附件目录：commit 之后执行，remove_session_dir 自身吞掉 OSError，不影响删除响应。
    # 多人续聊同一会话时上传物按上传者分散在多个 uid 目录（ADR-0102），逐一清理。
    await asyncio.to_thread(attachment_service.remove_session_dirs, session_id, sorted(uids))
    # preview_page 截图同样随会话删除清理（规格 2026-10-31 §7）
    await asyncio.to_thread(browser_shot_service.remove_session_dir, session_id)
    return {"ok": True}

def _compaction_notice(mark) -> dict:
    """把一条 compaction 投成聊天流里的 notice 行（文案由前端按 kind 单点定义，摘要正文不外泄）。"""
    return {"id": None, "seq": mark["up_to_seq"], "role": "notice", "kind": "compacted",
            "content": None, "created_at": mark["created_at"], "attachments": []}


@router.get("/{session_id}/messages")
async def get_messages(request: Request, session_id: int):
    uid = request.state.actor["id"]
    async with request.app.state.session_factory() as s:
        await _require_session(request, session_id, uid)
        rows = (await s.execute(text(
            "SELECT id, seq, role, content, reasoning, tool_call_id, tool_name, tool_args, tool_result, "
            "parent_tool_call_id, subrun_index, created_at "
            "FROM message WHERE session_id=:i ORDER BY seq"), {"i": session_id})).mappings().all()
        # 压缩留痕只活在 compaction 表，读取时投成 notice 行插回水位之后：
        # 往 message 表写一行固然更省事，但 rows_after/_history 都读那张表，
        # 提示条会被当成对话内容喂给模型，还得处处排除它
        marks = (await s.execute(text(
            "SELECT up_to_seq, created_at FROM compaction WHERE session_id=:i ORDER BY id"),
            {"i": session_id})).mappings().all()
    by_msg = await attachment_service.for_messages(
        request.app.state.session_factory, session_id, [r["id"] for r in rows])
    out: list[dict] = []
    rest = list(marks)
    for r in rows:
        # 水位 = 被摘要覆盖的最后一条消息序号，所以提示条要排在该条**之后**：
        # 用 < 而非 <=，等于水位的消息自己还得先落进列表
        while rest and rest[0]["up_to_seq"] < r["seq"]:
            out.append(_compaction_notice(rest.pop(0)))
        out.append({**dict(r), "attachments": by_msg.get(r["id"], [])})
    for m in rest:
        out.append(_compaction_notice(m))
    return out

@router.get("/{session_id}/file-changes")
async def list_file_changes(request: Request, session_id: int):
    uid = request.state.actor["id"]
    async with request.app.state.session_factory() as s:
        await _require_session(request, session_id, uid)
        rows = (await s.execute(text(
            "SELECT id, path, action, diff, created_at FROM file_change "
            "WHERE session_id=:i ORDER BY id DESC"), {"i": session_id})).mappings().all()
    return [dict(r) for r in rows]

@router.get("/{session_id}/file-changes/{change_id}")
async def get_file_change(request: Request, session_id: int, change_id: int):
    """单条变更的详情：只有这里带 before/after 全文。

    列表接口不带全文是刻意的——侧栏一次拉几十条，把每条的两份全文一起拖回来会把聊天页的首屏
    变成文件下载；逐行对比（行号、折叠段原文、以及前端「diff 与全文对不对得上」的回验）
    只在整页里发生，就只在整页里取。
    三列同源：_record_change 先遮凭据、再据遮后文本算 diff，所以全文与 diff 说的是同一件事，
    这里不新增明文出口（遮断口径与列表里的 diff 完全一致）。
    归属仍走会话闸门：记录号单独摆出去不构成直取全库的口子。"""
    uid = request.state.actor["id"]
    async with request.app.state.session_factory() as s:
        await _require_session(request, session_id, uid)
        row = (await s.execute(text(
            "SELECT fc.id, fc.path, fc.action, fc.diff, fc.before_content, fc.after_content, "
            "       fc.created_at, w.id AS workspace_id, w.name AS workspace_name "
            "FROM file_change fc "
            "JOIN chat_session cs ON cs.id = fc.session_id "
            "JOIN workspace w ON w.id = cs.workspace_id "
            "WHERE fc.id=:c AND fc.session_id=:i"),
            {"c": change_id, "i": session_id})).mappings().first()
    if not row:
        raise HTTPException(404, "变更记录不存在")
    return dict(row)
