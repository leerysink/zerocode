# app/deploy/prod.py
"""prod 生命周期与发布（规格 04）：状态机 stopped|starting|publishing|running|unhealthy|error。
docker 交互全部转 engine.docker（单一实现，终审 M-资源面）；事件走 notify（hub.publish）。
prod 起栈**不做迁移**（07：迁移只发生在发布与预览启动两个入口，日常重启不重放）。

D-1 模块级名字纪律（同 engine）：对 engine/compose/provision 的复用一律
`from ... import name` 后以 bare name 调用，测试 monkeypatch prod.<name> 才生效；
`_docker` 是 engine.docker 的薄包装（模块级可替身）。
"""
import asyncio, logging, re as _re, time
from datetime import datetime
from pathlib import Path
import httpx
from sqlalchemy import text
from app.deploy import components, engine, records
from app.deploy import gateway_routes
from app.deploy.compose import ensure_deploy_files, prod_roles
from app.deploy.errors import DeployError
from app.deploy.manifest import IMPORTED_STACK
from app.deploy.scaffold import has_data_track
from app.deploy.engine import (preflight_docker, _app_root, _compose_meta, _notify, prod_roles_for, render_meta,
                               LOG_PREFIX)
from app.deploy.ports import explain_start_failure
from app.deploy.provision import read_cred, provision_env
from app.deploy.settings import deploy_cfg, health_timeout, build_timeout, preview_probe_host, preview_url
from app.deploy.sqlrun import run_sqlchange, run_external_sqlchange
from app.deploy.schemacheck import verify_dev_matches_files, parity_block_message, dump_schema
from app.deploy import externaldb, schemadiff
from app.deploy.schemadiff import destructive_changes, destructive_message

logger = logging.getLogger(__name__)

# T7/T8 依赖的状态列契约（04 §4.1 五态 + starting：恢复场景需要进行中反馈）
STATUS_COL = "status_prod"
STATUSES = ("stopped", "starting", "publishing", "running", "unhealthy", "error")


def _prod_port(app: dict):
    ports = app.get("ports")
    if isinstance(ports, dict) and ports.get("prod") is not None:
        return ports["prod"]
    return app.get("prod_port")


async def set_status(sf, app_id: int, status: str) -> None:
    async with sf() as s:
        await s.execute(text(
            "UPDATE app_project SET status_prod = :st, updated_at = now() WHERE id = :i"),
            {"st": status, "i": app_id})
        await s.commit()
    # 状态落库后旁路刷新网关路由表（running 进表、其余出表）；失败只告警不回滚业务
    await gateway_routes.refresh(sf)


async def get_status(sf, app_id: int) -> str:
    async with sf() as s:
        return (await s.execute(text(
            "SELECT status_prod FROM app_project WHERE id = :i"), {"i": app_id})).scalar() or "stopped"


async def _step(app_id, notify, message: str, *, since: float | None = None,
                level: int | None = None) -> None:
    """prod 步骤行：与 engine._step 同形态（runtime_log 事件，前端日志面板同源），独立 prod 日志槽。
    since 给出时附「+秒数」累计耗时（brief 原稿收了该参数却没用——死参收口）。"""
    line = f"{LOG_PREFIX} {message}"
    if since is not None:
        line += f"（+{time.monotonic() - since:.1f}s）"
    logger.log(level or logging.INFO, "%s", line)
    await _notify(notify, app_id, {"type": "runtime_log", "env": "prod", "line": line})


async def _docker(*args, cwd=None, on_line=None, timeout=600):
    return await engine.docker(*args, cwd=cwd, on_line=on_line, timeout=timeout)


async def image_exists(tag: str) -> bool:
    code, _ = await _docker("image", "inspect", tag, timeout=30)
    return code == 0


async def wait_prod_health(root: Path, port: int, timeout: int,
                           stack: str = "vue3-fastapi", host: str | None = None) -> tuple[bool, dict]:
    """联合健康（04 §4.3 最简路径）：GET / 200 且（非 static）GET /api/health 200——
    /api 由 T3b 的 nginx 反代进后端，单端口即前后端联合判定。
    root 形参当前探针不用（http 走 `host`，缺省 `preview_probe_host()`）——保留供 T7 日志取用
    （控制者裁定，不删）。"""
    target = host or preview_probe_host()
    checks = {"frontend": False, "api": stack == "static"}
    # trust_env=False：探针只连本机/宿主发布的端口，系统代理无意义；且 NO_PROXY 里带方括号的
    # IPv6（如 `[::1]`）会让 httpx 在构造客户端时就抛 InvalidURL，发布会在容器起来后倒在这里
    async with httpx.AsyncClient(timeout=3.0, trust_env=False) as c:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                checks["frontend"] = (await c.get(f"http://{target}:{port}/")).status_code == 200
            except Exception:
                checks["frontend"] = False
            if checks["frontend"] and stack != "static":
                try:
                    checks["api"] = (await c.get(f"http://{target}:{port}/api/health")).status_code == 200
                except Exception:
                    checks["api"] = False
            if checks["frontend"] and checks["api"]:
                return True, checks
            await asyncio.sleep(1)
    return False, checks


async def app_health(sf, app: dict, root: Path, port: int, timeout: int) -> tuple[bool, dict]:
    """发布体检：判据与预览共用 `engine.health_paths`，不再各写一份路径。

    v1 继续走 `/` + `/api/health`（`wait_prod_health` 的既有形状与 checks 文案不动）；
    导入应用用清单入口服务声明的那些，`tcp` 则只看端口通不通——不假装那条路径存在。
    """
    if app.get("stack") != IMPORTED_STACK:
        return await wait_prod_health(root, port, timeout, app.get("stack", ""))
    paths = await engine.health_paths(app, sf)
    if paths == ("tcp",):
        ok, verdict = await engine.wait_tcp_health(port, timeout)
        return ok, {"mode": "tcp", "port": port, "verdict": verdict}
    ok, verdict = await engine.wait_health(port, timeout, paths)
    return ok, {"mode": "http", "paths": list(paths), "verdict": verdict}


def _prod_compose_args(root: Path):
    # 路径形状来自 engine.compose_path：dev 与 prod 是同一族文件，别在这儿再抄一份字面量
    return ("compose", "-f", str(engine.compose_path(root, "prod")))


async def _ensure_deploy_files(sf, app, root, creds, *, version=None):
    """ensure_deploy_files 的包装：给已声明外部组件挂上两侧凭据（票 003）。

    未声明 comps 的应用与原调用等价（with_comp_creds 原样返回，不查库）。
    """
    meta = render_meta(app, root)
    creds = await components.with_comp_creds(sf, app.get("slug"), meta, creds)
    ensure_deploy_files(root, meta, creds, version=version)


