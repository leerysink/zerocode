# app/deploy/externaldb.py
"""外部库连接登记与连通性预检（票 010-B / ADR-0084）。

导入应用直连使用者**已有**的两个库：平台不建库、不建角色、不代跑 `GRANT`。
这个模块管两件事——

1. **登记**（纯函数）：连接描述的规范化、`dev ≠ prod` 的三元组判定、字段形态校验。
   纯函数是刻意的：判据要能被单测真钉住，而不是藏在一次真连接里。
2. **预检**（唯一带 IO 的那半）：**宿主侧与容器侧各探一次**。同一个地址串在两个
   命名空间里会给出相反的答案（本机实测 `127.0.0.1:3306` 宿主通、容器 CLOSED），
   所以只在宿主侧预检的实现会交付「预检全绿、起栈后连不上」。

口令不住在清单里（`app.json` 在工作区内，AI 读得到目录），只住 `dbcred.<slug>.<env>`
与 `deploy/.env`——沿用平台库凭据那条既有链（ADR-0079）。
"""
from __future__ import annotations

ENVS = ("dev", "prod")
# 清单里「直连客户库」那个取值的唯一定义处：比较一律走 `is_external`，
# 字符串场景（拿到的就是 db_mode 本身）也比这个常量，别再把字面量抄第五遍。
DB_MODE_EXTERNAL = "external"

# 容器视角地址的缺省值。**只在填表时兜一次，不做任何别名改写或地址翻译**：
# `host.docker.internal` 仅在 Docker Desktop（Win/Mac）开箱可解析，Linux 侧要么由
# compose 写 `extra_hosts: host.docker.internal:host-gateway`，要么由用户自填真实地址。
# 预填值不等于保证值——它由容器侧那次探测来兑现，探测失败时要把这句话还给用户。
DEFAULT_CONTAINER_HOST = "host.docker.internal"

# 能做**握手级**判据（分得开「口令错」与「来源没放开」）的引擎。
# 票 011 引入 MySQL 驱动后加入：在此之前非 PG 只能探到端口级，界面文案也不许提前承诺。
HANDSHAKE_ENGINES = ("postgres", "mysql")

# **容器那一侧**能握手到哪些引擎：与上面那条不是一回事，别合并。
# 迁移容器用的镜像是 `postgres:16-alpine`——里面有 psql，没有 mysql 客户端。
# 拿同一个集合去决定容器侧跑 `psql` 还是 `nc`，就会对着一台 MySQL 执行 psql，
# 报出来的是「容器到不了库」，而真相是「这个镜像里没有那个客户端」——正好把双探想防的
# 误诊制造出来。要收紧得先给镜像装客户端，那是 ADR-0087 决策 5 明确没做的事。
CONTAINER_HANDSHAKE_ENGINES = ("postgres",)

ENGINE_DEFAULT_PORTS = {"postgres": 5432, "mysql": 3306}

_REQUIRED = ("host", "database", "user")

# 连接描述**只允许这些键**。白名单不是洁癖：`app.json` 住在工作区里而 AI 读得到目录，
# 只拦字面 `password` 的话，换个键名（`PASSWORD`）或塞一条 `postgresql://u:p@h` 就带进去了。
CONN_KEYS = ("host", "port", "database", "user", "engine", "container_host", "container_port")
_SECRET_HINTS = ("password", "passwd", "pwd", "secret", "token", "url", "dsn", "uri")

# 顺序即优先级：MySQL 的 1130「Host is not allowed」与 1045「Access denied」在库里是两件事，
# 前者要放开来源、后者要改口令——折成一条都会把人推向一次无效的修改。
_FAILURE_PATTERNS = (
    ("source", ("pg_hba.conf", "not allowed to connect", "host is blocked",
                "not authorized to log in")),
    ("auth", ("password authentication failed", "access denied for user",
              "invalid password", "peer authentication")),
    ("database", ("does not exist", "unknown database", "database not found")),
    ("dns", ("could not translate host name", "no such host", "name or service not known",
             "nodename nor servname", "name resolution", "server not found", "getaddrinfo")),
    ("port", ("connection refused", "no route to host", "network is unreachable",
              "timed out", "timeout", "connection reset", "broken pipe")),
)

