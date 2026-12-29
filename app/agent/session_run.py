"""共享的「会话消息投递」接缝：WS 与 IM 渠道都从这里投递用户消息、起 run。

从 `app/api/ws.py` 的 `user_message` 分支 + `run_task` 抽出（规格 2026-12-16 US-13/US-29）：
- `deliver_user_message`：空闲起 run / 运行中 steering 入队 / 压缩中·取消中拒收；
- `run_session_task`：落 running 状态、解析配置与模型、建 AgentRunner、finally 收口；
- `config_getter_for` / `llm_factory_for`：WS 与 IM 共用的配置与 LLM 解析（compaction 也用）。

行为与抽取前逐字等价：WS 侧只把返回的 rejected 映射成自己的 `busy` 帧（文案原样带回）。
"""
import asyncio
import time

from sqlalchemy import text as _sql

from app.agent.llm import OpenAICompatLLM
from app.agent.loop import AgentRunner
from app.agent.model_resolver import resolve_model
from app.agent.preview_tools import (DEFAULT_CONFIRM_RUNNING, DEFAULT_LOG_LINES,
                                     DEFAULT_MAX_RESTARTS, DEFAULT_WAIT_SECONDS)
from app.services import attachment_service
from app.services import config_service


async def config_getter_for(app_state, session_id: int,
                            speaker_user_id: int | None = None):
    """会话级配置读取（用户视图）：按本轮发言账号读 llm.*（缺省 = 工作区所有者，IM 同旧行为）。

    预览工具的平台级默认值也在这里 setdefault（与抽取前 ws 内同一份 DEFAULT_* 字面量）。
    """
    async with app_state.session_factory() as s:
        if speaker_user_id is None:
            uid = (await s.execute(_sql(
                "SELECT w.owner_user_id FROM chat_session cs "
                "JOIN workspace w ON w.id = cs.workspace_id WHERE cs.id=:i"),
                {"i": session_id})).scalar()
        else:
            uid = speaker_user_id
        cfg = await config_service.get_all(s, owner_user_id=uid)
    cfg.setdefault("agent.preview_wait_seconds", DEFAULT_WAIT_SECONDS)
    cfg.setdefault("agent.preview_log_lines", DEFAULT_LOG_LINES)
    cfg.setdefault("agent.preview_max_restarts", DEFAULT_MAX_RESTARTS)
    cfg.setdefault("agent.preview_confirm_running", DEFAULT_CONFIRM_RUNNING)
    return cfg


def llm_factory_for(app_state, cfg, model_cfg=None):
    if hasattr(app_state, "llm_factory"):
        return app_state.llm_factory(cfg)
    mc = model_cfg or {}
    return OpenAICompatLLM(
        mc.get("base_url") or cfg.get("llm.base_url"),
        mc.get("api_key") if mc.get("api_key") is not None else cfg.get("llm.api_key"),
        mc.get("model") or cfg.get("llm.model"))


def _reject(message: str, running: bool) -> dict:
    return {"status": "rejected", "message": message, "running": running}