async def prod_start(sf, app: dict, notify=None) -> dict:
    app_id = app["id"]
    slug = app.get("slug") or f"app#{app_id}"
    await preflight_docker()          # 预检前置于任何状态变更与事件（Task 11/12 契约：零事件、503 立答）
    t0 = time.monotonic()
    await _step(app_id, notify, f"▶ 启动正式环境 {slug}")
    try:
        await set_status(sf, app_id, "starting")
        await _notify(notify, app_id, {"type": "prod_status", "status": "starting"})
        app = _compose_meta(app)
        root = await _app_root(sf, app)
        cred = await read_cred(sf, app["slug"], "prod")
        if not cred:
            raise DeployError("尚未发布过：prod 数据库凭据不存在，请先点「发布」", status=409)
        from app.services import app_service
        cur = (await app_service.get_app(sf, app_id)).get("current_version")
        if not cur:
            raise DeployError("应用还没有发布版本，无法启动正式环境", status=409)
        # D-T4：dev 侧同样真读凭据再传（空 dict 直传会让渲染器把「没带」误当供给缺位的保留语义）
        cred_dev = await read_cred(sf, app["slug"], "dev") or {}
        await _ensure_deploy_files(sf, app, root, {"dev": cred_dev, "prod": cred}, version=cur)
        await _step(app_id, notify, f"→ docker compose up -d 启动 prod 栈（版本 {cur}）")
        code, log = await _docker(*_prod_compose_args(root), "up", "-d", cwd=str(root))
        if code != 0:
            raise DeployError(f"正式栈启动失败: {await explain_start_failure(log, _docker)}")
        timeout = health_timeout(await deploy_cfg(sf), app.get("stack", ""))
        ok, checks = await app_health(sf, app, root, _prod_port(app), timeout)
        if not ok:
            raise DeployError(f"正式环境体检未通过（{checks}），容器保持运行供排查")
        await set_status(sf, app_id, "running")
        await _notify(notify, app_id, {"type": "prod_status", "status": "running"})
        await _step(app_id, notify, f"✓ 正式环境已就绪 {preview_url(_prod_port(app))}", since=t0)
        return {"status": "running"}
    except DeployError as e:
        await set_status(sf, app_id, "error")
        await _notify(notify, app_id, {"type": "prod_status", "status": "error", "message": str(e)})
        await _step(app_id, notify, f"✗ 启动失败：{str(e).splitlines()[0][:200]}", since=t0,
                    level=logging.WARNING)
        raise


async def prod_stop(sf, app: dict, notify=None) -> dict:
    """停止 prod 栈（幂等：栈本就不在时 compose 返回 0，状态同样落 stopped）。

    停之前先 ensure 一遍 deploy/，与 stop_dev 同构：大型栈的 prod-compose 密钥位带 `${VAR:?}`，
    那是 compose 的**文件解析期**闸门——`.env` 被手工清空时连 `down` 都会 exit=1，于是下面这个
    「非零只记 warning」的收口会把一台还在跑、仍占端口的栈报成已停止。ensure 是幂等的（内容一致就
    不写、缺位密钥现场生成、version 缺位保留既有 PROD_VERSION），正常情形这一步零成本；补不上位
    （只读目录等）时按现有文件照 down，不许把「点得动的停止」变成点不动。
    """
    app_id = app["id"]
    t0 = time.monotonic()
    await _step(app_id, notify, f"▶ 停止正式环境 {app.get('slug') or app_id}")
    app = _compose_meta(app)
    root = await _app_root(sf, app)
    cred = await read_cred(sf, app["slug"], "prod") or {}
    cred_dev = await read_cred(sf, app["slug"], "dev") or {}
    try:
        await _ensure_deploy_files(sf, app, root, {"dev": cred_dev, "prod": cred})
    except Exception as e:
        # 补位是新加的抛点，它不许把「点得动的停止」变成点不动：停栈是栈卡死时唯一的自救通道
        # （prod_restart 也走它），补不上位就拿现有文件照 down。
        logger.warning("停栈前补位 deploy/ 失败，按现有文件尝试 down: %s\n%s", app.get("slug"), e)
    code, log = await _docker(*_prod_compose_args(root), "down", cwd=str(root))
    if code != 0:
        logger.warning("prod 栈停止返回非零（仍按 stopped 收口）: %s", log[-300:])
    await set_status(sf, app_id, "stopped")
    await _notify(notify, app_id, {"type": "prod_status", "status": "stopped"})
    await _step(app_id, notify, "✓ 正式环境已停止（数据保留在平台数据库中）", since=t0)
    return {"status": "stopped"}


async def prod_restart(sf, app: dict, notify=None) -> dict:
    try:
        await prod_stop(sf, app, notify)
    except Exception:
        pass
    return await prod_start(sf, app, notify)


async def prod_status(sf, app: dict) -> dict:
    root = await _app_root(sf, _compose_meta(app))
    code, ps = await _docker(*_prod_compose_args(root), "ps", "--format", "json", cwd=str(root))
    from app.deploy import nics
    return {"status_prod": await get_status(sf, app["id"]),
            "compose_ps": ps if code == 0 else "",
            **(await nics.app_urls(sf, _compose_meta(app)))}


async def reconcile(sf, notify=None) -> None:
    """平台启动对账（04 §6）：中断的发布记录标 failed；publishing/starting 残留态按容器实况复位。"""
    n = await records.mark_interrupted(sf)
    if n:
        logger.warning("上次发布中断，已标记 %d 条", n)
    async with sf() as s:
        rows = (await s.execute(text(
            "SELECT id, slug FROM app_project WHERE status_prod IN "
            "('publishing','starting','running','unhealthy','error')"))).fetchall()
    for app_id, slug in rows:
        try:
            code, out = await _docker("compose", "-p", f"zc-{slug}-prod", "ps", "-q", timeout=60)
            # I-1：engine.docker 以 stderr=STDOUT 合流——daemon 失联时 exit 1 且 out 是错误文本。
            # 只看输出会把五态残留误升 running；以退出码为准，非零视为无容器（与异常分支同向）。
            up = code == 0 and bool(out.strip())
        except Exception:
            up = False
        new = "running" if up else "stopped"
        await set_status(sf, app_id, new)
        await _notify(notify, app_id, {"type": "prod_status", "status": new})


# ===================== Task 7：发布流水线（publish 七步 / 自动回退 / rollback / keep-5）=====================


def compute_schema_diff(root: Path, prev_version: str | None) -> dict | None:
    """结构轨破坏性 diff 的唯一计算口（v1）：上一版归档快照 vs 当前 schema.sql。

    缺基线（prev_version 空 / 无归档 / 无当前快照）→ None（无从比较）。破坏性闸门
    与回填脚手架端点共用，避免路径口径漂移。
    """
    if not prev_version:
        return None
    snap_cur = root / "schema" / "schema.sql"
    snap_prev = root / "releases" / prev_version / "schema.sql"
    if not (snap_cur.is_file() and snap_prev.is_file()):
        return None
    return schemadiff.schema_diff(
        schemadiff.parse_schema(snap_prev.read_text(encoding="utf-8")),
        schemadiff.parse_schema(snap_cur.read_text(encoding="utf-8")))