# 裸错误码（1130 / 1045）不做匹配依据：MySQL 这两类的原文本身就有明确短语，而裸数字
# 会撞上「登记端口恰好是 1130」这种详情文本，把一个端口问题报成来源没放开。

REASON_LABELS = {
    "dns": "域名解析不出来",
    "port": "地址或端口不通",
    "auth": "口令不对（或该账号没有登录权限）",
    "database": "库不存在（名字填错，或该账号看不到它）",
    "source": "来源没放开（这个账号不被允许从那个地址连）",
    "container_address": "应用容器到不了库的地址",
    "unknown": "库那边报了一句我们没认出的错",
}


def classify_failure(text) -> str:
    """把一次探测的报错文本归成 dns / port / auth / database / source / unknown。

    认不出来就返回 `unknown` 并**把原文带上**——比硬猜一个原因诚实，也比只说「连不上」有用。
    """
    low = str(text or "").lower()
    for reason, needles in _FAILURE_PATTERNS:
        if any(n in low for n in needles):
            return reason
    return "unknown"


def _fix_for(reason, engine, side):
    """失败之后用户能做的那一件事。平台**永不代跑**建号 / 授权 / 改来源这类语句。"""
    if reason == "container_address":
        return ("把这条登记的「容器视角地址」改成应用容器真能到达的地址：库开在宿主上，"
                "不代表容器里的 `127.0.0.1` 也通向它。Docker Desktop 用 "
                "`host.docker.internal` 即可，Linux 侧需要 compose 写 "
                "`extra_hosts: host.docker.internal:host-gateway`，或直接填宿主在容器网里的地址")
    if reason == "source":
        target = ("在 MySQL 侧放开来源（`GRANT ... TO '<用户>'@'<容器出口地址>'`，"
                  "即 `mysql.user` 里的 host 列）" if engine == "mysql"
                  else "在 PostgreSQL 的 `pg_hba.conf` 里为容器出口地址放开一条 host 记录")
        return (f"库那边拒绝了这个来源：{target}。"
                "**平台不会代你执行任何建号或授权语句**"
                "（ADR-0083 的最小权限：平台拿到的就是目标库账号，没有实例管理员）")
    if reason == "auth":
        return "重填该环境的库口令（平台只存目标库账号的口令，不存实例管理员）"
    if reason == "database":
        return "确认库名拼写，以及这个账号是否看得见它"
    if reason in ("dns", "port"):
        return ("核对" + ("「容器视角」" if side == "container" else "「宿主视角」")
                + "那一栏的地址与端口：同一个地址串在两个命名空间里会给出相反的答案")
    return "把上面那句原文贴给运维/DBA——它比我们猜出来的原因更有用"


