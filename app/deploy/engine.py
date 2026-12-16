# app/deploy/engine.py
"""dev 环境生命周期（规格 03）：preflight → 渲染 → 迁移 → compose up → 健康等待 → 状态落库+事件。

所有 docker 交互经 async `docker()` 封装，便于测试替身；`run_sqlchange` 与 `preflight_docker`、
两个健康探针（`wait_frontend_health` / `wait_dev_health`）一律以**模块级名字**在本模块内调用
（裁定 D-1），monkeypatch 才生效。
迁移闸门（D-2）：编排顺序 迁移 → compose up，`sqlrun.run_sqlchange` 自带「sqlchange 目录缺失
fail-closed」守卫，此处不再重复预检。
"""
import asyncio, inspect, logging, re, time
from datetime import datetime, timezone
from pathlib import Path
import httpx
from sqlalchemy import text
from app.deploy import compose as compose_mod
from app.deploy import components, externaldb
from app.deploy.errors import DeployError
from app.deploy.manifest import IMPORTED_STACK, load_manifest, validate
# provision_env 按模块级名字引入（同 D-1）：惰性供给在单测里可被 monkeypatch 接管，
# 否则用例会在共享测试实例上真建库建角色（副作用跨用例泄漏）。
from app.deploy.ports import explain_start_failure, port_free
from app.deploy.provision import provision_env, read_cred
from app.deploy.settings import deploy_cfg, health_timeout, preview_probe_host, preview_url
# 迁移入口按模块级名字引入（D-1）：引擎内以 bare name 调用，测试 monkeypatch engine.run_sqlchange 生效
from app.deploy.sqlrun import run_sqlchange, run_external_sqlchange
# 数据轨判据同样按模块级名字引入（D-1）：static 一类不铺轨的栈要跳过迁移闸门
from app.deploy.scaffold import has_data_track

logger = logging.getLogger(__name__)

# 起预览时要「前端 + 后端一起 200」才报 running 的栈。vue3-fastapi 刻意不在名单里：它的后端
# （pip install + uvicorn）通常先于前端（npm install + vite）就绪，只探前端今天不成问题；而存量应用
# 里谁都可能改掉 /api/health 那条路由，给它们补一道探针等于把「能用的预览」变成 240s 后 error。
# 大型栈没这个顾虑：后端冷启动要数分钟，而它本身就是本次交付的对象。
JOINT_HEALTH_STACKS = ("vue3-springboot",)


_FEED_CHUNK = 1024 * 1024   # stdin 灌流分块：APK 这类大文件不能整包进内存