async def deliver_user_message(app_state, hub, session_id: int, text,
                               *, attachment_ids=None, client_msg_id=None,
                               read_only: bool = False,
                               speaker_user_id: int | None = None) -> dict:
    """投递一条用户消息（文本；可选附件）。

    返回 `{"status": "started"|"queued"|"rejected"|"ignored", ...}`：
    - started：`task` 为后台 run 的 asyncio.Task（调用方可忽略或 await）；
    - rejected：带 `message` 与 `running`（与 WS 既有 busy 帧同语义）；
    - queued：运行中已作为插话入队（steering）；
    - ignored：空消息（无字无图）。

    `read_only=True`（IM 群内问答，规格 2026-12-17-im-group-qa）：运行中一律 rejected、不入队 steering，
    并透传给 run_session_task 走只读工具面。
    `speaker_user_id`（ADR-0102）：本轮发言账号，模型/技能/embedding 按它解析；
    WS 传当前连接账号，IM 不传 = 回落工作区所有者（现状不变）。
    """
    text_ = (text or "").strip()
    attachment_ids = list(attachment_ids or [])
    if not text_ and not attachment_ids:
        return {"status": "ignored"}

    if session_id in hub.running:
        if read_only:
            return _reject("该会话仍在处理上一条消息，请稍后再试", True)
        if hub.is_cancelling(session_id):
            return _reject("正在停止上一轮，请稍候再发", False)
        if session_id in hub.compacting:
            return _reject("上下文压缩中，请稍候", True)
        if attachment_ids:
            try:
                bound = await attachment_service.load_bindable(
                    app_state.session_factory, session_id, attachment_ids)
            except attachment_service.AttachmentError as e:
                return _reject(str(e), True)
            has_image = any(r["kind"] == attachment_service.KIND_IMAGE for r in bound)
            if has_image and hub.run_vision.get(session_id) is not True:
                return _reject("当前模型不支持图片输入，请切换支持视觉的模型", True)
        cfg_now = await config_getter_for(app_state, session_id, speaker_user_id)
        cap = int(cfg_now.get("agent.steering_queue_max", 20) or 20)
        item = {"content": text_, "attachment_ids": attachment_ids,
                "client_msg_id": client_msg_id}
        if not hub.queue(session_id, item, cap):
            return _reject(f"插话已排满（上限 {cap} 条），请等本轮跑完或点「停止」", True)
        return {"status": "queued"}

    cfg_now = None
    model_cfg = None
    if attachment_ids:
        # 新起一轮：图片消息在建任务前完成预校验（绑定资格 + 视觉能力），失败不落库不置 running；
        # 先预留运行位（双跑竞态），任何拒绝/异常路径都摘掉，成功路径由 run_session_task 首行接管。
        hub.running.add(session_id)
        try:
            try:
                bound = await attachment_service.load_bindable(
                    app_state.session_factory, session_id, attachment_ids)
            except attachment_service.AttachmentError as e:
                hub.running.discard(session_id)
                return _reject(str(e), False)
            cfg_now = await config_getter_for(app_state, session_id, speaker_user_id)
            model_cfg = await resolve_model(app_state.session_factory, session_id, cfg_now,
                                            speaker_user_id=speaker_user_id)
            if (any(r["kind"] == attachment_service.KIND_IMAGE for r in bound)
                    and not model_cfg.get("supports_vision")):
                hub.running.discard(session_id)
                return _reject("当前模型不支持图片输入，请切换支持视觉的模型", False)
        except Exception:
            hub.running.discard(session_id)
            raise

    task = asyncio.create_task(run_session_task(
        app_state, hub, session_id, text_, attachment_ids,
        cfg_now=cfg_now, model_cfg=model_cfg, read_only=read_only,
        speaker_user_id=speaker_user_id))
    return {"status": "started", "task": task}


async def run_session_task(app_state, hub, session_id: int, user_text: str,
                           attachment_ids: list[int], *,
                           cfg_now=None, model_cfg=None, read_only: bool = False,
                           speaker_user_id: int | None = None):
    """一轮 Agent run 的完整生命周期（与抽取前 ws.run_task 逐字等价）。"""
    hub.running.add(session_id)
    hub.last_outcome.pop(session_id, None)
    if model_cfg is not None:
        hub.run_vision[session_id] = bool(model_cfg.get("supports_vision"))
    cancel = asyncio.Event()
    hub.cancel_events[session_id] = cancel
    runner = None
    try:
        async with app_state.session_factory() as s:
            ws_id = (await s.execute(_sql(
                "UPDATE chat_session SET status='running', updated_at=now() WHERE id=:i "
                "RETURNING workspace_id"), {"i": session_id})).scalar()
            await s.commit()
        hub.set_run(session_id, workspace_id=ws_id, speaker_user_id=speaker_user_id)
        if cfg_now is None:
            cfg_now = await config_getter_for(app_state, session_id, speaker_user_id)
        if model_cfg is None:
            model_cfg = await resolve_model(app_state.session_factory, session_id, cfg_now,
                                            speaker_user_id=speaker_user_id)
        hub.run_vision[session_id] = bool(model_cfg.get("supports_vision"))
        llm = llm_factory_for(app_state, cfg_now, model_cfg)

        async def send(event: dict):
            await hub.emit_event(session_id, event)

        runner = AgentRunner(app_state.session_factory, llm,
                             lambda: config_getter_for(app_state, session_id, speaker_user_id),
                             send, hub.ask, hub.confirm,
                             hub.pop_pending,
                             deploy_hub=app_state.deploy_hub,
                             dev_tasks=app_state.dev_tasks,
                             model_cfg=model_cfg,
                             clarify_waived=hub.clarify_waived,
                             read_only=read_only,
                             speaker_user_id=speaker_user_id)
        await runner.run(session_id, user_text, cancel, attachment_ids=attachment_ids)
    finally:
        if runner is not None:
            hub.last_outcome[session_id] = {
                "outcome": runner.last_outcome or "error",
                "finished_at": time.time(),
            }
        hub.run_vision.pop(session_id, None)
        hub.clear_subruns(session_id)
        hub.running.discard(session_id)
        hub.cancel_events.pop(session_id, None)
        hub.clear_run(session_id)