async def structure_snapshot(sf, app: dict) -> str | None:
    """导入应用「本版结构」的唯一取法：**dev 活库的结构 dump**。

    为什么不是 `schema/schema.sql`：导入应用没有那份文件——平台不为它生成结构真相（票 006b
    的实现更正）。权威结构在库里（ADR-0082 / 票 008 让 AI 读 db_schema 也是同一判断），
    所以破坏性闸门的比对端改用活库 dump，删表删列照样拦。
    外部实例的 dump 目前还打不出去（`schemacheck.dump_schema` 走 docker exec 进平台容器），
    那种情况下取不到结构就按「无从比较」处理，并由 preflight 的 `destructive_na` 明说——
    泛化到外部实例是票 010-D 的活。
    """
    cred = await read_cred(sf, app["slug"], "dev")
    if not cred:
        return None
    try:
        if str(cred.get("engine") or "") == "mysql":
            from app.deploy import mysqlrun     # 非 PG 的取结构（票 011 补上 010-D 的空白）
            return await mysqlrun.fetch_structure(cred)
        return await dump_schema(cred)
    except Exception as e:  # noqa: BLE001  取不到结构就当无从比较，不在这里掀掉整次发布
        logger.warning("导入应用结构快照取不到（dev dump）: %s", e)
        return None


async def compute_schema_diff_for(sf, root: Path, app: dict,
                                  prev_version: str | None) -> dict | None:
    """破坏性 diff 的入口：v1 读文件，导入应用读活库。

    两端**必须同源**——上一版归档是 dump，本版也得是 dump；一边文件一边 dump 会让
    归一化差异伪装成结构差异。所以导入应用只和「同样是 dump 的归档」比。
    """
    if app.get("stack") != IMPORTED_STACK:
        return compute_schema_diff(root, prev_version)
    if not prev_version:
        return None
    snap_prev = root / "releases" / prev_version / "schema.sql"
    if not snap_prev.is_file():
        return None
    current = await structure_snapshot(sf, app)
    if not current:
        return None
    prev_parsed = schemadiff.parse_schema(snap_prev.read_text(encoding="utf-8"))
    cur_parsed = schemadiff.parse_schema(current)
    if not cur_parsed["tables"] and prev_parsed["tables"]:
        # dev 还没起过预览（或被重建为空）：拿空结构去比会把「所有表都不在了」
        # 报成破坏性变更，拦住一次什么都没改的发布。跳过比误拦诚实。
        return None
    return schemadiff.schema_diff(prev_parsed, cur_parsed)

# 04 §4.1 状态机进度（前端进度条按此顺序点亮；record 收口在记账之后，故最后一步是记账）
STEPLIST = ("preflight", "build", "provision", "migrate", "deploy", "health", "record")
# 迁移文件名规范（07 迁移闸门 + 全局约束「注释不得含分号」）：安全名=词/连字符/点/汉字，不含分号
# 数据轨 D* 与遗留结构轨 V* 均合法（P2 双轨；破坏性变更由 diff 闸门拦，不靠命名）
# 前缀可选的 dev//prod/ 是数据轨的环境段（ADR-0040）：判定用**相对 sqlchange/ 的路径**，
# 所以两段之外的嵌套目录（misc/x.sql、dev/sub/x.sql）匹配不上，会被闸门报出来。
_SQL_NAME = _re.compile(r"^(?:dev/|prod/)?[VD]\d{8}_\d{2}_[\w\-.\u4e00-\u9fff]+\.sql$")


def next_version() -> str:
    """版本号 `b<本地 YYYYMMDDHHmmss>`：字符串字典序即时间序（04 §4.5）。"""
    return datetime.now().strftime("b%Y%m%d%H%M%S")


def scan_sqlchange(root: Path) -> list[str]:
    """数据轨里不合命名规范的文件**相对路径**清单（preflight 闸门的数据源；目录不存在=无违规）。

    递归扫（ADR-0040）：环境段的文件同样要过命名闸，两段之外的嵌套目录更要报出来——run.sh 的
    glob 看不见它们，「文件写了但从来没被执行」是那种不报错的丢失。
    """
    d = root / "sqlchange"
    if not d.is_dir():
        return []
    return sorted(rel for rel in (p.relative_to(d).as_posix() for p in d.rglob("*.sql"))
                  if not _SQL_NAME.match(rel))


async def _step_ev(app_id, notify, rid_step_cb, step: str, state: str) -> None:
    """publish_step 事件（04 §5 逐字 {step,state}）+ 记账游标推进。

    state 只发 running|ok：失败统一由 publish_done 收口（③裁定——事件精简，
    前端不必在两条通道上各自判定失败）。
    """
    await _notify(notify, app_id, {"type": "publish_step", "step": step, "state": state})
    if rid_step_cb:
        await rid_step_cb(step)


async def _ensure_prod_proxy_conf(root: Path, stack: str = "vue3-fastapi", *,
                                  dry_run: bool = False) -> bool:
    """存量应用补齐生产反代接线（T3b 之前创建的工程没有 nginx.conf，更没把它 COPY 进镜像）。

    终审 C-1：只补 conf 不够——M1 存量 frontend/Dockerfile 没有 `COPY nginx.conf` 那行，
    构建会**静默成功**并产出 stock nginx 配置（无 /api 反代），体检 api 探针 404 直到超时。
    故 conf 补齐后顺带幂等补 Dockerfile 接线；两者任一发生即返回 True（播报补齐事件）。
    模板源取 `app_service.TEMPLATES`——平台唯一写入方就地补文件，不造 parents 链（控制者裁定）。
    补齐源按栈取（C2）：给大型应用刷 fastapi 那份 = 把 `backend:8000` 的 upstream 塞进它镜像，
    必须跟着 app 自己的 stack 走；`stack` 默认 vue3-fastapi 保旧调用形状不变。
    叠加栈（移动栈）按层序**倒序**找：覆盖层先于基底，与 scaffold 渲染「后者胜」一致。

    dry_run=True 只回答「会不会补」，绝不写盘（release_preflight 的只读体检用）。
    """
    from app.services.app_service import TEMPLATES, template_layers_of
    fe = root / "frontend"
    conf = fe / "nginx.conf"
    patched = False
    if fe.is_dir() and not conf.is_file():
        src = next((TEMPLATES / layer / "frontend" / "nginx.conf"
                    for layer in reversed(template_layers_of(stack))
                    if (TEMPLATES / layer / "frontend" / "nginx.conf").is_file()), None)
        if src is None:
            raise DeployError(f"生产反代模板缺失：{stack}/frontend/nginx.conf", status=500)
        if not dry_run:
            conf.write_text(src.read_text(encoding="utf-8"), encoding="utf-8", newline="")
        patched = True
    if fe.is_dir() and _wire_dockerfile_proxy(fe / "Dockerfile", dry_run=dry_run):
        patched = True
    return patched


# prod 构建期的依赖镜像源接线（ADR-0025 存量半边）：(目录, 认得的基座前缀, 安装指令线索,
# build arg 名, 官方默认源)。线索全小写，比对时对整行 lower()。
_MIRROR_WIRES = (
    ("backend", "FROM PYTHON", "pip install", "PIP_INDEX_URL", "https://pypi.org/simple"),
    ("frontend", "FROM NODE", "npm ", "NPM_CONFIG_REGISTRY", "https://registry.npmjs.org"),
)