def explain_probes(host, container, *, engine="postgres"):
    """两侧探测合成一份报告——**判据来自两侧的差**。

    为什么必须两侧都探：平台进程住在宿主命名空间，应用容器住在容器命名空间，本机实测
    `127.0.0.1:3306` 前者通、后者 CLOSED。只在宿主侧预检会交付「预检全绿、起栈后连不上」。
    报告里必须说清**哪一侧**失败：用户看到红的的第一反应是「平台坏了」。
    """
    failing = []
    for env in ENVS:
        for side, results in (("host", host or {}), ("container", container or {})):
            obj = results.get(env)
            if not obj or obj.get("ok"):
                continue
            reason = obj.get("reason") or classify_failure(obj.get("detail"))
            # 容器那一侧的「地址/端口/域名」类失败，说的都是同一件事：**容器到不了这个地址**。
            # PG 的容器侧探测是 handshake 层，Linux 上 `host.docker.internal` 干脆解析不出来，
            # 只按 `layer == "tcp"` 触发的话那条 extra_hosts 提示永远出不来。
            if side == "container" and reason in ("port", "dns"):
                reason = "container_address"
            failing.append((env, side, reason, obj))

    if failing:
        envs = sorted({e for e, _, _, _ in failing})
        env, side, reason, obj = failing[0]
        detail = str(obj.get("detail") or "").strip()
        who = "平台进程" if side == "host" else "应用容器"
        message = (f"{envs[0] if len(envs) == 1 else '、'.join(envs)} 侧的库预检没通过"
                   f"（{REASON_LABELS.get(reason, reason)}，{who}这一侧）")
        if detail:
            message += f"：{detail[-300:]}"
        return {"ok": False, "reason": reason, "layer": obj.get("layer"), "engine": engine,
                "message": message, "failed_envs": envs, "failed_side": side,
                "fix": _fix_for(reason, engine, side)}

    def _layer_of(results):
        rows = [r for r in (results or {}).values() if r and r.get("ok")]
        if not rows:
            return None
        return "handshake" if all(r.get("layer") == "handshake" for r in rows) else "tcp"

    # 摘要按**实际探到的层级**说，不按引擎列表推断：MySQL 就是宿主侧握手、容器侧只到端口级，
    # 一句「两侧都连通」会把这层不对称抹平——而它正是排查时最需要知道的事。
    hl, cl = _layer_of(host), _layer_of(container)
    layer = "handshake" if (hl == "handshake" and cl == "handshake") else "tcp"
    if layer == "handshake":
        message = "外部库两侧（平台进程 / 应用容器）都握手通过"
    elif hl == "handshake":
        message = ("平台进程侧握手通过；应用容器侧只到端口级"
                   "（迁移容器那个镜像里没有该引擎的客户端）")
    else:
        message = ("外部库两侧端口都可达；该引擎的握手级判据（口令 / 来源是否放开）尚未交付")
    return {"ok": True, "reason": None, "layer": layer,
            "engine": engine, "message": message, "failed_envs": [], "failed_side": None,
            "fix": None}



def _as_port(value, default: int | None = None) -> int | None:
    """端口取整：字符串形态（表单来的）与整数一视同仁，非法值返回 None 交调用方判。"""
    if value is None or value == "":
        return default
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if 0 < n <= 65535 else None


def normalize_target(conn) -> tuple[str, int, str]:
    """同库判定的三元组 `(host, port, database)`，比较前归一化。

    host 转小写并去掉 FQDN 尾点（`db.internal.` 与 `db.internal` 是同一个地方），
    port 缺省按引擎补默认值——端口没填不等于端口不同。
    """
    host = str((conn or {}).get("host") or "").strip().lower().rstrip(".")
    engine = str((conn or {}).get("engine") or "").strip().lower()
    port = _as_port((conn or {}).get("port"), ENGINE_DEFAULT_PORTS.get(engine)) or 0
    db = str((conn or {}).get("database") or "").strip()
    return (host, port, db)


def same_db_target(dev, prod) -> bool:
    """两条连接是否指向**同一个库**。只比库名会把「两个实例上各有一个 prod」误拒。"""
    return normalize_target(dev) == normalize_target(prod) and normalize_target(dev)[0] != ""


def conn_from_raw(raw: dict, env: str = "") -> dict:
    """表单/清单里的原始连接描述 → 登记形态（补默认值、端口取整，**丢掉口令**）。

    口令在这里被主动剔除不是洁癖：这份 dict 会进 `app.json`，而工作区里的文件 AI 读得到。
    """
    raw = dict(raw or {})
    engine = str(raw.get("engine") or "").strip().lower()
    port = _as_port(raw.get("port"), ENGINE_DEFAULT_PORTS.get(engine))
    out = {
        "host": str(raw.get("host") or "").strip(),
        "port": port,
        "database": str(raw.get("database") or "").strip(),
        "user": str(raw.get("user") or "").strip(),
        "engine": engine,
        "container_host": str(raw.get("container_host") or "").strip() or DEFAULT_CONTAINER_HOST,
        "container_port": _as_port(raw.get("container_port"), port),
    }
    if env:
        out["env"] = env
    return out