async def docker(*args, cwd=None, on_line=None, timeout=600, feed=None) -> tuple[int, str]:
    """执行一条 docker 命令：stdout+stderr 合流逐行收集（并转给 on_line），返回 (退出码, 末尾 300 行)。

    `feed`（可选）：有 `await read(n)` 的可读流，逐块灌进子进程 stdin（移动端 APK 上传把
    `compose exec -T backend sh -c 'cat > …'` 当写管道用，见 app/deploy/mobile.py）。
    灌流阶段抛错（如体积超限 413）时**必须杀进程再上抛**：只关 stdin 会让容器内的写命令
    正常读到 EOF 并继续执行自己的后续命令，截断被当成成功。
    """
    p = await asyncio.create_subprocess_exec(
        "docker", *args, cwd=cwd,
        stdin=asyncio.subprocess.PIPE if feed is not None else None,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    lines: list[str] = []

    async def _pump():
        assert p.stdout
        while raw := await p.stdout.readline():
            line = raw.decode(errors="replace").rstrip()
            lines.append(line)
            if on_line:
                res = on_line(line)                     # 同步回调（hub.publish）与协程回调都兼容
                if inspect.isawaitable(res):
                    await res

    async def _feed():
        assert p.stdin
        try:
            while chunk := await feed.read(_FEED_CHUNK):
                p.stdin.write(chunk)
                await p.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass                                        # 子进程先退出：原因在 docker 输出里，交给退出码判定
        except BaseException:
            p.kill()                                    # 半个文件不得 mv 转正（见 docstring）
            raise
        finally:
            try:
                p.stdin.close()
            except (BrokenPipeError, ConnectionResetError):
                pass

    pump = asyncio.create_task(_pump())
    feed_task = asyncio.create_task(_feed()) if feed is not None else None

    async def _settle(task):
        """回收子任务：先等 EOF 自然收尾（末行输出是断言来源），超时/取消再兜底 cancel。"""
        try:
            await asyncio.wait_for(task, 10)
        except asyncio.TimeoutError:
            task.cancel()
        except asyncio.CancelledError:
            task.cancel()
            if asyncio.current_task().cancelling():
                raise                                   # 外层取消必须继续传播，不能吞掉

    try:
        code = await asyncio.wait_for(p.wait(), timeout)
    except asyncio.CancelledError:
        # 调用方取消（请求断开）：子进程还在跑就必须杀掉，否则 docker compose exec 会挂着继续写卷。
        p.kill()
        try:
            await asyncio.wait_for(p.wait(), 10)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass
        for t in (pump, feed_task):
            if t is not None and not t.done():
                t.cancel()
        raise
    except asyncio.TimeoutError:
        p.kill()
        # 被杀子进程的 transport 必须在本 loop 关闭前收尾：先回收退出码，再让泵任务读到 EOF 关掉管道，
        # 否则 Windows 上留一条「unclosed transport」的 unraisable 异常（GC 发生在 loop 已关闭之后）。
        try:
            await asyncio.wait_for(p.wait(), 10)
        except asyncio.TimeoutError:
            pass
        await _settle(pump)
        if feed_task is not None:
            await _settle(feed_task)
        raise DeployError(f"docker {' '.join(args[:3])}… 超时（{timeout}s）", status=504)
    # 进程退出时管道里可能还有未读完的尾部输出（compose 的最后一行 Started/ERROR 正是断言与用户
    # 引导的来源），立即 cancel 会丢末行——先让泵任务读到 EOF 自然收尾，超时兜底再 cancel。
    await _settle(pump)
    if feed_task is not None:
        # 灌流异常（体积上限 413 / 读文件失败）原样上抛；_settle 只吞超时与取消，不吞业务异常。
        await _settle(feed_task)
    return code, "\n".join(lines[-300:])


async def preflight_docker() -> None:
    """Docker 引擎可用性前置检查：不可用抛 503 中文引导（规格 03 §5 / D9）。

    D-1（Task 11 审查遗留）：docker CLI 根本不在 PATH 时，`create_subprocess_exec` 抛的是
    FileNotFoundError（不是「子进程退出码非零」），这里同样收口成 503——REST 层才能给出
    可执行的中文引导，而不是冒 500。
    """
    try:
        code, log = await docker("info", "--format", "ok")
    except FileNotFoundError as e:
        raise DeployError(
            "Docker CLI 未安装：请安装并启动 Docker Desktop（设置页「部署环境」可一键启动）",
            status=503) from e
    if code != 0:
        raise DeployError(
            "Docker 未启动或不可用：请打开 Docker Desktop（设置页「部署环境」可一键启动）"
            f"；原始错误: {log[-200:]}", status=503)


async def _app_root(sf, app: dict) -> Path:
    """应用工作区根目录（app_project → workspace.root_path）。"""
    async with sf() as s:
        row = (await s.execute(text(
            "SELECT w.root_path FROM app_project a JOIN workspace w ON w.id = a.workspace_id "
            "WHERE a.id = :i"), {"i": app["id"]})).first()
    if not row:
        raise DeployError("应用不存在", status=404)
    return Path(row[0])


def _compose_meta(app: dict) -> dict:
    """compose 渲染入参归一：app_service.get_app 返回扁平列（dev_port/prod_port），
    而渲染器与引擎取端口走 app.json 风格的 `ports` 映射——两种形态都支持（Task 12 直接传 get_app 结果）。
    """
    ports = app.get("ports")
    if not isinstance(ports, dict):
        ports = {}
    meta = dict(app)
    meta["ports"] = {"dev": ports.get("dev", app.get("dev_port")),
                     "prod": ports.get("prod", app.get("prod_port"))}
    return meta


def render_meta(app: dict, root: Path):
    """compose 渲染输入的单点：**导入应用的形状在 app.json 里，不在 app_project 行上**。

    行字典没有 `services`，直接交给渲染器会让 v1 适配器凭空造一对 frontend/backend，
    于是产出 `build: ../frontend`（项目里可能是 gateway/user/order）与 `8211:None`
    这种废端口映射，还一路无报错——`manifest.as_manifest` 已把那条路堵成显式失败。

    v1 继续用行字典：存量应用的行值与文件值可能已分叉（改名等），改成读文件是一次
    独立的行为变更，不该藏在预览修复里。
    """
    if app.get("stack") == IMPORTED_STACK:
        return load_manifest(root)
    return app


def _dev_port(app: dict):
    ports = app.get("ports")
    if isinstance(ports, dict) and ports.get("dev") is not None:
        return ports["dev"]
    return app.get("dev_port")


async def _set_status(sf, app_id: int, status: str) -> None:
    async with sf() as s:
        await s.execute(text(
            "UPDATE app_project SET status_dev = :st, updated_at = now() WHERE id = :i"),
            {"st": status, "i": app_id})
        await s.commit()


async def _notify(notify, app_id, event) -> None:
    if notify:
        notify(app_id, {"app_id": app_id, **event})


LOG_PREFIX = "[zerocode]"


async def _step(app_id, notify, message: str, *, since: float | None = None,
                level: int = logging.INFO) -> None:
    """预览启动/停止流程的步骤日志。

    双通道：① 平台日志（backend 控制台，start.bat/dev.bat 窗口看得见）；② `runtime_log` 事件（env=dev），
    与容器输出走同一条预览日志流，前端按行渲染即可——用户点「启动预览」后不再只对着
    starting 转圈，而是能看到「预检/渲染/迁移/起栈/健康检查」走到哪一步、各花了多久。
    `since` 给出时附「+秒数」的累计耗时（时间相关，测试只断言前缀与关键字）。
    """
    line = f"{LOG_PREFIX} {message}"
    if since is not None:
        line += f"（+{time.monotonic() - since:.1f}s）"
    logger.log(level, "%s", line)
    await _notify(notify, app_id, {"type": "runtime_log", "env": "dev", "line": line})


def _probe_headers(port: int) -> dict:
    """探针自己带 Host 头：连的是宿主的发布端口，报给应用的却是回环名。

    Vite 5.4.12+/6 起对 Host 头做 DNS-rebinding 校验（`server.allowedHosts`）：裸 IP 与 `localhost`
    无条件放行，其余主机名一律 403「Blocked request」。而容器化部署下探针连的正是
    `host.docker.internal`（`settings.preview_probe_host`），于是**每一个**应用的 dev 预览都会等满
    健康窗口，而浏览器用 IP 访问同一个端口是 200——线上实测过这一次。
    刻意不在应用侧修：存量应用各有一份 AI 生成的 vite.config.js，改模板救不了它们，
    而探针报什么 Host 本来就是平台的事。
    """
    return {"Host": f"localhost:{port}"}


async def _all_200(port: int, paths: tuple, timeout: int, host: str | None = None) -> tuple[bool, str]:
    """轮询到超时为止：给定的一组路径全部 200 才算就绪（任一非 200 就连本轮一起不算过）。

    返回 `(是否就绪, 最后一轮的判定)`，就绪时判定是空串。判定必须带出来：非 200 与拒连在旧实现里
    都被 `except: pass` 吞成同一句「未就绪」，排障时 403 和「端口没起」长得一模一样，只能人进容器
    手搓 curl 才分得开。

    按 deadline 计时而不是「轮数 × 1s」（与 prod.wait_prod_health 同形）：一轮本身要花时间
    （httpx 单请求 2s 超时），按轮数计会把「900s」拖成十几分钟。

    `host` 是探针连应用发布端口用的宿主地址，缺省取 `preview_probe_host()`：应用端口发布在宿主上，
    平台自己跑在容器里时 127.0.0.1 那一侧永远没有监听。
    """
    target = host or preview_probe_host()
    headers = _probe_headers(port)
    last = "未探测"
    # 同 prod.wait_prod_health：本机/宿主端口不走环境代理，也避开 NO_PROXY 带 `[::1]` 时
    # httpx 构造客户端即抛 InvalidURL 的问题
    async with httpx.AsyncClient(timeout=2.0, trust_env=False) as c:
        deadline = time.monotonic() + max(int(timeout), 1)
        while True:
            try:
                results = [(p, (await c.get(f"http://{target}:{port}{p}", headers=headers)).status_code)
                           for p in paths]
                bad = [f"{p} → {code}" for p, code in results if code != 200]
                if not bad:
                    return True, ""
                last = "；".join(bad)
            except Exception as e:
                # 端口没起来时是连接拒绝，与非 200 同判：本轮没过
                last = f"{type(e).__name__}: {e}"
            if time.monotonic() >= deadline:
                return False, last[:200]
            await asyncio.sleep(1)


async def wait_frontend_health(port: int, timeout: int,
                               host: str | None = None) -> tuple[bool, str]:
    """前端健康判定（规格 03 §4.3）：GET `<probe host>:<port>/` 拿到 200 即就绪。"""
    return await _all_200(port, ("/",), timeout, host)


async def wait_dev_health(port: int, timeout: int, backend_path: str,
                          host: str | None = None) -> tuple[bool, str]:
    """dev 联合健康：前端 `/` 与经 dev proxy 打到后端的 `backend_path` 都要 200。

    大型栈后端在容器里 `mvn spring-boot:run`，前端先起、后端后起——只探前端会出现
    「预览已就绪、后端还在编译」的假绿（规格 §5.4）。两个探针都从 dev 端口进：模板的 vite
    `server.proxy` 已把 `/api` 转发到 backend 服务，因此这里不必知道后端端口（它也没对外暴）。
    """
    return await _all_200(port, ("/", backend_path), timeout, host)


def _dev_probe_paths(stack: str) -> tuple[str, ...]:
    """dev 健康探针要打的路径：前端 `/` 必有，联合健康栈再加后端健康路径。

    唯一真相：`start_dev` 的就绪等待与 `probe_dev` 的单轮探针都从这里取，
    健康路径不许出现第二份（漂移的后果是「启动说好了、状态说没好」）。
    """
    if stack in JOINT_HEALTH_STACKS:
        # deploy → services 就地取用是 prod.py 已有的惯例，提到模块顶会变成循环导入
        from app.services.app_service import HEALTH_BY_STACK
        backend = HEALTH_BY_STACK.get(stack) or ""
        if backend:
            return ("/", backend)
    return ("/",)


async def health_paths(app: dict, sf=None) -> tuple[str, ...]:
    """该应用对外健康判定的路径集合——`start_dev` 的就绪等待与 `probe_dev` 的**唯一来源**。

    两处必须同源，否则就是「启动说好了、状态说没好」那种把用户逼进猜谜的自相矛盾。
    v1 按栈取；导入应用按清单的入口服务取。拿不到会话工厂时退回缺省 `/`，
    但**绝不**按 v1 适配器去推导服务——那会凭空造出一对不存在的项目。
    """
    if app.get("stack") != IMPORTED_STACK:
        return _dev_probe_paths(app.get("stack") or "")
    if sf is None:
        return ("/",)
    m = load_manifest(await _app_root(sf, app))
    entry = next((s for s in m.services if s.expose), None)
    return tuple(entry.health) if entry and entry.health else ("/",)


async def wait_health(port: int, timeout: int, paths, host: str | None = None):
    """按给定路径集合等就绪：导入应用的路径由清单声明，不是 `/` 与 `/api/health` 那两条写死的。"""
    return await _all_200(port, tuple(paths), timeout, host)


async def wait_tcp_health(port: int, timeout: int, host: str | None = None):
    """`health: [tcp]` 的显式声明——只看端口有没有人监听，不假装那条 HTTP 路径存在。"""
    target = host or preview_probe_host()
    deadline = time.monotonic() + max(int(timeout), 1)
    while True:
        if not port_free(port, host=target):
            return True, ""
        if time.monotonic() >= deadline:
            return False, f"{target}:{port} 无监听"
        await asyncio.sleep(1)


async def probe_dev(app: dict, timeout: int = 2, sf=None) -> tuple[bool, str]:
    """短等预览探针：在 `timeout` 的 deadline 内轮询「HTTP 可达吗」，不等到就绪为止、不写状态、不发事件。

    刻意不写「单轮」：委托的 `_all_200` 是 deadline 内轮询（一轮里逐路径发请求，deadline 只在一轮
    结束后才检查），所以最坏是**每条路径各 `timeout` 秒**——`timeout=2` 的联合栈两条路径约 4s，
    期间可能跑到第二轮。给 `preview_status` 算时延要按这个上界（4s 而不是 2s），按单轮估会算小一半。
    与 `wait_*_health` 的分工：那两条是启动流程里等到就绪为止（最长 240/900s），
    这条是给 `preview_status` 用的廉价体检——它可能被高频调用，不能起子进程也不能长等。
    返回 `(是否可达, 最后一轮判定)`，判定串形态与 `_all_200` 一致（`"/ → 403"` / `ConnectError: …`）。
    """
    port = _dev_port(app)
    if not port:
        return False, "应用没有 dev 端口"
    paths = await health_paths(app, sf)
    if paths == ("tcp",):
        return await wait_tcp_health(port, max(int(timeout), 1))
    return await _all_200(port, paths, max(int(timeout), 1))


async def start_dev(sf, app: dict, notify=None) -> dict:
    """启动 dev 预览栈：stopped→starting→running（进入 starting 之后任一失败 → error，异常原样上抛）。

    Docker 预检**前置于任何状态变更与事件**（规格 03 §5 / 裁定 task-11-report §8.1）：不可用时不发
    starting 事件、status_dev 保持 stopped、503 中文引导原样上抛（由 REST 层映射状态码）。
    因此 `preflight_docker()` 刻意放在 try **之外**——它抛的 DeployError 不会被下面把状态改写成
    error 的 except 捕获（预检失败 = 状态零变更）。
    """
    app_id = app["id"]
    slug = app.get("slug") or f"app#{app_id}"
    app = _compose_meta(app)
    await preflight_docker()
    t0 = time.monotonic()
    await _step(app_id, notify, f"▶ 启动预览 {slug}（dev）")
    await _step(app_id, notify, "✓ Docker 预检通过", since=t0)
    try:
        await _notify(notify, app_id, {"type": "dev_status", "status": "starting"})
        await _set_status(sf, app_id, "starting")
        root = await _app_root(sf, app)
        bad = manifest_problems(app, root)
        if bad:
            raise DeployError("导入清单有问题，预览未启动：" + "；".join(bad), status=400)
        cred = await read_cred(sf, app["slug"], "dev")
        if not cred:
            cred = await _ensure_dev_cred(sf, app_id, app, root, notify, t0)
        meta = render_meta(app, root)
        compose_mod.ensure_deploy_files(
            root, meta, await components.with_comp_creds(sf, app["slug"], meta, {"dev": cred}))
        port = _dev_port(app)
        await _step(app_id, notify, f"✓ 已渲染 deploy/（dev-compose.yml + .env），dev 端口 {port}",
                    since=t0)
        on_log = None
        if notify:
            async def on_log(line):
                await _notify(notify, app_id, {"type": "runtime_log", "env": "dev", "line": line})
        # 迁移跑不跑的判据只有一份（`externaldb.data_track_plan`），dev 与 prod 共用；
        # 台账落在哪里也只有一个分派点（`migrate_context`）。漏拼一处的后果很安静：
        # 迁移照跑、报绿，台账却写进了客户的库（ADR-0083 决策 4 禁止的那件事）。
        m = render_meta(app, root)
        external = externaldb.is_external(m)
        track = has_data_track(app.get("stack"))
        run_mig, skip_note = externaldb.data_track_plan(stack_tracked=track, external=external)
        if skip_note:
            await _step(app_id, notify, skip_note)
        if run_mig:
            await _step(app_id, notify, f"→ 执行 sqlchange 迁移（dev 库 {cred.get('db', '?')}）")
            pl = externaldb.migrate_context(sf, app_id=app_id, env="dev", manifest=m)
            mig = (await run_external_sqlchange(pl, app_dir=root, env="dev", cred=cred,
                                                on_log=on_log) if pl
                   else await run_sqlchange(root, "dev", cred, on_log=on_log))
        else:
            # 不铺数据轨的栈没有 sqlchange/，run_sqlchange 的 fail-closed 闸门会判 ok=False——那不是
            # 「迁移出错」而是「本栈没有迁移」。短路成成功，是为了让下面的 migrate_result 事件与
            # 「闸门不过应用不起」这条既有纪律都按同一形状走完（不发事件，前端迁移面板会悬在「迁移中」）。
            mig = {"ok": True, "code": 0, "log": skip_note or "该栈不铺数据轨，无迁移可执行"}
        if not mig["ok"]:
            await _step(app_id, notify, "✗ 迁移失败，dev 栈不启动", since=t0, level=logging.WARNING)
        elif run_mig:
            await _step(app_id, notify, "✓ 迁移完成", since=t0)
        await _notify(notify, app_id, {"type": "migrate_result",
                                       "env": "dev", "ok": mig["ok"], "log": mig["log"]})
        if not mig["ok"]:
            raise DeployError(f"dev 迁移失败（sqlrunner 退出码 {mig['code']}），详情见迁移日志")
        await _step(app_id, notify, "→ docker compose up -d 启动 dev 栈")
        code, log = await docker(
            "compose", "-f", str(root / "deploy" / "dev-compose.yml"), "up", "-d",
            cwd=str(root), on_line=on_log)
        if code != 0:
            raise DeployError(f"dev 栈启动失败: {await explain_start_failure(log, docker)}")
        await _step(app_id, notify, "✓ 容器已启动", since=t0)
        cfg = await deploy_cfg(sf)
        stack = app.get("stack") or ""
        timeout = health_timeout(cfg, stack)
        # 健康路径不抄第三份：与 probe_dev 共用 health_paths（v1 取 HEALTH_BY_STACK，
        # 导入应用取清单入口服务声明的那些）
        paths = await health_paths(app, sf)
        backend_path = paths[1] if len(paths) > 1 else ""
        probe = preview_probe_host()
        if stack == IMPORTED_STACK:
            await _step(app_id, notify,
                        f"→ 等待预览就绪（探测 {probe}:{port} 的 {'、'.join(paths)}，"
                        f"最长 {timeout}s）；首次启动可能要数分钟（容器在下依赖与编译），请勿重复点「重启」")
            if paths == ("tcp",):
                ok, verdict = await wait_tcp_health(port, timeout)
                fail = f"dev 预览在健康等待期内端口未开（探测 {probe}:{port}）"
            else:
                ok, verdict = await wait_health(port, timeout, paths)
                fail = (f"dev 预览在健康等待期内未就绪（探测 {probe}:{port}，需 "
                        f"{'、'.join(paths)} 同时 200，详情看 dev 日志）")
        elif backend_path:
            await _step(app_id, notify, f"→ 等待预览就绪（探测 http://{probe}:{port}/ 与后端 {backend_path}，"
                                        f"最长 {timeout}s）；"
                                        f"首次启动可能要数分钟（后端在装依赖与编译），请勿重复点「重启」")
            ok, verdict = await wait_dev_health(port, timeout, backend_path)
            fail = (f"dev 预览在健康等待期内未就绪（探测 http://{probe}:{port}，需前端 / 与后端 "
                    f"{backend_path} 同时 200，后端可能仍在编译，详情看 dev 日志）")
        else:
            await _step(app_id, notify,
                        f"→ 等待前端就绪（探测 http://{probe}:{port}/，最长 {timeout}s）")
            ok, verdict = await wait_frontend_health(port, timeout)
            fail = f"dev 前端在健康等待期内未就绪（探测 http://{probe}:{port}/）"
        if not ok:
            # 带上最后一轮的判定：403（应用答了但不应）与拒连（没人答）是两类完全不同的故障
            raise DeployError(f"{fail}；最后一轮 {verdict}")
        await _set_status(sf, app_id, "running")
        await _step(app_id, notify,
                    f"✓ 预览已就绪 {preview_url(port)}，总耗时 {time.monotonic() - t0:.1f}s")
        await _notify(notify, app_id, {"type": "dev_status", "status": "running"})
        return {"status": "running", "url": preview_url(port)}
    except DeployError as e:
        await _step(app_id, notify,
                    f"✗ 启动预览失败：{str(e).splitlines()[0][:200]}"
                    f"（已耗时 {time.monotonic() - t0:.1f}s）", level=logging.WARNING)
        await _set_status(sf, app_id, "error")
        await _notify(notify, app_id, {"type": "dev_status", "status": "error",
                                       "message": str(e)})
        raise
    except Exception as e:
        await _step(app_id, notify, f"✗ 启动预览失败：{e}（已耗时 {time.monotonic() - t0:.1f}s）",
                    level=logging.WARNING)
        await _set_status(sf, app_id, "error")
        await _notify(notify, app_id, {"type": "dev_status", "status": "error", "message": str(e)})
        raise DeployError(f"启动预览失败: {e}") from e


async def _ensure_dev_cred(sf, app_id: int, app: dict, root: Path, notify, t0: float) -> dict:
    """dev 凭据惰性供给（ADR-0015）：库里没有 `dbcred.<slug>.dev` 时现场建库建角色并登记。

    为什么需要：凭据原先只在 `app_service.create_app` 里生成一次，没有任何补建路径。把应用元数据行
    种子到另一台机器（build-output 预置应用）时，那一行不存在，旧行为是 409「请删除应用后重建」——
    在演示机上等于预置应用全是死的，而重建会连源码目录一起抹掉。

    外部直连的应用**不走这条路**（ADR-0083）：库是使用者自己的，凭据缺位意味着登记丢了。
    此时现场建一个平台同名空库是最坏的处理——应用连客户库、迁移写平台库，两边都不报错。

    三道守卫（缺任一条都比继续跑更便宜）：
    - 供给抛错 → 503：平台库连不上或连接账号无建库权限，属基础设施不可用，与 db_admin 的 503 口径一致；
    - 供给结果缺 db/口令 → 500：对齐 `create_app` 的同款守卫。空口令渲染进 .env 后，大型栈 compose 的
      `${VAR:?}` 会在**文件解析期**拒收，报出来的是 compose 的英文错，比这里早失败难懂得多；
    - 凭据健在时本函数根本不被调用（调用方判空），存量库的口令永不被换掉。
    """
    slug = app.get("slug") or f"app#{app_id}"
    if externaldb.is_external(render_meta(app, root)):
        raise DeployError("这个应用直连你自己的库，但 dev 侧的库登记缺失（凭据没有落进平台库）："
                          "请在导入清单的连接表单里重新登记 dev 库", status=409)
    await _step(app_id, notify, f"→ dev 凭据缺失，现场供给分库 {slug}_dev")
    try:
        cred = await provision_env(sf, slug, "dev")
    except DeployError:
        raise                                     # 已带状态码与中文引导，原样上抛不套壳
    except Exception as e:
        raise DeployError(f"dev 分库供给失败（{slug}_dev）：{e}", status=503) from e
    if not (cred or {}).get("db") or not cred.get("password"):
        raise DeployError(f"dev 分库供给结果不完整（{slug}_dev），"
                          f"请检查平台库连接账号是否具备建库建角色权限", status=500)
    await _step(app_id, notify, f"✓ dev 分库已供给并登记凭据（{cred['db']}）", since=t0)
    return cred


async def prod_roles_for(sf, app: dict) -> tuple[str, ...]:
    """按应用取 prod 镜像角色：导入应用从 app.json 取服务名，其余从栈映射取。

    单点在这里，是因为调用方手上通常只有 `app_project` 行——让它们各自记得先去读清单，
    就一定有人漏，而漏了的症状是「删记录时白 rmi 一个不存在的 tag」这种没人会去查的空跑。
    """
    if app.get("stack") != IMPORTED_STACK:
        return compose_mod.prod_roles(app.get("stack"))
    return compose_mod.prod_roles(load_manifest(await _app_root(sf, app)))


def manifest_problems(app: dict, root: Path) -> list[str]:
    """起栈/发布前重判一遍清单（规格 US-06）。

    为什么不能省：清单对 AI 只读、由**人**在工作台改（票 008 的设计），而创建时那一次
    校验早就过去了。人改坏一格（两个入口服务、上下文越界、依赖指向不存在的服务）如果不
    在这里拦住，症状是 `docker compose up` 甩一句英文的 undefined service——发生在用户
    已经点了启动之后。

    **刻意不放进 `render_meta`**：那条函数停止链路也在用，而停栈是栈卡死时唯一的自救通道
    （见 stop_dev 的注释）。清单坏了要能停得下来，所以只在启动与发布两处判。
    """
    if app.get("stack") != IMPORTED_STACK:
        return []
    return validate(load_manifest(root))


async def stop_dev(sf, app: dict, notify=None) -> dict:
    """停止 dev 栈（幂等：栈本就不在时 compose 返回 0，状态同样落 stopped）。

    停之前先 ensure 一遍 deploy/：大型栈的 dev-compose 里密钥位带 `${VAR:?}`，而那是 compose 的**文件
    解析期**闸门——`.env` 被手工清空时连 `down` 都会 exit=1，于是下面这个「非零只记 warning」的收口
    会把一台还在跑的栈报成已停止（端口不释放，restart 跟着挂）。ensure 是幂等的（内容一致就不写），
    正常情形下这一步零成本；凭据照常从库里供给，缺位时 ensure 的单向推进语义会沿用 .env 既有值。
    `--remove-orphans` 补另一半：down 按文件里的服务名移除，模板改过名（redis → appredis）时旧名容器会留下。
    """
    app_id = app["id"]
    t0 = time.monotonic()
    await _step(app_id, notify, f"▶ 停止预览 {app.get('slug') or f'app#{app_id}'}（dev）")
    root = await _app_root(sf, app)
    await _notify(notify, app_id, {"type": "dev_status", "status": "stopping"})
    cred = await read_cred(sf, app["slug"], "dev") or {}
    try:
        meta = render_meta(_compose_meta(app), root)
        compose_mod.ensure_deploy_files(
            root, meta, await components.with_comp_creds(sf, app["slug"], meta, {"dev": cred}))
    except Exception as e:
        # 补位是新加的抛点（只读目录、未支持的栈……），它不许把「点得动的停止」变成点不动：
        # 停栈是栈卡死时唯一的自救通道（restart 也走它），补不上位就拿现有文件照 down。
        logger.warning("停栈前补位 deploy/ 失败，按现有文件尝试 down: %s\n%s", app.get("slug"), e)
    code, log = await docker("compose", "-f", str(root / "deploy" / "dev-compose.yml"), "down",
                             "--remove-orphans", cwd=str(root))
    if code != 0:
        logger.warning("dev 栈停止命令返回非零（仍按 stopped 收口）: %s\n%s", app.get("slug"), log[-300:])
    await _set_status(sf, app_id, "stopped")
    await _notify(notify, app_id, {"type": "dev_status", "status": "stopped"})
    await _step(app_id, notify, "✓ 预览已停止", since=t0)
    return {"status": "stopped"}


async def down_app_stacks(slug: str) -> list[str]:
    """按 compose 项目名 down 掉该应用的 dev 与 prod 栈，返回未停净的告警（自身不抛）。

    与 stop_dev 的分工：那条是用户点「停止预览」（要发事件、写状态、先补 deploy/）；这条是删除应用的
    收口——记录马上就没了对谁说状态都没意义，只要把容器和端口放掉。刻意不读 deploy/*.yml：模板里
    密钥位带 `${VAR:?}`，那是 compose 的文件解析期闸门，`.env` 被清空时按文件 down 会 exit=1，
    按项目名 down 不受影响。
    """
    warnings: list[str] = []
    for env in ("dev", "prod"):
        project = f"zc-{slug}-{env}"
        try:
            code, log = await docker("compose", "-p", project, "down", timeout=120)
            if code != 0:
                warnings.append(f"{project} 未停净: {log[-200:]}")
        except Exception as e:
            warnings.append(f"{project} 停止失败: {e}")
    return warnings


async def restart_dev(sf, app: dict, notify=None) -> dict:
    await stop_dev(sf, app, notify)
    return await start_dev(sf, app, notify)


async def dev_status(sf, app: dict) -> dict:
    root = await _app_root(sf, app)
    code, log = await docker("compose", "-f", str(root / "deploy" / "dev-compose.yml"), "ps",
                             "--format", "json", cwd=str(root))
    row = await get_status_dev(sf, app["id"])
    return {"status_dev": row, "compose_ps": log if code == 0 else "",
            "url": preview_url(_dev_port(app))}


# ---------- 预览日志（「查看日志」面板的容器侧来源） ----------

_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})?")
# 容器内 npm/vite/pip 自己发的 ANSI 控制序列：`compose --no-color` 只管 compose 自己的前缀着色，
# 管不到子进程；面板是 <pre>，转义字节会原样显示成 `[33m` 之类乱码，所以入口就剥掉。
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")


