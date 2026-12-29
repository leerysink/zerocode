"""WS 聊天端点 /ws/chat/{session_id}。

上行：user_message / ask_submit / confirm / cancel / compact；
下行：token / tool_call / tool_result / tool_progress / ask_user / confirm_request /
message_done / error / status / file_change / compacting / compaction_done / busy /
steering_done（由 runner 与 hub 经 emit 下发）/ interaction_expired（confirm、ask_submit 上行时
后端已无挂起点且该会话不在跑，让前端把幽灵卡收口成已中断）。tool_progress 是预览工具的**临时**进度，
不落库、刷新即消失；error 与 status 是本轮终态；message_done 是**轮次收口**而非终态
（工具轮在派发工具前也发一次，一次执行可以有多条，判终态一律看 status）；busy 是执行中被拒的非终态提示
（不得据此复位前端执行态，否则「停止」按钮消失 → 发不出也停不掉的死循环）。

执行中再发 user_message = 插话（steering）：进 hub.pending 队列（对象项：content +
attachment_ids + client_msg_id），由 runner 在下一个工具边界落库绑定附件并回
steering_done（带 client_msg_id）；压缩中、队列排满或图片插话撞上不支持视觉的本 run
模型仍回 busy（都不落库）。busy 一律带 client_msg_id 与 running（是否仍在执行），
前端据此只摘掉那条乐观气泡而不复位执行态。

按会话分槽：同会话后连连接覆盖该会话的 emit 槽，下行事件随之切到新连接；
断连 drop 自己的槽（防僵尸槽），跨会话互不串扰（终审修复轮2）。
被共享者（Ticket 008）连入进入旁观模式：登记到 hub.watchers，绝不覆盖 owner 的 emit 槽；
补发运行态与挂起卡后只收下行，任何上行一律回 error「共享旁观为只读」，不落库、不触业务。
runner 的 send 为单参签名，这里经 hub 会话槽晚绑定转发；LLM 实例按 run
解析一次（cfg 本就每 run 取一次，避免测试注入的工厂每轮重放轮次）；
模型来源按会话逐级回退：会话绑定 model_config → 默认模型 → 全局 llm.*
（resolve_model，spec §4.4）。
"""
import asyncio, json
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import text as _sql
from app.agent.session_run import (config_getter_for, deliver_user_message,
                                   llm_factory_for)
from app.services import attachment_service
from app.services import compaction_service

router = APIRouter()


def _parse_attachment_ids(raw_ids) -> list[int]:
    """附件 id 严格解析：只收 JSON 整数与纯数字字符串（ASCII），bool/float/其它一律 ValueError。

    int() 宽松强转不可用：true 会悄悄变 1、3.5 被截成 3，协议错误被伪装成「附件不存在」。
    去重保序（先出现的保留位置）。
    """
    out: list[int] = []
    for i in raw_ids:
        if isinstance(i, bool):
            raise ValueError(f"非法附件 id: {i!r}")
        if isinstance(i, int):
            v = i
        elif isinstance(i, str) and i.isascii() and i.isdigit():
            v = int(i)
        else:
            raise ValueError(f"非法附件 id: {i!r}")
        if v not in out:
            out.append(v)
    return out


async def _watch_only(ws: WebSocket, session_id: int, hub, *,
                      workspace_id: int, user_id: int) -> None:
    """被共享者的只读旁观连接（Ticket 008）。

    - 登记进 hub.watchers（与 owner 的 emits 分表，连入/断开都不碰 owner 的槽）；
    - 连入补发 status(running) 与挂起中的提问/确认——只发给这一条连接，
      不走 hub.emit_event，否则 owner 会把同一张卡再收一遍；
    - 上行内容不看、不解析业务：一律回 error「共享旁观为只读」，不落库、不改 hub 状态；
    - 撤销/退出（Ticket 010）时服务端主动推一帧 share_revoked 再以 4404 关闭：
      前端据此提示「共享已撤销」并回应用页；不用 close reason 传语义（reason 会被
      代理/浏览器版本吞掉，事件帧是可靠的）。
    """
    async def emit(sid: int, event: dict):
        try:
            await ws.send_text(json.dumps(event, ensure_ascii=False))
        except Exception:
            pass  # 连接已断开等场景：静默丢弃

    async def close():
        try:
            await ws.send_text(json.dumps({"type": "share_revoked"}, ensure_ascii=False))
        except Exception:
            pass
        try:
            await ws.close(code=4404)
        except Exception:
            pass

    hub.add_watcher(session_id, emit, workspace_id=workspace_id,
                    user_id=user_id, close=close)
    try:
        if session_id in hub.running and not hub.is_cancelling(session_id):
            await emit(session_id, {"type": "status", "status": "running"})
            snap = hub.subrun_snapshot(session_id)
            if snap:
                await emit(session_id, snap)
        questions = hub.pending_asks.get(session_id)
        if questions is not None:
            await emit(session_id, {"type": "ask_user", "questions": questions})
        payload = hub.pending_confirms.get(session_id)
        if payload is not None:
            await emit(session_id, {"type": "confirm_request", **payload})
        while True:
            await ws.receive_text()
            await emit(session_id, {"type": "error", "message": "共享旁观为只读"})
    except WebSocketDisconnect:
        pass
    finally:
        hub.drop_watcher(session_id, emit)


