# app/api/deploy_ws.py
"""WS /ws/deploy/{app_id}：订阅 DeployHub，实时下发部署事件（规格 03/04 WS 协议）。

事件来源是 `app.state.deploy_hub`（Task 11 的按应用分槽广播）：引擎与 API 线以
`publish(app_id, event)` 投递，本端点做「队列 → 连接」的搬运，外加一条按角色的裁剪：
被共享者收不到生产侧的帧（`prod_status` / `build_log` / `env=prod` 的步骤行与迁移结果），
与 REST `/logs/{env}` 同一口径。除此之外不解释业务语义。

保活：队列空转 `_KEEPALIVE` 秒就下发一条 `{"type":"ping"}`。前端无需响应——它的作用是
①让 Nginx/代理侧的空闲连接不被掐，②在客户端已经走掉时让下一次 send 抛错，从而走进
`finally` 完成退订（推送型端点不读 receive，断连只能在发送时被发现）。
"""
import asyncio, logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)
router = APIRouter()
_KEEPALIVE = 30.0      # 秒：无事件时的保活探测间隔（测试里改小即可，无需等 30s）

# 生产侧的帧：被共享者不该从这条流里看见（票 002 / 规格 US-05）。
# 判据是「环境」而不是「事件类型是不是 dev 开头」——prod 的迁移结果也带着 env=prod。
_PROD_TYPES = {"prod_status", "build_log"}


def _is_prod_frame(ev: dict) -> bool:
    return (ev.get("type") in _PROD_TYPES
            or (ev.get("type") in ("runtime_log", "migrate_result") and ev.get("env") == "prod"))


async def _may_see_prod(ws: WebSocket, app_id: int, actor: dict) -> bool:
    """这条连接能不能收生产侧的帧：与 REST `/logs/{env}` 同一口径（role == owner）。

    解析失败（应用不可见、已删、库里没这行）按**不能**处理：连接语义不变（历史上这个端点
    对任何登录态都接受订阅），只是少给一份数据。过滤留在这里而不是下沉进 hub——
    hub 不该知道谁能看什么。
    """
    from app.deploy.errors import DeployError
    from app.services import app_service
    try:
        # 与 REST 同一判据：按当前账号筛，不给创始人 bypass（见 api/runtime_logs.py 的注释）
        _app, role = await app_service.get_app_for_user(
            ws.app.state.session_factory, app_id, actor.get("id"))
    except DeployError:
        return False                      # 不可见 / 已删：按最小可见面处理
    except Exception as e:                # 库里查不动也不该把连接打成异常态
        logger.warning("判定 prod 帧可见性失败 app_id=%s: %s", app_id, e)
        return False
    # ADR-0102：应用可见者（所有者 + 被共享者）都收全量帧
    return role in ("owner", "collaborator")


@router.websocket("/ws/deploy/{app_id}")
async def deploy_ws(ws: WebSocket, app_id: int):
    # WS 认证收口（Ticket 009）：未登录拒 4401。拒绝用 accept+close：accept 前 close
    # 会被 uvicorn 转成 HTTP 403，close code 到不了浏览器 onclose。订阅注册在鉴权之后。
    from app.store import identity
    actor = await identity.by_token(
        ws.app.state.session_factory, ws.cookies.get(identity.ACTOR_COOKIE))
    if actor is None:
        await ws.accept()
        await ws.close(code=4401)
        return
    await ws.accept()
    allow_prod = await _may_see_prod(ws, app_id, actor)
    hub = ws.app.state.deploy_hub
    q = hub.subscribe(app_id)
    try:
        await ws.send_json({"type": "hello", "app_id": app_id})
        while True:
            try:
                ev = await asyncio.wait_for(q.get(), timeout=_KEEPALIVE)
            except asyncio.TimeoutError:
                await ws.send_json({"type": "ping"})       # 保活探测；前端无需响应
                continue
            if not allow_prod and _is_prod_frame(ev):
                continue                          # 生产侧的帧不下发给被共享者（票 002）
            await ws.send_json(ev)
    except WebSocketDisconnect:
        pass
    except Exception as e:
        # 推送型端点不读 receive，客户端断开只能在下一次 send 时被发现（RuntimeError 等）：
        # 与正常断连同等收口，只留一条 debug（否则每次关页面都刷一条 ASGI traceback）。
        logger.debug("部署事件流收口 app_id=%s: %s", app_id, e)
    finally:
        hub.unsubscribe(app_id, q)                          # 退订必达，不留僵尸槽
        try:
            await ws.close()
        except Exception:
            pass