def strip_ansi(text: str) -> str:
    """剥掉子进程自己发的 ANSI 转义序列（`--no-color` 只管 compose 自己的前缀着色）。

    容器输出与平台步骤行都可能带（sqlrunner 的输出经 on_log 原样进环形缓冲），
    面板是 `<pre>`、模型上下文是纯文本，留着就是 `[33m` 这类乱码。
    """
    return _ANSI_RE.sub("", text)


def _split_ts(s: str) -> tuple[float | None, str, str]:
    """剥掉开头的 ISO 时间戳，返回 (epoch, ISO, 剩余文本)；不是时间戳开头则 (None, "", 原文)。

    fromisoformat 吃不上下纳秒（>6 位小数），先截到微秒；解析不出来当作没有时间戳——
    归并时这类行沉到末尾，宁可时间位置不精确，也不把用户的日志丢掉。
    """
    t = s.strip()
    m = _TS_RE.match(t)
    if not m:
        return None, "", t
    frac = (m.group(2) or "")[:6]
    stamp = m.group(1) + (f".{frac}" if frac else "") + (m.group(3) or "Z")
    try:
        dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None, "", t
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp(), dt.isoformat(), t[m.end():].lstrip()


def _clean_service(name: str) -> str:
    """compose 的前缀是 `backend-1   `（副本序号 + 对齐空格）：显示成 `backend` 就够。"""
    return re.sub(r"-\d+$", "", name.strip())


