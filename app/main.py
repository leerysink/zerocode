import asyncio, logging, os, sys
from contextlib import asynccontextmanager, suppress
from fastapi import FastAPI
from sqlalchemy import bindparam, text as _sql
from app.db import make_engine, make_session_factory, run_migrations
from app.deploy.hub import DeployHub
from app.hub import ChatHub

logger = logging.getLogger(__name__)


def _harden_console_streams() -> None:
    """中文 Windows 控制台（GBK）打不出 `✓ ✗ ▶`：默认 strict 编码会让整条日志被 logging
    吞成「--- Logging error ---」，用户看到的是一坨 traceback 而不是启动步骤。
    把 errors 降级成 replace（那几个字符变 `?`，行不丢）；UTF-8 终端里仍然是原样字形。"""
    for stream in (sys.stdout, sys.stderr):
        with suppress(Exception):        # pytest/uvicorn 可能换成不支持 reconfigure 的对象
            stream.reconfigure(errors="replace")


_harden_console_streams()

# 部署流程的步骤日志（app.deploy.engine 里 INFO 级的「▶ 启动预览 / ✓ 迁移完成 / ✗ 失败」）要在
# backend 控制台窗口真的看得见：Python 的 lastResort handler 只放行 WARNING 及以上。
# 刻意不用 force——宿主（测试、uvicorn --log-config）已配置根 logger 时保持原样。
logging.basicConfig(level=os.environ.get("ZEROCODE_LOG_LEVEL", "INFO").upper(),
                    stream=sys.stdout,
                    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")

async def _watchdog_tick(engine, hub) -> list[int]:
    """单次巡检：将 status='running' 且超 10 分钟无活动的会话标记为 error（spec §7 崩溃恢复）。

    ask/confirm future 仍挂起的会话属用户作答期间（G2 裁定 timeout=0 不限时，
    updated_at 停更是正常等待而非崩溃），跳过不标并记录日志。返回本次标记的会话 id。

    另一条同等重要的判据是 `sid not in hub.running`：**本进程还在跑的会话一律不是孤儿**。
    `updated_at` 只在 run 起止时落库，中间的工具轮不 touch 它，于是一轮超过 10 分钟的长作业
    （读几十个文件、连续写文件）会被误标成 error，而 runner 仍在跑——前端拿 error 复位执行态，
    用户看到「像挂了其实还在跑」。需求澄清模式把单轮拉得更长，这条撞上的概率显著上升（ADR-0032）。
    进程重启/崩溃后 hub.running 是空的，所以加了这条判据仍保留崩溃恢复的本职。
    """
    async with engine.begin() as conn:
        stale = (await conn.execute(_sql(
            "SELECT id FROM chat_session "
            "WHERE status='running' AND updated_at < now() - interval '10 minutes'"))).scalars().all()
        to_mark = [sid for sid in stale
                   if sid not in hub.ask_futures and sid not in hub.confirm_futures
                   and sid not in hub.running]
        skipped = [sid for sid in stale if sid not in to_mark]
        if to_mark:
            await conn.execute(_sql(
                "UPDATE chat_session SET status='error' WHERE id IN :ids").bindparams(
                bindparam("ids", expanding=True)), {"ids": to_mark})
        if skipped:
            logger.info("watchdog 跳过挂起 ask/confirm 的会话（用户作答期间，非崩溃）: %s", skipped)
        return to_mark

async def _watchdog(engine, hub):
    """孤儿 running 会话恢复：每 60s 巡检一次，崩溃重启后超 10 分钟无活动的标记为 error。"""
    while True:
        await asyncio.sleep(60)
        try:
            await _watchdog_tick(engine, hub)
        except Exception:
            logger.exception("watchdog 巡检失败")

async def _deploy_startup(app: FastAPI) -> None:
    """部署环境的启动准备（Task 12 / 裁定 D-3）：孤儿 dev 栈清理 → zcnet → sqlrunner 镜像 →
    prod 启动对账（Task 8 / 04 §6）。

    各步兜底、全部非致命：Docker Desktop 没开只意味着「预览暂不可用」，绝不能把平台启动卡死
    或带崩——所以只在模块内按**属性名**取用（deploy_engine.cleanup_orphans 等），测试替身可拦。
    """
    from app.deploy import engine as deploy_engine, provision, sqlrun
    try:
        await deploy_engine.cleanup_orphans(app.state.session_factory,
                                            notify=app.state.deploy_hub.publish)
    except Exception:
        logger.exception("部署环境启动清理失败（Docker 未启动？）")
    try:
        await provision.ensure_zcnet()
    except Exception:
        logger.exception("部署环境启动准备失败：docker 网络 zcnet（首次预览时会重试）")
    try:
        await sqlrun.build_if_missing()
    except Exception:
        logger.exception("sqlrunner 镜像构建失败（首次预览时会重试）")
    # Task 8（04 §6）：中断发布记账收口 + prod 状态按容器实况复位。同样非致命——Docker 没开
    # 只意味着发布/正式环境暂不可用；只碰 prod 自己的状态列，不触发 dev 清理（cleanup_orphans 只管 dev 栈）。
    try:
        from app.deploy import prod as deploy_prod
        await deploy_prod.reconcile(app.state.session_factory,
                                    notify=app.state.deploy_hub.publish)
    except Exception:
        logger.exception("prod 启动对账失败（Docker 未就绪？）")
    # M3-b（§6.6/§7）：商店残留影子库清理 + 受管实例代码分叉对账。非致命。
    try:
        from app.store import reconcile as store_reconcile
        await store_reconcile.reconcile_store(app.state.session_factory)
    except Exception:
        logger.exception("商店启动对账失败")


def create_app(database_url: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = make_engine(database_url)
        app.state.engine = engine
        app.state.session_factory = make_session_factory(engine)
        app.state.hub = ChatHub()
        # 技能安装器出站 httpx transport：生产为 None（真实网络），测试注入 httpx.MockTransport。
        app.state.skills_http_transport = None
        # 部署发布套件（Task 12）：事件总线（WS /ws/deploy/{app_id} 的订阅源）+ 长任务句柄表
        app.state.deploy_hub = DeployHub()
        app.state.dev_tasks = {}
        await run_migrations(engine)
        await _deploy_startup(app)
        # 沙箱产物目录孤儿清扫（ADR-0066 / US-33）：崩溃或 kill -9 后 run 收口没跑，
        # 宿主临时目录会攒下来。只收陈旧的，见 sweep_orphan_scratches 的理由。
        from app.agent.python_tools import sweep_orphan_scratches
        sweep_orphan_scratches()
        # 沙箱出口 router（ADR-0066 决策 3）：起好并应用 nft 规则，沙箱共享它的 netns。
        # 失败不卡平台启动——沙箱运行时会回一句可读引导，而不是静默变成无过滤。
        from app.agent.sandbox_egress import ensure_egress_router
        try:
            await ensure_egress_router()
        except Exception:
            logger.warning("沙箱出口 router 启动失败，run_python/run_shell 将不可用", exc_info=True)
        # Android 壳构建队列（ADR-0042）：单 worker 串行；启动时把残留 building 收口成 failed。
        from app.deploy.apkbuild import ApkBuilder
        app.state.apk_builder = ApkBuilder(app.state.session_factory)
        await app.state.apk_builder.start()
        # 小程序构建/上传队列（ADR-0044/0045）：与 APK 并列但互不阻塞，启动时收口残留任务。
        from app.deploy.mpbuild import MiniprogramBuilder
        app.state.mp_builder = MiniprogramBuilder(app.state.session_factory)
        await app.state.mp_builder.start()
        watchdog = asyncio.create_task(_watchdog(engine, app.state.hub))
        # IM 渠道（规格 2026-12-16）：渠道连接与桥接跑在后端进程内（lifespan 后台任务）；
        # 渠道默认关闭 → 启动时零外部连接。
        from app.im.manager import ChannelManager
        app.state.im_manager = ChannelManager(app.state)
        await app.state.im_manager.start()
        # 应用资源监控·磁盘低频采集循环（Ticket 001，规格 docs/specs/2026-09-28-app-metrics.md）。
        # 先睡后采（同 _watchdog），故启动与测试期内都不触发；单拍异常在循环内吞掉，带不崩平台。
        from app.deploy import metrics as deploy_metrics
        metrics_disk = asyncio.create_task(deploy_metrics.disk_loop(app))
        # 应用资源监控·容器高频采集循环（Ticket 004：CPU/内存，docker stats 轮询）。
        metrics_container = asyncio.create_task(deploy_metrics.container_loop(app))
        # 聊天图片附件（Task 5）：孤儿附件 24h 清理循环，先睡后清，单拍异常循环内吞掉。
        from app.services import attachment_service
        attachment_cleanup = asyncio.create_task(
            attachment_service.cleanup_loop(app.state.session_factory))
        yield
        watchdog.cancel()
        with suppress(asyncio.CancelledError):
            await watchdog  # 等取消落地，避免事件循环关闭时报 pending task 警告
        metrics_disk.cancel()
        with suppress(asyncio.CancelledError):
            await metrics_disk
        metrics_container.cancel()
        with suppress(asyncio.CancelledError):
            await metrics_container
        attachment_cleanup.cancel()
        with suppress(asyncio.CancelledError):
            await attachment_cleanup
        await app.state.apk_builder.close()
        await app.state.mp_builder.close()
        await app.state.im_manager.close()
        # 优雅退出：停掉仍在跑的 dev 栈（prod 不受影响，FR3-04）；同样不得因 Docker 侧异常而卡住关闭
        try:
            from app.deploy import engine as deploy_engine
            from app.deploy.settings import deploy_cfg
            cfg = await deploy_cfg(app.state.session_factory)
            await deploy_engine.stop_all_dev_on_exit(app.state.session_factory, cfg,
                                                     notify=app.state.deploy_hub.publish)
        except Exception:
            logger.exception("退出清理 dev 栈失败")
        await engine.dispose()

    from app.api.config_api import router as config_router
    from app.api import workspaces, sessions, files, models
    from app.api.ws import router as ws_router
    app = FastAPI(title="造坞", lifespan=lifespan)
    # 控制台由本进程直接托管（不起 nginx），消息接口的大会话首包可达 ~1 MB；没有这层压缩，
    # 公网上就是原样传输。全仓无 SSE/StreamingResponse，压缩不存在缓冲流式响应的风险。
    from fastapi.middleware.gzip import GZipMiddleware
    app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)
    # 登录体系（Ticket 002 / ADR-0003）：/api/auth register/login/logout/me（guard 中间件在后续票接入）
    from app.api import auth as auth_api
    app.include_router(auth_api.router)
    # 账号列表（规格 2026-11-16 §5.1）：共享管理选人，任一登录账号可读
    from app.api import users as users_api
    app.include_router(users_api.router)
    app.include_router(config_router)
    app.include_router(workspaces.router)
    app.include_router(sessions.router)
    app.include_router(files.router)
    # 版本线远端仓库（ADR-0103）：/api/git/tokens、/api/fs/git/remote*、/api/fs/git/push|pull
    from app.api import git_remote as git_remote_api
    app.include_router(git_remote_api.router)
    app.include_router(models.router)
    # 聊天图片附件（Task 4）：POST /api/sessions/{id}/attachments 上传、GET /api/attachments/{id} 读取
    from app.api import attachments as attachments_api
    app.include_router(attachments_api.router)
    # preview_page 截图读取（规格 2026-10-31）：GET /api/browser/shots/{session_id}/{filename}
    from app.api import browser_shots as browser_shots_api
    app.include_router(browser_shots_api.router)
    # 部署发布套件（Task 6）：/api/apps 创建/校验 slug/列表/详情
    from app.api import apps as apps_api
    app.include_router(apps_api.router)
    # 运行日志：GET /api/apps/{id}/logs/{env}（页面「查看日志」的历史来源，与 apps_api 同前缀）
    from app.api import runtime_logs
    app.include_router(runtime_logs.router)
    # 应用资源监控：GET /api/apps/{id}/metrics/current（Ticket 001，与 apps_api 同前缀、独立模块）
    from app.api import metrics as metrics_api
    app.include_router(metrics_api.router)
    # Agent 工具度量聚合：GET /api/agent/tool-metrics（2026-11-10，只读旁路统计）
    from app.api import agent_metrics as agent_metrics_api
    app.include_router(agent_metrics_api.router)
    # 应用 DB 操作台：/api/apps/{id}/db/*（与 apps/metrics 同前缀、独立模块，设计 2026-09-28）
    from app.api import db_admin as db_admin_api
    app.include_router(db_admin_api.router)
    # 部署发布套件（Task 12）：/ws/deploy/{app_id} 部署事件流（须在静态托管之前，路由不被 SPA 吞掉）
    from app.api import deploy_ws
    app.include_router(deploy_ws.router)
    # 部署发布套件（Task 5）：/api/system/nics 网卡候选（局域网地址选择的数据源）
    from app.api import system
    app.include_router(system.router)
    # 应用商店（M3-a）：/api/store 与上架入口 /api/apps/{id}/release
    from app.api import store as store_api
    app.include_router(store_api.router)
    app.include_router(store_api.apps_ext)
    # 账号治理台（规格 2026-11-23 / ADR-0067~0070）：/api/admin 账号名册、封禁、配额、邀请码
    from app.api import admin as admin_api
    app.include_router(admin_api.router)
    # IM 渠道配置（规格 2026-12-16）：/api/admin/im-channels 渠道开关与凭据（治理台，仅管理员）
    from app.api import im as im_api
    app.include_router(im_api.router)
    app.include_router(im_api.user_router)
    app.include_router(im_api.apps_router)
    # 账户级技能库（Ticket 001 / ADR-0004）：/api/skills 列表 + 直链安装
    from app.api import skills as skills_api
    app.include_router(skills_api.router)
    # 工作区记忆面板（Ticket 007）：/api/workspaces/{id}/memory，与 memory_write 工具同一份数据
    from app.api import memories as memories_api
    app.include_router(memories_api.router)
    app.include_router(ws_router)

    # ---- 全局登录 guard（Ticket 002 / ADR-0003）：/api/* 除 /api/auth/* 外一律要求会话 ----
    # /ws/* 属 WebSocket scope 不经 http 中间件，已在 Ticket 009 收口（ws/deploy_ws 端点内
    # 自行 by_token 鉴权，未登录拒 close 4401）；静态资源（SPA）不拦。
    # actor 挂 request.state.actor 供业务层取用；by_token 命中即续期（store 侧既有同款语义）。
    from fastapi.responses import JSONResponse

    @app.middleware("http")
    async def auth_guard(request, call_next):
        path = request.url.path
        if path.startswith("/api") and not path.startswith("/api/auth"):
            from app.store import identity
            actor = await identity.by_token(
                request.app.state.session_factory,
                request.cookies.get(identity.ACTOR_COOKIE))
            if actor is None:
                return JSONResponse({"detail": "未登录"}, status_code=401)
            request.state.actor = actor
        return await call_next(request)

    # ---- 前端静态托管（Task 15）：挂载 frontend/dist，SPA 回退 index.html ----
    import os
    from pathlib import Path
    from fastapi.responses import JSONResponse
    from fastapi.staticfiles import StaticFiles
    from starlette.exceptions import HTTPException as StarletteHTTPException
    dist = Path(os.environ.get("ZEROCODE_FRONTEND_DIST",
                               Path(__file__).resolve().parents[1] / "frontend" / "dist"))
    if dist.is_dir():
        index_file = dist / "index.html"

        class SpaStaticFiles(StaticFiles):
            """入口 HTML 每次向服务器校验，哈希分块照旧。

            分块文件名带内容哈希，内容一变名字就变，长缓存安全；index.html 是链路里唯一
            不带哈希的入口，只给 ETag 而不给 Cache-Control 时浏览器会按启发式有效期
            （RFC 7234 §4.2.2，经验值约 (now - last-modified) * 10%）判定「还能直接用」，
            连条件请求都不发——于是旧 index.html 连同它引用的那批旧哈希分块一起在本地复活，
            前端重新部署后用户仍看旧界面（2026-11-06 演示机实测）。no-cache 不是「不缓存」，
            而是「用前必须回源」，命中 ETag 就走 304，代价只是一次空响应。
            """

            def file_response(self, full_path, stat_result, scope, status_code=200):
                response = super().file_response(full_path, stat_result, scope, status_code)
                if str(full_path).endswith(".html"):
                    response.headers["Cache-Control"] = "no-cache"
                return response

        spa = SpaStaticFiles(directory=dist, html=True)
        app.mount("/", spa, name="spa")

        # SPA 回退：非 /api、/ws 的 GET 请求未命中静态文件时回退 index.html；
        # API/WS 路径保持 JSON 404，不吞掉后端自身的 404 语义。
        # 走 spa.get_response 而不是直接 FileResponse：那套 header 与 If-None-Match→304 的
        # 判定都在 StaticFiles 里，自己 new 一个 FileResponse 会静默丢掉条件请求支持。
        @app.exception_handler(404)
        async def spa_fallback(request, exc: StarletteHTTPException):
            if (request.method in ("GET", "HEAD") and index_file.is_file()
                    and not request.url.path.startswith(("/api", "/ws"))):
                return await spa.get_response("index.html", request.scope)
            return JSONResponse({"detail": exc.detail}, status_code=404)
    return app

app = create_app()