@router.websocket("/ws/chat/{session_id}")
async def ws_chat(ws: WebSocket, session_id: int):
    # WS 认证收口（Ticket 009 / spec §3 故事12）：/ws scope 不走 HTTP guard 中间件，
    # 这里 accept 前解析 zc_actor cookie → by_token，未登录拒 4401；
    # 会话经 workspace 归属他人拒 4404（HTTP 侧越权统一 404 的 WS 映射，不暴露存在性）。
    # 拒绝用 accept+close 而非 accept 前 close：uvicorn 会把后者转成 HTTP 403，
    # close code 被吞（浏览器只见 1006），前端 onclose 按 4401 跳登录就无从判断。
    # 校验本身在 accept 前完成：被拒连接从不注册 emit 槽/不触任何业务。
    from app.store import identity
    from app.services import app_service
    actor = await identity.by_token(
        ws.app.state.session_factory, ws.cookies.get(identity.ACTOR_COOKIE))
    if actor is None:
        await ws.accept()
        await ws.close(code=4401)
        return
    sf = ws.app.state.session_factory
    async with sf() as s:
        wid = (await s.execute(_sql(
            "SELECT workspace_id FROM chat_session WHERE id=:i"),
            {"i": session_id})).scalar()
    access = (await app_service.session_access(sf, session_id, actor["id"])
              if wid is not None else None)
    if access is None:
        await ws.accept()
        await ws.close(code=4404)
        return

    await ws.accept()
    app = ws.app
    hub = app.state.hub

    if access == "watch":
        await _watch_only(ws, session_id, hub,
                          workspace_id=wid, user_id=actor["id"])
        return

    async def emit(sid: int, event: dict):
        try:
            await ws.send_text(json.dumps(event, ensure_ascii=False))
        except Exception:
            pass  # 连接已断开等场景：静默丢弃（单用户场景无回压需求）

    async def close():
        """撤销共享/退出时服务端主动收口：先推 share_revoked 帧再 4404（与旁观一致）。"""
        try:
            await ws.send_text(json.dumps({"type": "share_revoked"}, ensure_ascii=False))
        except Exception:
            pass
        try:
            await ws.close(code=4404)
        except Exception:
            pass

    async def reject(message: str, client_msg_id=None, running: bool = False):
        """非终态拒绝：带 client_msg_id（前端摘掉乐观气泡）与 running
        （false=根本没开跑，可解锁；true=仍在执行中，保持「停止」按钮）。"""
        await emit(session_id, {"type": "busy", "message": message,
                                "client_msg_id": client_msg_id, "running": running})

    # 全权连接登记（ADR-0102）：同会话可多条并存；带元数据供撤销共享时精准关闭
    hub.set_emit(session_id, emit, workspace_id=wid, user_id=actor["id"], close=close)
    # 重连状态自洽：连入时该会话仍在跑（刷新页面/断线重连/另开标签页），补发一帧
    # status(running) 快照，让前端把「停止」按钮亮回来。不补则前端 openSession 一律
    # 视为空闲 → 输入框解锁而后端仍在执行，用户每发一句都撞拒绝（死循环根因之一）。
    # 停止已请求、run 正在收口（如浏览器会话 DELETE 尚未返回）时不补：用户刚点了停止，
    # 此刻补发等于把任务在界面上重新立成「运行中」，收口帧又只发往旧连接时就永远停在运行中。
    if session_id in hub.running and not hub.is_cancelling(session_id):
        await emit(session_id, {"type": "status", "status": "running"})
        # 批量委派执行中刷新：delegate 的 tool 行还没落库，历史里没有可贴的调用行，
        # 只靠事件流的话卡片整段消失。快照补出当前批次的任务与每行状态，
        # 已落库步骤由前端从历史子 run 行还原（Ticket 004 / ADR-0052）。
        snap = hub.subrun_snapshot(session_id)
        if snap:
            await emit(session_id, snap)
    # 挂起中的提问/确认在重连时补发：切走、刷新、另开标签页后卡片不消失，
    # ask/confirm future 不会永久挂起（否则会话卡死，用户既答不了也停不掉）。
    await hub.replay_pending(session_id, emit)

    try:
        while True:
            msg = json.loads(await ws.receive_text())
            t = msg.get("type")
            if t == "user_message":
                cid = msg.get("client_msg_id")
                text_ = (msg.get("content") or "").strip()
                raw_ids = msg.get("attachment_ids") or []
                if not isinstance(raw_ids, list):
                    await reject("附件参数非法", cid, running=session_id in hub.running)
                    continue
                try:
                    attachment_ids = _parse_attachment_ids(raw_ids)
                except (TypeError, ValueError):
                    await reject("附件参数非法", cid, running=session_id in hub.running)
                    continue
                if not text_ and not attachment_ids:
                    continue  # 空消息（无字无图）不打断也不回帧
                if len(attachment_ids) > (attachment_service.MAX_ATTACHMENTS_PER_MESSAGE
                                          + attachment_service.MAX_FILES_PER_MESSAGE):
                    await reject(f"单条消息最多 {attachment_service.MAX_ATTACHMENTS_PER_MESSAGE} 张图片"
                                 f"和 {attachment_service.MAX_FILES_PER_MESSAGE} 个文件",
                                 cid, running=session_id in hub.running)
                    continue
                # 投递 / 起 run / steering 的共享接缝（规格 2026-12-16 票 001）：WS 只把
                # rejected 映射回自己的 busy 帧，文案原样带回
                outcome = await deliver_user_message(
                    app.state, hub, session_id, text_,
                    attachment_ids=attachment_ids, client_msg_id=cid,
                    speaker_user_id=actor["id"])
                if outcome["status"] == "rejected":
                    await reject(outcome["message"], cid, running=outcome["running"])
            elif t == "ask_submit":
                # declined 是「不再提问，自行决定」的机器标记（ADR-0032）：门禁据此解除本会话的
                # 强制澄清。旧客户端不带该字段，按 False 处理，提问链路本身不受影响。
                resolved = await hub.submit_answers(session_id, msg.get("answers") or [],
                                                    bool(msg.get("declined")))
                if not resolved and session_id not in hub.running:
                    await emit(session_id, {"type": "interaction_expired"})
            elif t == "confirm":
                resolved = await hub.resolve_confirm(session_id, bool(msg.get("approved")))
                # 挂起点不在（进程重启/执行早已收口）且确实没在跑，才回帧收口幽灵卡：
                # 少这一帧的话前端点「确认写入」零反馈，卡片永远停在可点状态。
                # 仍在跑时不回：那多半是连点第二下，真实结果正在路上，回帧会把好卡打成已中断。
                if not resolved and session_id not in hub.running:
                    await emit(session_id, {"type": "interaction_expired"})
            elif t == "cancel":
                hub.cancel(session_id)
            elif t == "compact":
                if session_id in hub.running:
                    await emit(session_id, {"type": "busy", "message": "会话正在执行中，无法压缩"})
                    continue

                async def send_local(event: dict):
                    # 基线适配（控制方裁定）：hub 已是 per-session emit 槽（d86f9b5），
                    # brief 中 hub.emit 单槽判断落为 emit_event 定向下发
                    await hub.emit_event(session_id, event)

                async def do_compact():
                    hub.running.add(session_id)
                    hub.compacting.add(session_id)  # 压缩无工具边界，插话要区别拒绝
                    try:
                        # compacting 起始帧由 compaction_service.compact 单点下发（skip 分支不发）：
                        # 这里再发一次，聊天流就会叠两条「压缩中」，而自动压缩路径本来没有这帧，两处发帧迟早对不上
                        cfg = await config_getter_for(app.state, session_id, actor["id"])
                        llm = llm_factory_for(app.state, cfg)
                        keep = int(cfg.get("agent.compact_keep_recent", 8))
                        await compaction_service.compact(
                            app.state.session_factory, llm, session_id, send_local, keep)
                    finally:
                        hub.running.discard(session_id)
                        hub.compacting.discard(session_id)

                asyncio.create_task(do_compact())
    except WebSocketDisconnect:
        hub.drop_emit(session_id, emit)  # 断连清槽防僵尸（仅清自己注入的槽）
        pass