def parse_compose_logs(out: str, tail: int = 200) -> list[dict]:
    """容器输出转成行记录 → {source: container, service, ts, line}。

    compose 各版本前缀形态不一致，实测三种都要认（面板里既不能重复一串纳秒，也不能把
    服务名丢进正文）：
      A `backend-1   | 2026-09-20T16:56:16.131035319Z 文本`  ← 本机 compose 实测（时间戳在竖线**后**）
      B `2026-09-20T14:27:58.123456789Z backend  | 文本`     ← 时间戳在竖线前
      C `2026-...Z 文本` / 纯文本                             ← 无竖线（compose 自己的进度行等）
    分隔符只切一次：消息正文里再出现 ` | ` 不会被继续切开。
    """
    rows: list[dict] = []
    for raw in out.splitlines():
        raw = strip_ansi(raw)                             # 子进程自己的转义序列，面板不认
        if not raw.strip():
            continue
        left, sep, right = raw.partition(" | ")
        if sep:
            l_epoch, l_iso, l_rest = _split_ts(left)
            if l_epoch is not None:                       # 形态 B
                service, epoch, iso, body = _clean_service(l_rest), l_epoch, l_iso, right.strip()
            else:                                         # 形态 A
                service, epoch, iso, body = _clean_service(left), None, "", right.strip()
        else:
            service = ""
            epoch, iso, body = _split_ts(raw)
        if epoch is None:                                 # 时间戳可能还挂在正文头部（形态 A）
            epoch, iso, body = _split_ts(body)
        rows.append({"source": "container", "service": service, "ts": iso, "epoch": epoch,
                     "line": body.rstrip()})
    return rows[-max(int(tail), 1):]


