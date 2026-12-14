# app/api/runtime_logs.py
"""运行日志 REST：`GET /api/apps/{app_id}/logs/{env}`。

一次请求拼两路来源（平台步骤行 + **那一侧栈**的容器输出），归并逻辑在 `app/deploy/logs.py`——
Agent 的 `preview_logs` 工具读的是同一个收集器，两路口径不会漂移。
实时增量继续走 `/ws/deploy/{app_id}` 的 `runtime_log` 事件（带 `seq` 与 `env`，前端据此与 REST 历史去重）。

旧的 `/dev/logs` 已删除且不留转发（ADR-0089）：一个只通 dev 的端点名字会一直诱使前端把 prod 段
指过去，而环境现在是这条链的一个普通维度。

刻意单独成模块而不是塞进 app/api/apps.py：前缀同为 /api/apps，路由互不干涉，
而 apps.py 已经很大，日志这条链的三道闸（env 白名单、since 白名单、services 白名单）不适合再塞进去。
"""
from fastapi import APIRouter, HTTPException, Request

from app.deploy.errors import DeployError
from app.deploy.logs import MAX_TAIL, VALID_ENVS, collect_runtime_logs, validate_since
from app.services import app_service

router = APIRouter(prefix="/api/apps")

__all__ = ["router", "MAX_TAIL", "VALID_ENVS"]     # MAX_TAIL 仍是既有测试的导入锚（tests/test_dev_logs.py 从这里取）


@router.get("/{app_id}/logs/{env}")
async def runtime_logs(request: Request, app_id: int, env: str, tail: int = 200,
                       since_seq: int = 0, since: str | None = None,
                       services: str | None = None):
    """某环境的运行日志（平台步骤行 + 容器输出，按时间归并）。

    `env` 过白名单：非法值 400——它会拼进 `docker compose -f <env>-compose.yml`，
    不校验就是把外部输入递到命令行参数里。
    `since` 只收相对量（5m/30m/1h/24h），同样 400 兜住——它会原样进 docker 命令行。
    `tail` 夹在 [1, MAX_TAIL]：手改 URL 传个 999999 不该把平台内存里的历史连锅端走。
    `since_seq` 只要平台侧 seq 大于它的行——不开 WS 时前端可用它做增量轮询。
    """
    if env not in VALID_ENVS:
        raise HTTPException(400, f"非法环境: {env}（仅 {'/'.join(VALID_ENVS)}）")
    try:
        window = validate_since(since)
    except DeployError as e:
        raise HTTPException(e.status, str(e))
    sf = request.app.state.session_factory
    hub = request.app.state.deploy_hub
    actor = request.state.actor
    # 归属过滤沿用旧 `/dev/logs` 的严格口径：按当前账号筛，**不给创始人 bypass**
    # （`tests/test_app_sharing.py` 的 FENCED 矩阵把「非所有者 404」钉成契约；metrics 那种
    #  创始人看全部是另一个域的裁定，不在这里悄悄换轨）
    try:
        # Ticket 003：dev 段随预览对被共享者开放（只读、不产生版本）。
        # prod 段不随（票 002 / 规格 US-05）：共享语义是「试用这个应用」，不含观测生产环境。
        app, role = await app_service.get_app_for_user(sf, app_id, actor["id"])
        if env != "dev":
            app_service.require_owner(role)
    except DeployError as e:
        raise HTTPException(e.status, str(e))
    n = min(max(int(tail), 1), MAX_TAIL)
    # 服务筛选：逗号分隔；名字由收集器按该侧 compose 的清单校验（未知 → 400），
    # 因为清单要读渲染产物，只有收集器那一层拿得到。
    svc = [s for s in services.split(",") if s] if services else None
    try:
        body = await collect_runtime_logs(sf, app, hub, env, tail=n,
                                          since_seq=max(int(since_seq), 0),
                                          since=window, services=svc)
    except DeployError as e:
        raise HTTPException(e.status, str(e))
    # 分段可见性的唯一权威来源：仓里没有应用级 role 信号，前端据此渲染，不自己猜
    body["envs"] = list(VALID_ENVS) if role == "owner" else ["dev"]
    return body