def _wire_dockerfile_mirror(dockerfile: Path, from_prefix: str, install_hint: str,
                            arg: str, default: str, *, dry_run: bool = False) -> bool:
    """存量应用的 Dockerfile 补 `ARG` + `ENV` 两行，让 prod 构建期的 build args 有消费方（幂等）。

    与 `_wire_dockerfile_proxy` 同一条保守纪律，只认平台模板形状：指定基座 + 真有那条安装指令。
    三种情形原样放过且不报错——文件不在（栈没这个构件）、已带该 ARG（应用自己接过，不重复也不覆盖）、
    形状不认识（如大型栈后端的 maven 基座：pip 源对它没有消费方）。
    插在基座 FROM 行之后而不是文件末尾：多 stage 文件里只有跑安装的那个 stage 需要它。
    """
    if not dockerfile.is_file():
        return False
    lines = dockerfile.read_text(encoding="utf-8").splitlines()
    if any(arg in ln for ln in lines):
        return False
    if not any(install_hint in ln.lower() for ln in lines):
        return False
    for i, ln in enumerate(lines):
        if ln.strip().upper().startswith(from_prefix):
            lines[i + 1:i + 1] = [f"ARG {arg}={default}", f"ENV {arg}=${{{arg}}}"]
            if not dry_run:
                dockerfile.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")
            return True
    return False


def ensure_prod_build_mirror(root: Path, *, dry_run: bool = False) -> bool:
    """按形状给存量应用的 backend/frontend Dockerfile 补镜像源接线，任一发生即 True。

    与镜像源本身是否配置无关：模板里的 ARG 默认值就是官方源，所以没配镜像源的部署补了也零行为
    变化，等运维哪天设上变量，存量应用不必再等一次回填。
    """
    patched = False
    for rel, prefix, hint, arg, default in _MIRROR_WIRES:
        # 不用 any(生成器表达式)：短路会把后半边的接线跳过，两个 stage 都得补
        if _wire_dockerfile_mirror(root / rel / "Dockerfile", prefix, hint, arg, default,
                                   dry_run=dry_run):
            patched = True
    return patched


# prod 构建的类型闸门（ADR-0036）：大型栈模板曾把 build 写成 `vue-tsc -b && vite build`，
# 于是类型检查只在整条链最贵的这一步跑——dev 是裸 vite 全程不检查，第一次报红就是发布时，
# 且一红即整次镜像构建作废。摘掉它 = 与 vue3-fastapi 模板的 `vite build` 对齐。
_LEGACY_TYPECHECK_BUILD = '"build": "vue-tsc -b && vite build"'
_VITE_ONLY_BUILD = '"build": "vite build"'


def ensure_prod_build_script(root: Path, *, dry_run: bool = False) -> bool:
    """存量应用 frontend/package.json 的 build 摘掉 vue-tsc 闸门（幂等）。

    只认逐字命中模板的那一行：应用自己改过的构建脚本（哪怕只是加了个 flag）原样放过，
    不猜意图、不覆盖。`vue-tsc` 留在 devDependencies 里——想自查随时 `npx vue-tsc -b`，
    而从 package.json 删依赖会让它与 package-lock.json 失配，`npm ci` 当场红。
    """
    pkg = root / "frontend" / "package.json"
    if not pkg.is_file():
        return False
    text = pkg.read_text(encoding="utf-8")
    if _LEGACY_TYPECHECK_BUILD not in text:
        return False
    if not dry_run:
        pkg.write_text(text.replace(_LEGACY_TYPECHECK_BUILD, _VITE_ONLY_BUILD),
                       encoding="utf-8", newline="")
    return True


def _wire_dockerfile_proxy(dockerfile: Path, *, dry_run: bool = False) -> bool:
    """M1 存量 frontend/Dockerfile 缺 `COPY nginx.conf`：在 nginx 基座 FROM 行后补一行（幂等）。

    只对**平台模板形状**出手（FROM nginx* 且无该 COPY 指令）；形状不认识就原样放过，
    不虚补也不报错——应用自带的反代接线由应用自己负责（conf 已有测试钉住不覆盖）。
    """
    if not dockerfile.is_file():
        return False
    lines = dockerfile.read_text(encoding="utf-8").splitlines()
    if any("nginx.conf" in ln and ln.strip().upper().startswith("COPY") for ln in lines):
        return False
    for i, ln in enumerate(lines):
        if ln.strip().upper().startswith("FROM NGIN"):
            lines.insert(i + 1, "COPY nginx.conf /etc/nginx/conf.d/default.conf")
            if not dry_run:
                dockerfile.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")
            return True
    return False