def merge_logs(*groups: list[dict]) -> list[dict]:
    """多来源日志按时间归并：同刻保持组内原序（stable），无时间戳的行沉底；`epoch` 只用于排序不外传。"""
    flat = [r for g in groups for r in g]
    flat.sort(key=lambda r: (r.get("epoch") is None, r.get("epoch") or 0.0))
    return [{k: v for k, v in r.items() if k != "epoch"} for r in flat]


def compose_path(root, env: str):
    """env → 那一侧的 compose 文件路径。**唯一形状**：起栈、发布、读日志都从这里取，
    免得「dev-compose.yml」这个字面量散落成三份（`logs.py` 的白名单与之配套）。"""
    return Path(root) / "deploy" / f"{env}-compose.yml"


def compose_services(root, env: str) -> list[str]:
    """该侧 compose 文件里声明的服务名（按出现顺序）。

    读**已渲染的产物**而不是再问 docker（`config --services` 要多起一次 CLI，读日志被它拖慢）：
    与 `_with_logging` 用的是同一套「services 段里 2 空格缩进的键」形状。文件还没渲染出来时返回空。
    """
    try:
        text = compose_path(root, env).read_text(encoding="utf-8")
    except OSError:
        return []
    _, _, rest = text.partition("\nservices:\n")
    if not rest:
        return []
    m = re.search(r"(?m)^[A-Za-z][A-Za-z0-9_-]*:", rest)
    body = rest if m is None else rest[:m.start()]
    return [svc for svc in re.findall(r"(?m)^  ([A-Za-z0-9][A-Za-z0-9_.-]*):$", body)]