def cred_from_raw(conn: dict, password: str, env: str = "") -> dict:
    """连接描述 + 口令 → 登记进 `dbcred.<slug>.<env>` 的那份 dict。

    比平台自建凭据多带 `host` / `port`：外部库不在平台实例上。凡是只认
    「host/port 沿用平台同实例」这条旧假设的读取侧，都得看这两个键（见 `cred_engine_url`）。
    """
    conn = conn_from_raw(conn, env)
    # 两个视角都存：`host` 给平台进程（db_query / 操作台 / 宿主侧预检），
    # `container_host` 给从容器里发起的动作（迁移容器、`pg_dump` 取结构）。
    # 只存一个的话，取结构那条就会退回去连平台实例——同一个地址串在两个命名空间含义相反
    # （ADR-0084 决策 1）。
    return {"db": conn["database"], "user": conn["user"], "password": password or "",
            "host": conn["host"], "port": conn["port"], "engine": conn["engine"],
            "container_host": conn["container_host"],
            "container_port": conn["container_port"] or conn["port"]}


def is_external(meta) -> bool:
    """外部直连判据的单点。吃 `Manifest` 也吃行字典/v1 字典——调用点两种形态都有。

    只认清单上的 `db_mode`：`app_project` 里那条同名列早就因为是死 schema 被撤了，
    从行字典里读它等于读一个不存在的真相。
    """
    if meta is None:
        return False
    mode = meta.get("db_mode") if isinstance(meta, dict) else getattr(meta, "db_mode", None)
    return mode == "external"


def container_target(conn) -> tuple[str, int]:
    """这条登记的**容器视角**地址：应用容器与迁移容器住在同一个命名空间，用同一个地址。"""
    c = conn_from_raw(conn or {})
    return c["container_host"], (c["container_port"] or c["port"])


def migrate_context(sf, *, app_id: int, env: str, manifest):
    """三处迁移入口共用的分派：外部直连给 `PlatformLedger`，其余给 None（= 存量语义）。

    做成一个函数而不是让每个调用点自己拼，是因为漏拼一次的后果很安静：
    迁移照跑、绿，台账写进客户的库——正是 ADR-0083 决策 4 禁止的那件事。
    """
    if not is_external(manifest):
        return None
    from app.deploy.sqlrun import PlatformLedger
    conn = ((manifest.get("dbs") if isinstance(manifest, dict)
             else getattr(manifest, "dbs", None)) or {}).get(env) or {}
    host, port = container_target(conn)
    return PlatformLedger(sf=sf, app_id=app_id, host=host, port=port,
                          engine=str(conn.get("engine") or "postgres"))


def data_track_plan(*, stack_tracked: bool, external: bool) -> tuple[bool, str]:
    """迁移这一步跑不跑、以及额外要说的那句话。判据只写一份，dev 与 prod 两处共用。

    票 010-B 曾让外部直连**整体跳过**迁移——那时 `sqlrunner/run.sh` 的 `TARGET_HOST` 缺省指向
    平台实例，照原样跑就是把 sqlchange 写进一个同名空库，而应用连的是客户库，绿色空跑比红难查。
    票 010-C 把线接上了：现在跑，但走 `PlatformLedger` 那条支路——容器那条命令里没有写台账的
    能力，记账落在平台库。
    """
    if not stack_tracked:
        return False, "· 该栈不铺数据轨，跳过迁移"
    if external:
        return True, "· 外部直连：本次执行的记账落在平台台账，不写进你的库"
    return True, ""