async def preflight_checks(sf, root: Path, app: dict, prev_version: str | None, *,
                           confirm_destructive: bool = False, read_only: bool = False):
    """发布 preflight 的唯一判据源（publish 与 release_preflight 工具共用）。

    按**真实执行顺序**逐项产出 dict：
    - kind="block"：不修必失败；message 即发布侧异常文案，payload 原样传给 DeployError；
    - kind="fix"：平台会幂等回填的工程接线；read_only=False 时就地回填，True 时只回答「补不补」；
    - kind="note"：跳过 / 已放行 / 校验通过的播报。

    两处各写一份判据必然分叉——「体检说没问题、发布却报错」会直接毁掉用户对体检的信任。
    """
    slug = app["slug"]
    bad = scan_sqlchange(root)
    if bad:
        yield {"kind": "block", "code": "sqlchange_name",
               "message": f"sqlchange 文件名不规范：{bad}（应为 V<日期>_<两位序号>_<说明>.sql）"}
    if not (root / "app.json").is_file():
        yield {"kind": "block", "code": "app_json", "message": "app.json 缺失，无法发布"}
    # 导入应用的清单可被人手改（AI 只读），创建时那次校验早已过去——这里重判一遍（US-06）。
    bad_manifest = engine.manifest_problems(app, root)
    if bad_manifest:
        yield {"kind": "block", "code": "import_manifest",
               "message": "导入清单有问题，已阻断发布：" + "；".join(bad_manifest)}
    # ADR-0079 的显式跳过：下面三处「存量回填」都会改应用自己的文件，原先只靠
    # 「形状不认识所以放过」兜着——但外部项目里 `FROM nginx` 的 Dockerfile、逐字命中
    # 那句 build 的 package.json 都很常见，形状一撞上，平台就在别人的工程里动刀。
    if app.get("stack") != IMPORTED_STACK:
        if await _ensure_prod_proxy_conf(root, app.get("stack") or "vue3-fastapi",
                                         dry_run=read_only):
            yield {"kind": "fix", "code": "prod_proxy",
                   "message": "✓ 已为存量应用补齐 frontend 生产反代（nginx.conf / Dockerfile COPY 接线）",
                   "report": "frontend 生产反代接线缺失（nginx.conf / Dockerfile COPY），发布时平台会自动补齐"}
        if ensure_prod_build_mirror(root, dry_run=read_only):
            yield {"kind": "fix", "code": "build_mirror",
                   "message": "✓ 已为存量应用补齐 prod 构建期依赖镜像源接线（Dockerfile ARG/ENV）",
                   "report": "prod 构建期依赖镜像源接线缺失（Dockerfile ARG/ENV），发布时平台会自动补齐"}
        if ensure_prod_build_script(root, dry_run=read_only):
            yield {"kind": "fix", "code": "build_script",
                   "message": "✓ 已为存量应用摘掉 prod 构建的类型检查闸门（frontend build → vite build）",
                   "report": "frontend 构建脚本仍带 vue-tsc 闸门，发布时平台会摘成 vite build"}
    cfg = await deploy_cfg(sf)
    # 1.x dev/prod 结构等价校验（P1 止血；并入 preflight，不改步序）：
    #     dev 实际结构必须等于 fold(sqlchange 文件)，否则视为漂移，硬阻断发布。
    # 不铺数据轨的栈没有可比的东西（scratch fold 会撞 run_sqlchange 的 fail-closed 闸门），整条跳过。
    external_db = externaldb.is_external(render_meta(app, root))
    skip_verify = str(cfg.get("deploy.skip_schema_parity", "")).lower() in ("1", "true", "yes")
    if skip_verify:
        yield {"kind": "note", "code": "skip_parity",
               "message": "⚠ 已跳过 dev/prod 结构等价校验（deploy.skip_schema_parity）"}
    elif not has_data_track(app.get("stack")):
        yield {"kind": "note", "code": "parity_skip",
               "message": "· 该栈不铺数据轨，跳过结构等价校验"}
    elif external_db:
        # 外部直连：「dev 结构 == fold(sqlchange 文件)」这个命题在这里不成立——scratch 是在平台
        # 实例上 fold 出来的，比的是两个不同实例。改成观察一件真有事：**dev 与 prod 两个客户库
        # 之间的结构差异**（本次要执行的迁移可能在 prod 上失败）。
        # 按 ADR-0083 决策 6 只出 ⚠ 播报，永不进 block 集合——漂移是客户方的既有属性，
        # 拦下来是一个用户无法通过我们修好的红灯。
        drift = await external_drift(sf, app, root)
        if drift is None:
            yield {"kind": "note", "code": "parity_external",
                   "message": "· 外部直连：结构由你方掌握，平台不做等价校验（两侧结构未能取到，无从比对）"}
        else:
            msg = drift_note_message(drift)
            if msg:
                yield {"kind": "note", "code": "schema_drift", "message": msg}
            else:
                yield {"kind": "note", "code": "parity_external",
                       "message": "· 外部直连：dev 与 prod 结构一致（等价校验不适用，两侧均为你方库）"}
    else:
        vp = await verify_dev_matches_files(sf, root, slug)
        block = parity_block_message(vp)
        if block:
            yield {"kind": "block", "code": "schema_parity", "message": block}
        else:
            yield {"kind": "note", "code": "parity_ok",
                   "message": "✓ dev 结构与 sqlchange 文件等价校验通过"}
    # 1.y 结构破坏性闸门（P2→P3 可确认）：上一版归档快照 vs 当前 schema.sql，
    #     命中删/改名/收窄即阻断；confirm_destructive（一次性）或持久 skip 才放行。
    skip_destr = str(cfg.get("deploy.skip_schema_destructive", "")).lower() in ("1", "true", "yes")
    if skip_destr:
        yield {"kind": "note", "code": "skip_destructive",
               "message": "⚠ 已跳过结构破坏性闸门（deploy.skip_schema_destructive 持久兜底）"}
    elif confirm_destructive:
        yield {"kind": "note", "code": "destructive_confirmed",
               "message": "⚠ 破坏性变更已由人工确认放行（本次一次性，不改持久配置）"}
    else:
        d = await compute_schema_diff_for(sf, root, app, prev_version)
        if d is not None:
            msg = destructive_message(d)
            if msg:
                yield {"kind": "block", "code": "schema_destructive", "message": msg,
                       "payload": {"code": "schema_destructive",
                                   "destructive": destructive_changes(d), "diff": d}}
            else:
                yield {"kind": "note", "code": "destructive_ok",
                       "message": "✓ 结构破坏性校验通过（相对上一版无删/改名/收窄）"}
        elif external_db:
            # 取不到本版结构时**不能一声不响**：静默会让界面看起来像「校验通过」。
            # 走到这里通常是首次发布（没有上一版归档）或非 PG 引擎（没有 pg_dump 可取，
            # 驱动随票 011）——两种情况这道闸门都没有依据，得把「没依据」和「通过」分开说。
            yield {"kind": "note", "code": "destructive_na",
                   "message": "· 本次没有可比的结构基线（首次发布，或该引擎的取结构尚未交付），"
                              "破坏性闸门无从判断"}


async def prod_cred_source(sf, app: dict, root: Path, slug: str) -> tuple[dict, bool]:
    """发布第 3 步的凭据来源，返回 `(cred, 是否外部直连)`。

    托管档与五栈：现场 `provision_env(prod)`（幂等，复用 M1 供给）。
    外部直连：**只读登记**——库是使用者自己的，平台既不建也不删（ADR-0083 的 never-drop
    靠的是「没有那个权限」，所以这里连调 `provision_env` 的资格都不该有）。
    """
    if externaldb.is_external(render_meta(app, root)):
        cred = await read_cred(sf, slug, "prod")
        if not (cred or {}).get("db") or not cred.get("password"):
            raise DeployError("这个应用直连你自己的库，但 prod 侧的库登记缺失："
                              "请在导入清单的连接表单里补上生产库后再发布", status=409)
        return cred, True
    return await provision_env(sf, slug, "prod"), False


def drift_note_message(diff: dict | None) -> str | None:
    """外部直连的结构漂移 → 一条 ⚠ 播报。ADR-0083 决策 6：**只告警，不阻断**。

    为什么不能拦：dev 是客户自己的库，它与 prod 不一致是他们的既有属性，不是我们造成的。
    拦住发布会给出一个用户**无法通过我们修好**的红灯——他能做的只有去改自己的库，
    而平台本来也没有那个权限。但完全不报也不对：本次要执行的 D 文件可能在 prod 上失败
    （dev 有的列 prod 没有），所以差异要摊开给人看。
    """
    if not diff:
        return None
    dev_list = list(diff.get("only_in_dev") or [])
    prod_list = list(diff.get("only_in_prod") or [])
    only_dev, only_prod = dev_list[:8], prod_list[:8]
    if not only_dev and not only_prod:
        return None
    more = "…" if len(dev_list) > 8 or len(prod_list) > 8 else ""
    return ("⚠ 外部直连：dev 与 prod 的结构不一致（这是你方库的既有差异，平台不因此拦住发布，"
            f"但本次迁移可能在 prod 上失败）——仅 dev 有：{only_dev}；仅 prod 有：{only_prod}{more}")


def drift_is_blocking(diff) -> bool:
    """恒为 False，且刻意留成函数：这条判据将来若要改成「可配置阻断」，改动点只有一个。"""
    return False


async def external_drift(sf, app: dict, root: Path) -> dict | None:
    """比对外部直连应用 dev 与 prod 两个客户库的实际结构。取不到就返回 None（无从观察）。"""
    from app.deploy.schemacheck import dump_schema, normalize_dump, schema_diff
    dev = await read_cred(sf, app["slug"], "dev")
    prod_ = await read_cred(sf, app["slug"], "prod")
    if not dev or not prod_:
        return None
    try:
        a = normalize_dump(await dump_schema(dev))
        b = normalize_dump(await dump_schema(prod_))
    except Exception as e:      # noqa: BLE001  观察性检查：取不到不算发布失败
        logger.warning("外部直连结构漂移比对失败（跳过该条播报）: %s", e)
        return None
    return schema_diff(a, b)