async def app_compose_services(sf, app: dict, env: str) -> list[str]:
    """某应用某侧的服务清单（服务筛选的白名单与前端选项都读这一份）。"""
    return compose_services(await _app_root(sf, app), env)


async def container_logs(sf, app: dict, env: str, *, tail: int = 200,
                         timeout: int = 60, since: str | None = None,
                         services: list[str] | None = None) -> tuple[list[dict], str]:
    """某一侧栈的容器输出（含应用自己打的启动 banner）。

    看日志是**排障入口**，它自己不许 500：Docker 没开 / 命令失败 / 非零退出一律降级成
    `([], 中文提示)`，让平台侧的步骤行照样返回——那正是「应用起不来时唯一看得见的东西」。
    `timeout` 默认 60s（REST 面板）；Agent 的 preview_logs 传 15s，避免一次日志读取卡住整轮对话。

    `since` 是已校验的相对量（5m/30m/1h/24h，白名单在 `logs.validate_since`）：docker 先按
    时间筛、`--tail` 再取**筛后**的最后 N 行（对 pg16 实测过）。裸 ISO 不收——不带时区时
    docker 按本地时区解析，同一串在不同机器上筛出的窗口不一样。

    `services` 是已校验的服务名清单（白名单来自 `compose_services`）：下推给
    `compose logs <svc…>`，而不是先拉全量再在出口筛——`--tail` 是容器侧截尾，
    先拉后筛会让某个安静服务的行被噪音挤到窗口外。
    """
    try:
        root = await _app_root(sf, app)
        cmd = ["compose", "-f", str(compose_path(root, env)),
               "logs", "--no-color", "--timestamps"]
        if since:
            cmd += ["--since", str(since)]
        cmd += ["--tail", str(int(tail))]
        if services:
            cmd += [str(s) for s in services]
        code, out = await docker(*cmd, cwd=str(root), timeout=timeout)
    except Exception as e:        # DeployError（含 504 超时）与 FileNotFoundError（CLI 没装）都要收口
        logger.warning("读取 %s 容器日志失败: %s", env, e)
        return [], f"容器日志暂不可用：{str(e).splitlines()[0][:200]}"
    if code != 0:
        return [], f"容器日志暂不可用（docker compose logs 退出码 {code}）"
    rows = parse_compose_logs(out, tail)
    if not rows:
        return [], f"{env} 栈暂无容器输出（未运行，或应用还没打印日志）"
    return rows, ""