def cred_engine_url(base_url, cred: dict) -> str:
    """应用库连接串的单点派生：登记里带了 host 就用它，没带就沿用平台同实例。

    操作台（`db_admin_service.target_engine_url`）与 Agent 工具（`agent/db_tools`）两处都要过
    这条——同一条规则写两遍早晚漂移，而漂移的表现是「一边能查一边查不到」。
    平台自建应用的凭据没有 `host` 键，因此走的仍是老路（零行为变化）。

    MySQL 外部库必须把驱动与方言整条换掉：沿用底座 PG URL 会让 asyncpg 去握 3306，
    报出来的只是「PostgreSQL server ... rejected SSL upgrade」。派生规则与迁移执行器
    共用 `mysqlrun.engine_url` 那一份。
    """
    from sqlalchemy.engine import make_url
    engine = str(cred.get("engine") or "").strip().lower()
    if engine == "mysql":
        from app.deploy import mysqlrun
        return mysqlrun.engine_url(cred)
    url = base_url if hasattr(base_url, "set") else make_url(str(base_url))
    out = url.set(database=cred["db"], username=cred["user"], password=cred.get("password", ""))
    if cred.get("host"):
        out = out.set(host=str(cred["host"]))
        if cred.get("port"):
            out = out.set(port=int(cred["port"]))
    return out.render_as_string(hide_password=False)


def conn_key_problems(conn: dict, allowed, side: str) -> list[str]:
    """连接描述的白名单 / 口令形态键检查（库与外部组件共用一份判据）。

    只拦字面 `password` 等于没拦：换个键名（`PASSWORD`）或塞一条带凭据的连接串
    （`amqp_url`）一样会跟着清单落进 AI 读得到的目录。文案里**不回显值**。
    """
    out: list[str] = []
    for key in conn:
        low = str(key).lower()
        if low in allowed:
            continue
        if any(h in low for h in _SECRET_HINTS):
            out.append(f"{side}不许带 {key}——口令只进平台凭据库，连接串由平台注入环境变量")
        else:
            out.append(f"{side}有平台不认识的键：{key}（可用：{' / '.join(allowed)}）")
    return out


def connection_problems(dbs) -> list[str]:
    """external 模式下的连接登记判据（空 = 可用）。纯函数，不连库。

    文案只报字段名与原因，**不回显值**——同一条描述里可能贴着口令。
    """
    problems: list[str] = []
    if not isinstance(dbs, dict):
        return [f"外部库连接描述形态非法（需 dev / prod 两个对象）：{type(dbs).__name__}"]
    for env in ENVS:
        conn = dbs.get(env)
        if not isinstance(conn, dict) or not conn:
            problems.append(f"外部实例需要登记 {env} 侧的库连接（host / port / database / user / 口令）")
            continue
        for field_name in _REQUIRED:
            if not str(conn.get(field_name) or "").strip():
                problems.append(f"{env} 侧的库连接缺 {field_name}")
        # 大小写归一必须在校验这里就做掉：否则 `"engine":"MySQL"` 会被校验放行、
        # 执行层报「未交付」、取结构又按 MySQL 走——同一个值三处三个答案（审查实测）。
        engine = str(conn.get("engine") or "").strip().lower()
        if engine not in ENGINE_DEFAULT_PORTS:
            known = " / ".join(sorted(ENGINE_DEFAULT_PORTS))
            problems.append(f"{env} 侧的库引擎不认识：{conn.get('engine')!r}（可用：{known}）")
        if conn.get("port") not in (None, "") and _as_port(conn.get("port")) is None:
            problems.append(f"{env} 侧的库端口非法：需在 1-65535")
        if conn.get("container_port") not in (None, "") and _as_port(conn.get("container_port")) is None:
            problems.append(f"{env} 侧的容器视角库端口非法：需在 1-65535")
        problems.extend(conn_key_problems(conn, CONN_KEYS, f"{env} 侧的连接描述"))

    dev, prod = dbs.get("dev"), dbs.get("prod")
    if isinstance(dev, dict) and isinstance(prod, dict) and dev and prod:
        if same_db_target(dev, prod):
            host, port, db = normalize_target(dev)
            problems.append(
                f"dev 与 prod 指向了**同一个库**（{host}:{port}/{db}）——预览期的建表、"
                f"测试数据与 AI 试错会直接打到生产数据上，而且不会报错。请填两个不同的库")
    return problems