async def publish_migrate(sf, app_id: int, app: dict, root: Path, cred: dict, blog) -> dict:
    """发布第 4 步的迁移分派：外部直连走平台台账，其余走目标库 history。

    抽成一个函数是为了让它**能被直接测**——010-B 的审查轮就是被「分派只写在长流程里、
    没人测得到第三个入口」抓过一次，这条不该靠整条发布链的替身才能验证。
    """
    pl = externaldb.migrate_context(sf, app_id=app_id, env="prod",
                                   manifest=render_meta(app, root))
    if pl is None:
        return await run_sqlchange(root, "prod", cred, on_log=blog)
    return await run_external_sqlchange(pl, app_dir=root, env="prod", cred=cred, on_log=blog)


async def publish(sf, app: dict, notify=None, *, force: bool = False,
                  confirm_destructive: bool = False, on_success=None) -> dict:
    """七步发布（04 §4.1）：旧容器全程不动，体检过了才切 current_version（§4.3 失败自动回退）。

    force 是端点层 chat 闸门（FR4-09）的透传位——引擎不查 hub，「发布进行中/有活跃会话」的 409
    由端点判（分层干净）；这里保留形参以免端点侧出现签名漂移。

    **publish_done.version 语义（M-c 钉死，T10 契约以此为准，勿再各自猜）**：本字段只回答
    「库里晋升在服的是哪一版」，不回答「容器里物理跑着哪一版」——
      · 成功 → 新版本（此刻二者一致，晋升已发生）；
      · 失败 → prev_version（失败路径一律不晋升，故回指仍登记在服的旧版；回退成功亦是它）；
      · 首版失败（prev 为空）→ None：从来没有过在服版本，物理上跑着的那个不健康新容器
        由 status=unhealthy 承载、由 records.detail 承载，不借 version 字段虚报「已晋升」。
    即：version 与 current_version 同源同值，前端可无条件用它刷新卡片。

    `on_success`（ADR-0042）：发布成功后的尽力回调（移动栈用来入队 APK 构建）。它不参与发布
    成败判定，抛错只记日志——壳构建失败绝不能把一次成功发布改判成失败。
    """
    app_id = app["id"]
    slug = app["slug"]
    await preflight_docker()          # 预检前置于一切状态与事件（Task 11/12：零事件、503 立答）
    app = _compose_meta(app)
    root = await _app_root(sf, app)
    version = next_version()
    from app.services import app_service
    prev_version = (await app_service.get_app(sf, app_id)).get("current_version")
    rid = await records.begin(sf, app_id, "publish", version)
    t0 = time.monotonic()

    async def rst(step):
        await records.set_step(sf, rid, step)

    def done_payload(ok: bool, error: str = "", payload: dict | None = None) -> dict:
        # 失败时 version 回指 prev_version：前端卡片继续显示「在服务的版本」，不虚报新版本
        out = {"type": "publish_done", "ok": ok, "version": version if ok else prev_version,
               "url": preview_url(_prod_port(app)), "error": error}
        if payload:
            out["code"] = payload.get("code")            # 本期恒 "schema_destructive"
            out["destructive"] = payload.get("destructive")
        return out

    try:
        sql_applied: list[str] = []      # 不铺数据轨的栈不进迁移步，记账仍要有这个键
        await set_status(sf, app_id, "publishing")
        await _notify(notify, app_id, {"type": "prod_status", "status": "publishing"})
        # 1 preflight：命名规范 + 工程件齐备（旧栈原样在跑，此时失败=零影响）
        await _step_ev(app_id, notify, rst, "preflight", "running")
        async for item in preflight_checks(sf, root, app, prev_version,
                                           confirm_destructive=confirm_destructive):
            if item["kind"] == "block":
                raise DeployError(item["message"], payload=item.get("payload"))
            await _step(app_id, notify, item["message"])
        await _step_ev(app_id, notify, rst, "preflight", "ok")
        # 2 build（旧容器不动——04 §4.1；渲染先于 build：prod-compose.yml 的落盘条件已放宽为栈判定）
        await _step_ev(app_id, notify, rst, "build", "running")

        async def blog(line):
            await _notify(notify, app_id, {"type": "build_log", "line": line})

        compose_file = str(engine.compose_path(root, "prod"))
        # D-T4：dev 侧凭据真读再传（渲染器对「没带」的语义是保留既有 DEV_*，谎称没带会错位）；
        # 读空=数据异常（provision 从未跑过或被清），显式 500，不静默传空 dict 让发布继续吃灰。
        cred_dev = await read_cred(sf, slug, "dev")
        if cred_dev is None:
            raise DeployError("dev 凭据异常：应用缺 dev 数据库凭据（未供给或已被清理），"
                              "请先在预览环境启动一次再发布", status=500)
        cred0 = await read_cred(sf, slug, "prod")
        await _ensure_deploy_files(sf, app, root, {"dev": cred_dev, "prod": cred0 or {}}, version=version)
        code, log = await _docker("compose", "-f", compose_file, "build", cwd=str(root),
                                  on_line=blog, timeout=build_timeout(await deploy_cfg(sf),
                                                                      app.get("stack", "")))
        if code != 0:
            raise DeployError(f"镜像构建失败:\n{log[-1500:]}")
        await _step_ev(app_id, notify, rst, "build", "ok")
        # 3 provision（托管档幂等复用 M1 供给；外部直连只读登记，平台不建库）
        await _step_ev(app_id, notify, rst, "provision", "running")
        cred, external_db = await prod_cred_source(sf, app, root, slug)
        if external_db:
            await _step(app_id, notify, f"· 外部直连：prod 库 {cred.get('db')} 由你方维护，平台不建库")
        await _ensure_deploy_files(sf, app, root, {"dev": cred_dev, "prod": cred}, version=version)
        await _step_ev(app_id, notify, rst, "provision", "ok")
        # 4 migrate（prod 库自有 sqlchange_history，增量语义同 dev；不过应用不起）
        # 不铺数据轨的栈（static）压根没有 sqlchange/：run_sqlchange 的 fail-closed 闸门见不到目录
        # 就 ok=False，挂着它 = 发布必红在迁移步。这一步对它是「不适用」，仍记 ok 让七步进度条走完。
        run_mig, skip_note = externaldb.data_track_plan(
            stack_tracked=has_data_track(app.get("stack")), external=external_db)
        if run_mig:
            await _step_ev(app_id, notify, rst, "migrate", "running")
            if skip_note:
                await _step(app_id, notify, skip_note)
            mig = await publish_migrate(sf, app_id, app, root, cred, blog)
            if not mig["ok"]:
                raise DeployError(f"prod 迁移失败（退出码 {mig['code']}），旧版本继续服务")
            sql_applied = [ln.split()[1] for ln in mig["log"].splitlines()
                           if ln.startswith("OK ") and len(ln.split()) > 1]
        else:
            await _step(app_id, notify, skip_note if external_db
                       else "· 该栈不铺数据轨，跳过 prod 迁移")
        await _step_ev(app_id, notify, rst, "migrate", "ok")
        # 5 deploy：同 tag 已在 build 产出，up -d 只做切换（migrate 闸门已在 compose 内）
        await _step_ev(app_id, notify, rst, "deploy", "running")
        code, log = await _docker("compose", "-f", compose_file, "up", "-d", cwd=str(root),
                                  on_line=blog)
        if code != 0:
            raise DeployError(f"切换新版本失败: {await explain_start_failure(log, _docker)}")
        await _step_ev(app_id, notify, rst, "deploy", "ok")
        # 6 health：失败自动回退旧 tag（04 §4.3 / S-04-2）——程序回退，数据库永不回滚
        await _step_ev(app_id, notify, rst, "health", "running")
        timeout = health_timeout(await deploy_cfg(sf), app.get("stack", ""))
        ok, checks = await app_health(sf, app, root, _prod_port(app), timeout)
        if not ok:
            has_prev = bool(prev_version)
            rolled_back = has_prev and await image_exists(
                f"zc-{slug}-frontend:prod-{prev_version}")
            rb_fail = ""
            if rolled_back:
                await _step(app_id, notify, "✗ 新版本体检未通过，自动回退上一版本", level=logging.WARNING)
                # 回退=按旧版本号重渲染（PROD_VERSION 落回旧 tag）后再 up：顺序反了就起错栈
                await _ensure_deploy_files(sf, app, root, {"dev": cred_dev, "prod": cred},
                                           version=prev_version)
                code2, log2 = await _docker("compose", "-f", compose_file, "up", "-d", cwd=str(root))
                rolled_back = code2 == 0
                if rolled_back:
                    await set_status(sf, app_id, "running")
                    await _notify(notify, app_id, {"type": "prod_status", "status": "running"})
                else:
                    # 04 §6「若回退也失败 → error，展示两个版本的日志入口」：新旧两版都不可服务，
                    # 既不能谎报 running 也不能只标 unhealthy（那是「旧版还在跑」的口径）——标 error，
                    # 两版号并列进文案，日志入口收敛到同一条记账（rid，含各自 up/build 尾行）。
                    rb_fail = (f"回退也失败：新版本 {version} 体检未通过、"
                               f"旧版本 {prev_version} 起栈退出码 {code2}，两版日志入口见记录 {rid}")
                    await set_status(sf, app_id, "error")
                    await _notify(notify, app_id, {"type": "prod_status", "status": "error",
                                                   "message": f"{rb_fail}（体检 {checks}）"})
                    await _step(app_id, notify, rb_fail, level=logging.WARNING)
            else:
                # 无回退目标（首版，或旧版镜像已被 keep-5 清掉）：新容器留着供排查，标 unhealthy
                await set_status(sf, app_id, "unhealthy")
                await _notify(notify, app_id, {"type": "prod_status", "status": "unhealthy"})
            why = ("已回退上一版本" if rolled_back
                   else rb_fail if rb_fail
                   else "上一版本镜像已清理，无回退目标" if has_prev
                   else "首次发布无旧版可回退")
            await records.finish(sf, rid, "failed", step="health",
                                 error=f"体检未通过 {checks}；{why}"
                                       + (f"；回退输出尾：{log2[-400:]}" if rb_fail else ""))
            await _notify(notify, app_id, done_payload(
                False, f"新版本体检未通过（{checks}），"
                       + ("已回退并保持上一版本运行" if rolled_back
                          else f"自动回退失败（{version} / {prev_version}），两版日志入口见记录 {rid}"
                          if rb_fail
                          else f"无回退目标（{why}），标 unhealthy 供排查")))
            return {"status": "running" if rolled_back else "error" if rb_fail else "unhealthy",
                    "version": prev_version, "url": "", "recordId": rid}
        await _step_ev(app_id, notify, rst, "health", "ok")
        # 7 record：体检通过才推进 current_version（版本闸门的另一半含义），随后 keep-5 清镜像
        await _step_ev(app_id, notify, rst, "record", "running")
        async with sf() as s:
            await s.execute(text(
                "UPDATE app_project SET current_version=:v, status_prod='running', "
                "updated_at=now() WHERE id=:i"), {"v": version, "i": app_id})
            await s.commit()
        # 这条 UPDATE 绕过了 set_status（路由表刷新只挂在它后面）；不补这一步，
        # 发布成功也进不了 routes.json —— 域名对着刚发布的版本回 404。
        await gateway_routes.refresh(sf)
        # P2：发布成功即归档本版结构快照（releases/<version>/schema.sql），作为下次破坏性 diff 基线。
        # 文件存、不碰平台库；归档失败不改判发布成败（下次缺基线时闸门自动跳过）。
        try:
            _dst = root / "releases" / version
            if app.get("stack") == IMPORTED_STACK:
                # 导入应用归档的是「本版 dev 的结构 dump」，与 compute_schema_diff_for
                # 的取法同端——两端同源，比对才有意义（见那里的注释）。
                _body = await structure_snapshot(sf, app)
                if _body:
                    _dst.mkdir(parents=True, exist_ok=True)
                    (_dst / "schema.sql").write_text(_body, encoding="utf-8", newline="")
            else:
                _snap = root / "schema" / "schema.sql"
                if _snap.is_file():
                    _dst.mkdir(parents=True, exist_ok=True)
                    (_dst / "schema.sql").write_text(_snap.read_text(encoding="utf-8"),
                                                     encoding="utf-8", newline="")
        except Exception as se:  # noqa: BLE001
            await _step(app_id, notify, f"✗ schema 快照归档失败（不影响发布结果）：{se}",
                        level=logging.WARNING)
        # 终审 I-1：晋升+体检通过即不可撤销点——之后的收尾（URL/README/记账/清镜像）各自圈稳，
        # 任何一步抛只降级为 warning，绝不再改判成败（finish 的 success 守卫是记账层兜底）。
        from app.deploy import nics
        try:
            urls = await nics.app_urls(sf, app)
            url = urls["domain"]
        except Exception as ue:  # noqa: BLE001
            url = nics.app_url(app)      # 兜底也要跟 SSL 开关同形，不能写死 https://
            await _step(app_id, notify, f"✗ 发布 URL 汇总失败（不影响发布结果，排查稍后看 prod/status）：{ue}",
                        level=logging.WARNING)
        try:
            nics.update_readme(root, url, version)
        except Exception as re_:  # noqa: BLE001  README 属应用工作区文件（编码可能被用户改坏），读挂只警
            await _step(app_id, notify, f"✗ README 发布块刷新失败（不影响发布结果）：{re_}",
                        level=logging.WARNING)
        await records.finish(sf, rid, "success", step="record", detail={
            "images": [f"zc-{slug}-{r}:prod-{version}" for r in await prod_roles_for(sf, app)],
            "sqlApplied": sql_applied, "durationMs": int((time.monotonic() - t0) * 1000),
            "health": checks, "url": url})
        try:
            await cleanup_images(sf, app_id, slug, notify=notify,
                                 roles=await prod_roles_for(sf, app))   # keep-N：发布收尾顺手清旧镜像
        except Exception as ce:  # noqa: BLE001  清理本就有下次发布兜底，抛上来不把成功改判
            await _step(app_id, notify, f"✗ 旧镜像清理异常（下次发布兜底重试）：{ce}",
                        level=logging.WARNING)
        await _step_ev(app_id, notify, None, "record", "ok")
        await _notify(notify, app_id, {"type": "prod_status", "status": "running"})
        await _step(app_id, notify, f"✓ 发布完成 {version}，访问 {url}"
                    f"（耗时 {time.monotonic() - t0:.1f}s）")
        out = done_payload(True)
        out["url"] = url
        await _notify(notify, app_id, out)
        if on_success is not None:
            try:
                await on_success()
            except Exception:  # noqa: BLE001  壳构建只是附加产物，不得反噬发布结果
                logger.exception("发布成功后的附加动作失败（不影响发布结果） app_id=%s", app_id)
        return {"status": "running", "version": version, "url": url, "recordId": rid}
    except DeployError as e:
        # 一切失败收口：记账 failed → publishing 残留复位 error → 播报 → publish_done(ok=false)
        await records.finish(sf, rid, "failed", error=str(e)[:2000])
        if await get_status(sf, app_id) == "publishing":
            await set_status(sf, app_id, "error")
            await _notify(notify, app_id, {"type": "prod_status", "status": "error",
                                           "message": str(e)})
        await _step(app_id, notify, f"✗ 发布失败：{str(e).splitlines()[0][:200]}",
                    level=logging.WARNING)
        await _notify(notify, app_id, done_payload(False, str(e)[:500], getattr(e, "payload", None)))
        raise
    except Exception as e:
        await records.finish(sf, rid, "failed", error=f"{type(e).__name__}: {e}")
        await set_status(sf, app_id, "error")
        await _notify(notify, app_id, {"type": "prod_status", "status": "error", "message": str(e)})
        await _notify(notify, app_id, done_payload(False, str(e)[:500]))
        raise DeployError(f"发布失败: {e}") from e