async def get_status_dev(sf, app_id: int) -> str:
    async with sf() as s:
        return (await s.execute(text(
            "SELECT status_dev FROM app_project WHERE id = :i"), {"i": app_id})).scalar() or "stopped"


# compose 项目名的唯一形状 `zc-<slug>-<env>`（slug 段不含连字符，反解无歧义），与 docker 的
# compose 项目标签；标签值就是项目名，所以残留清扫不必认识容器叫什么。
STACK_PROJECT_RE = re.compile(r"^zc-([a-z][a-z0-9]{1,39})-(dev|prod)$")
COMPOSE_PROJECT_LABEL = "com.docker.compose.project"
COMPOSE_PROJECT_FORMAT = '{{.Label "com.docker.compose.project"}}'


async def sweep_deleted_stacks(known_slugs: set[str]) -> None:
    """down 掉库里已无对应应用的平台栈：已删应用留下的残留还在占宿主端口，而端口在库里已经释放了。

    只告警不抛：孤儿扫不到不影响平台起来，宁可漏扫也不要在 docker 失联时误停一切。
    """
    try:
        code, out = await docker("ps", "--filter", f"label={COMPOSE_PROJECT_LABEL}",
                                 "--format", COMPOSE_PROJECT_FORMAT, timeout=60)
    except Exception:
        logger.exception("清扫已删应用残留栈失败（docker ps 不可用），本轮跳过")
        return
    if code != 0:
        logger.warning("清扫已删应用残留栈：docker ps 退出码 %s，本轮跳过: %s", code, out[-200:])
        return
    # `docker ps` 是每容器一行，一个三容器的栈会报三遍同一个项目名——按项目去重后再 down
    for project in dict.fromkeys(line.strip() for line in (out or "").splitlines()):
        m = STACK_PROJECT_RE.fullmatch(project)
        if not m or m.group(1) in known_slugs:
            continue                                    # 非平台命名 / 应用还在，都不碰
        logger.warning("清扫已删应用残留栈: %s", project)
        try:
            await docker("compose", "-p", project, "down", timeout=120)
        except Exception:
            logger.exception("清扫已删应用残留栈失败: %s", project)