# ============================ 探测（唯一带 IO 的那半）============================

PROBE_TIMEOUT = 6.0


async def _docker(*args, timeout=PROBE_TIMEOUT + 6):
    from app.deploy.engine import docker          # 延迟导入避免环
    return await docker(*args, timeout=timeout)


async def _prepare_probe_image() -> None:
    """容器侧探测要在 zcnet 里跑，镜像与迁移容器同一个：探的就是迁移将要面对的那个环境。"""
    from app.deploy.provision import ensure_zcnet
    from app.deploy import sqlrun
    await ensure_zcnet()
    await sqlrun.build_if_missing()


async def _with_deadline(coro, seconds):
    """任何一次探测都必须有界：没有超时的预检会把用户的一次点击挂死。"""
    import asyncio
    try:
        return await asyncio.wait_for(coro, seconds)
    except asyncio.TimeoutError:
        return False, f"探测超过 {seconds:g} 秒未返回（timed out）"


async def _tcp_reachable(host, port, timeout):
    import asyncio
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(str(host), int(port)), timeout)
    except Exception as e:                    # gaierror / ConnectionRefused / TimeoutError 全落文本
        return False, f"{type(e).__name__}: {e}"
    writer.close()
    try:
        await writer.wait_closed()
    except Exception:
        pass
    return True, ""


async def _mysql_handshake(host, port, user, password, database, timeout):
    """MySQL 握手：连上并跑一句 `SELECT 1`，错误里才带得上「口令不对」与「这个来源不被允许」。

    TCP 探通不等于账号能登进去——1045 与 1130 在纯 socket 层是同一个「连上了」；
    不分开，用户就会拿一个本来就对的口令反复去试。
    与迁移执行器共用同一个驱动（aiomysql），不为一个引擎装两套依赖。
    """
    import asyncio
    conn = None
    try:
        import aiomysql
        conn = await asyncio.wait_for(
            aiomysql.connect(host=str(host), port=int(port), user=user, password=password,
                             db=database, connect_timeout=max(int(timeout), 1)),
            timeout + 1)
        async with conn.cursor() as cur:
            await cur.execute("SELECT 1")
            await cur.fetchall()
        return True, ""
    except Exception as e:                      # noqa: BLE001 报错文本按短语归类
        return False, f"{type(e).__name__}: {e}"
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


async def _pg_handshake(host, port, user, password, database, timeout):
    """真握手：只有走到认证与库可见性，才分得开「口令错」「库不存在」「来源没放开」。"""
    import asyncpg
    conn = None
    try:
        conn = await asyncpg.connect(host=str(host), port=int(port), user=user,
                                     password=password, database=database, timeout=timeout)
        return True, ""
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
    finally:
        if conn is not None:
            await conn.close()


def _probe_port(conn, key: str) -> int:
    engine = str((conn or {}).get("engine") or "").lower()
    return _as_port((conn or {}).get(key)) or _as_port((conn or {}).get("port")) \
        or ENGINE_DEFAULT_PORTS.get(engine, 0)


