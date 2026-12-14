# app/deploy/logs.py
"""运行日志的两路归并：平台步骤行（DeployHub 环形缓冲，**按环境分槽**）+ 那一侧栈的容器输出。

应用页「查看日志」面板（api/runtime_logs.py）与 Agent 的 `preview_logs` 工具读的是**同一份**结果：
两路各自维护一份归并逻辑早晚漂移，而「Agent 看到的日志」与「用户看到的日志」不一致会让排障
变成两个人各说各话。本模块只做收集与归并，不做限长/遮断/整形——那是各出口的口径
（面板要成批原文，工具要遮断后的短行）。

环境是这条链的一个维度，不是两条链：dev 与 prod 各自的步骤行槽、各自的 compose 文件
（形状来自 `engine.compose_path` 这个唯一出处）。
"""
from datetime import datetime, timezone

from app.deploy import engine
from app.deploy.errors import DeployError

MAX_TAIL = 5000        # 日志面板要的是「最近发生了什么」，不是全量转储

# 时间窗只收相对量：docker 原样接受、没有时区歧义。裸 ISO 在无时区时按**本地时区**解析
# （实测：同一串在不同机器上筛出的窗口不一样），所以一律不收。
VALID_SINCE = ("5m", "30m", "1h", "24h")


def validate_since(value: str | None) -> str | None:
    """空值 = 不限时间窗；白名单之外一律 400——它会拼进 docker 命令行，校验就是防注入面。"""
    if value in (None, ""):
        return None
    if value not in VALID_SINCE:
        raise DeployError(f"非法时间窗: {value}（仅 {'/'.join(VALID_SINCE)}）", status=400)
    return value

# 与 `db_admin_service.ENV_WHITELIST` 同值但**刻意不合并**：那份还牵动 provision.drop_env 等
# 写侧语义，为一个元组把 DB 控制台的依赖引进部署层不值。改环境取值时两处一起看
# （第三处是 `engine.STACK_PROJECT_RE` 里的 `(dev|prod)`）。
VALID_ENVS = ("dev", "prod")

_STATUS_FIELD = {"dev": "status_dev", "prod": "status_prod"}
_URL_FIELD = {"dev": "preview_url", "prod": "prod_url"}


def iso(epoch) -> str:
    """环形缓冲存的是 epoch 秒；给人看的时间转成本地时区 + 秒精度，解析不了就留空。"""
    try:
        return datetime.fromtimestamp(float(epoch), timezone.utc).astimezone().isoformat(
            timespec="seconds")
    except (TypeError, ValueError, OSError):
        return ""


async def collect_runtime_logs(session_factory, app: dict, hub, env: str, *,
                               tail: int = 200, since_seq: int = 0,
                               container_timeout: int = 60,
                               since: str | None = None,
                               services: list[str] | None = None) -> dict:
    """取某应用某环境最近的运行日志（平台步骤行 + 那一侧栈的容器输出，按时间归并）。

    `env` 由调用方保证合法（HTTP 层过 `VALID_ENVS` 白名单）；`tail` 由调用方自行夹取
    （面板 1..MAX_TAIL，Agent 工具 10..300）；`since_seq` 只要平台侧 seq 大于它的行。
    容器侧拿不到（Docker 没开 / 栈没起 / 那一侧的 compose 还没渲染出来）**不报错**：
    note 讲明原因，步骤行照样返回——那正是应用起不来时唯一看得见的线索。

    `container_timeout` 默认 60s（REST 面板）；Agent 的 preview_logs 传 15s，避免一次日志读取卡住整轮对话。
    """
    n = max(int(tail), 1)
    since_seq_from = max(int(since_seq), 0)
    platform = [{"seq": r["seq"], "ts": iso(r["epoch"]), "epoch": r["epoch"],
                 "source": "platform", "service": "平台", "line": r["line"]}
                for r in hub.tail_logs(app["id"], env, limit=n, since_seq=since_seq_from)]
    inventory = await engine.app_compose_services(session_factory, app, env)
    chosen = None
    if services:
        unknown = [s for s in services if s not in inventory]
        if unknown:
            raise DeployError(
                f"未知服务: {', '.join(unknown)}（可选 {'/'.join(inventory) or '无'}）", status=400)
        chosen = list(services)
    container, note = await engine.container_logs(session_factory, app, env, tail=n,
                                                  timeout=container_timeout, since=since,
                                                  services=chosen)
    lines = engine.merge_logs(platform, container)
    # 凭据遮断收口在这里（ADR-0089 决策 6）：`deploy/**` 在文件面板是读禁的，日志是第二条出口；
    # 只在 AI 出口遮、人的出口放行，那条读禁就是纸面承诺。逐行处理——行是面板的渲染单位。
    # 由此带来的既有缺口：跨行凭据（多行 PEM）只能遮到 BEGIN/END 两行，与 Agent 工具的逐行遮断同款。
    # 函数内导入：避免部署层在 import 期就把 agent/embeddings 那条链拉起来。
    from app.services.memory_service import redact_sensitive
    redacted = 0
    for row in lines:
        body, hits = redact_sensitive(str(row.get("line") or ""))
        if hits:
            row["line"] = body
            redacted += hits
    # note 是 docker/compose 的错误原文（可能回显 .env 里的连接串），同样过闸——
    # 不然面板上会留一条与「本段已遮断 N 处」自相矛盾的明文。
    if note:
        note, hits = redact_sensitive(str(note))
        redacted += hits
    return {"lines": lines, "note": note, "env": env, "redacted": redacted,
            "services": inventory,
            "status": app.get(_STATUS_FIELD[env]) or "stopped",
            "url": app.get(_URL_FIELD[env]) or "",
            "last_seq": platform[-1]["seq"] if platform else since_seq_from}