async def cleanup_orphans(sf, notify=None) -> None:
    """平台启动时：所有应用 dev 栈一律 down（崩溃残留清理），状态复位 stopped（规格 03 §5）；
    再扫一遍 Docker，把库里已无应用的残留栈一并 down——按库清理管不到已删应用，端口就漏在它们身上。"""
    async with sf() as s:
        rows = (await s.execute(text("SELECT id, slug FROM app_project"))).fetchall()
    for app_id, slug in rows:
        try:
            await docker("compose", "-p", f"zc-{slug}-dev", "down", timeout=120)
        except Exception:
            logger.exception("清理孤儿 dev 栈失败: %s", slug)
        await _set_status(sf, app_id, "stopped")
        await _notify(notify, app_id, {"type": "dev_status", "status": "stopped"})
    await sweep_deleted_stacks({slug for _, slug in rows})


async def stop_all_dev_on_exit(sf, cfg: dict, notify=None) -> None:
    """平台优雅退出：停掉全部 running 的 dev 栈（prod 不受影响，FR3-04）；状态留原值供下次启动对账。"""
    if not cfg.get("deploy.auto_stop_dev_on_exit", True):
        return
    async with sf() as s:
        rows = (await s.execute(text(
            "SELECT id, slug FROM app_project WHERE status_dev = 'running'"))).fetchall()
    for app_id, slug in rows:
        try:
            await docker("compose", "-p", f"zc-{slug}-dev", "down", timeout=120)
        except Exception:
            logger.exception("退出清理 dev 栈失败: %s", slug)