async def probe_host_side(env, conn, password, *, timeout=PROBE_TIMEOUT) -> dict:
    """宿主命名空间：平台进程自己连（`db_query` / 操作台 / 迁移记账读的就是这一侧）。"""
    engine = str((conn or {}).get("engine") or "").lower()
    handshake = engine in HANDSHAKE_ENGINES
    host = str((conn or {}).get("host") or "")
    port = _probe_port(conn, "port")
    if handshake:
        fn = _pg_handshake if engine == "postgres" else _mysql_handshake
        ok, detail = await _with_deadline(
            fn(host, port, str((conn or {}).get("user") or ""), password,
               str((conn or {}).get("database") or ""), timeout), timeout + 1)
    else:
        ok, detail = await _with_deadline(_tcp_reachable(host, port, timeout), timeout + 1)
    return {"side": "host", "env": env, "layer": "handshake" if handshake else "tcp",
            "ok": ok, "reason": None if ok else classify_failure(detail), "detail": detail}


async def probe_container_side(env, conn, password, *, timeout=PROBE_TIMEOUT) -> dict:
    """容器命名空间：起一个一次性容器探。

    这一半边不能省也不能假装：宿主上通的那个地址，容器里往往是另一个东西。
    MySQL 侧镜像里没有客户端、平台也还没有驱动（票 011），所以只探端口——
    `layer` 如实写 `tcp`，让合成层知道「握手没做」不等于「握手通过」。
    """
    from app.deploy import sqlrun
    await _prepare_probe_image()
    engine = str((conn or {}).get("engine") or "").lower()
    host = str((conn or {}).get("container_host") or "").strip() or DEFAULT_CONTAINER_HOST
    port = _probe_port(conn, "container_port")
    # 容器侧只看 `CONTAINER_HANDSHAKE_ENGINES`：那个镜像里有 psql 没有 mysql 客户端。
    handshake = engine in CONTAINER_HANDSHAKE_ENGINES
    # `--entrypoint` 不是可选的：sqlrunner 镜像的默认 CMD 就是 `/run.sh`（跑迁移的那个），
    # 不覆盖入口时 `psql -h …` 会被当成它的参数丢掉，探测变成「在客户库上跑了一遍迁移」。
    # 这条是真栈验收抓出来的，替身测不出来。
    if handshake:
        args = ("run", "--rm", "--network", "zcnet",
                "-e", f"PGPASSWORD={password}", "--entrypoint", "psql", sqlrun.IMAGE,
                "-h", host, "-p", str(port),
                "-U", str((conn or {}).get("user") or ""),
                "-d", str((conn or {}).get("database") or ""),
                "-t", "-A", "-c", "SELECT 1")
    else:
        args = ("run", "--rm", "--network", "zcnet", "--entrypoint", "sh", sqlrun.IMAGE,
                "-c", f"nc -z -w {int(timeout) or 5} {host} {port}")
    code, out = await _with_deadline(_docker(*args), timeout + 12)
    if code is True or code is False:          # 超时那一路 _with_deadline 给的是 (bool, text)
        code, out = 124, out
    ok = code == 0
    detail = "" if ok else str(out or "")[-800:]
    return {"side": "container", "env": env, "layer": "handshake" if handshake else "tcp",
            "ok": ok, "reason": None if ok else classify_failure(detail), "detail": detail}


async def probe_all(conns, passwords, *, timeout=PROBE_TIMEOUT) -> dict:
    """两侧 × 两环境各探一次，合成一份能直接给人看的报告。

    四次一次都不能省：少一次容器侧就是交付「预检全绿、起栈后连不上」，
    少一侧生产库就是让 dev 的探测结果替 prod 作保。
    """
    host, container = {}, {}
    engine = "postgres"
    for env in ENVS:
        conn = (conns or {}).get(env)
        if not conn:
            continue
        engine = str(conn.get("engine") or engine).lower()
        pw = (passwords or {}).get(env) or ""
        host[env] = await probe_host_side(env, conn, pw, timeout=timeout)
        container[env] = await probe_container_side(env, conn, pw, timeout=timeout)
    report = explain_probes(host, container, engine=engine)
    return {**report, "host": host, "container": container}