async def rollback(sf, app: dict, version: str, notify=None) -> dict:
    """一键回滚（FR4-04）：只切程序（旧 tag 重渲染 + up -d），**数据库永不回滚**（07/D8）。"""
    app_id = app["id"]
    slug = app["slug"]
    await preflight_docker()
    app = _compose_meta(app)

    async def _reject(message: str, status: int):
        """记账与状态变更之前的闸门失败（400/409 由端点立答）：引擎侧也收口 publish_done，
        避免端点把它放后台执行时留下 202 黑洞（与「不留悬空态」同一条纪律）。"""
        await _notify(notify, app_id, {"type": "publish_done", "ok": False, "version": version,
                                       "url": "", "error": message})
        raise DeployError(message, status=status)

    for role in await prod_roles_for(sf, app):
        if not await image_exists(f"zc-{slug}-{role}:prod-{version}"):
            await _reject(f"该版本镜像已清理（{role}），无法回滚", 400)
    root = await _app_root(sf, app)
    cred = await read_cred(sf, slug, "prod")
    if not cred:
        await _reject("prod 凭据缺失，无法回滚", 409)
    cred_dev = await read_cred(sf, slug, "dev") or {}       # D-T4：dev 侧真读，缺位才交空
    rid = await records.begin(sf, app_id, "rollback", version)
    try:
        await set_status(sf, app_id, "publishing")
        await _notify(notify, app_id, {"type": "prod_status", "status": "publishing"})
        await _ensure_deploy_files(sf, app, root, {"dev": cred_dev, "prod": cred}, version=version)
        code, log = await _docker(*_prod_compose_args(root), "up", "-d", cwd=str(root))
        if code != 0:
            raise DeployError(f"回滚起栈失败: {await explain_start_failure(log, _docker)}")
        timeout = health_timeout(await deploy_cfg(sf), app.get("stack", ""))
        ok, checks = await app_health(sf, app, root, _prod_port(app), timeout)
        async with sf() as s:
            await s.execute(text("UPDATE app_project SET current_version=:v, status_prod=:st, "
                                 "updated_at=now() WHERE id=:i"),
                            {"v": version, "st": "running" if ok else "unhealthy", "i": app_id})
            await s.commit()
        await gateway_routes.refresh(sf)      # 同 publish：裸 UPDATE 不经过 set_status
        await records.finish(sf, rid, "success" if ok else "failed", step="health",
                             error=None if ok else f"回滚后体检未通过 {checks}",
                             detail={"health": checks} if ok else None)
        await _notify(notify, app_id, {"type": "prod_status",
                                       "status": "running" if ok else "unhealthy"})
        from app.deploy import nics
        try:
            urls = await nics.app_urls(sf, app)
            rurl = urls["domain"]
        except Exception as ue:  # noqa: BLE001  I-1 同款收尾窗：记账已收口，URL 汇总挂只降级
            rurl = nics.app_url(app)     # 兜底也要跟 SSL 开关同形，不能写死 https://
        await _notify(notify, app_id, {"type": "publish_done", "ok": ok, "version": version,
                                       "url": rurl,
                                       "error": "" if ok else f"体检未通过 {checks}"})
        return {"status": "running" if ok else "unhealthy", "version": version,
                "url": rurl, "recordId": rid}
    except DeployError as e:
        await records.finish(sf, rid, "failed", error=str(e)[:2000])
        await set_status(sf, app_id, "error")
        await _notify(notify, app_id, {"type": "prod_status", "status": "error", "message": str(e)})
        await _notify(notify, app_id, {"type": "publish_done", "ok": False, "version": version,
                                       "url": "", "error": str(e)[:500]})
        raise
    except Exception as e:
        await records.finish(sf, rid, "failed", error=f"{type(e).__name__}: {e}")
        await set_status(sf, app_id, "error")
        await _notify(notify, app_id, {"type": "prod_status", "status": "error", "message": str(e)})
        await _notify(notify, app_id, {"type": "publish_done", "ok": False, "version": version,
                                       "url": "", "error": str(e)[:500]})
        raise DeployError(f"回滚失败: {e}") from e


async def cleanup_images(sf, app_id: int, slug: str, notify=None, stack: str | None = None,
                     roles: tuple[str, ...] | None = None) -> list[str]:
    """keep-N 镜像清理（FR4-05）：rmi 尽力而为，返回**实删** tag（删失败不算数）。

    role 集合按栈取：static 只有一个前端镜像，写死两个就在不存在的 tag 上白跑一轮 rmi
    （删失败本就静默忽略，于是「清理了 0 个」看起来像磁盘很干净）。stack 缺省保持旧调用形状。
    """
    keep = int((await deploy_cfg(sf)).get("deploy.keep_versions", 5))
    removed: list[str] = []
    for v in await records.versions_for_cleanup(sf, app_id, keep):
        for role in (roles or prod_roles(stack)):
            tag = f"zc-{slug}-{role}:prod-{v}"
            code, _ = await _docker("image", "rm", tag, timeout=120)
            if code == 0:
                removed.append(tag)
    if removed:
        await _step(app_id, notify, f"✓ 已清理旧镜像 {len(removed)} 个（保留最近 {keep} 版）")
    return removed
