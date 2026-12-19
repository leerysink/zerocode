# app/deploy/components.py
"""外部组件（导入应用连的使用者已有中间件）登记判据（票 002 / ADR-0090）。

与「外部实例」（externaldb，专指数据库）同形不同权：外部组件只带连接与凭据——
平台不建容器、不跑迁移、不取结构、不删它的任何资源。判据都是纯函数：
清单校验与创建前校验共用同一份，不连库。

口令键**拒绝**（不是告警），判据与 `externaldb.conn_key_problems` 共用一份。
"""
from __future__ import annotations

import re

from app.deploy import externaldb

# 一期认识的组件引擎（单点常量；Spring 标准键映射在 compose_imported）。
COMP_ENGINES = ("rabbitmq", "kafka", "elasticsearch", "mongodb")

# 自定义组件引擎（ADR-0092）：内置清单之外，形状合法即放行——只发占位符与凭据，
# 不做 Spring 注入；隔离判不了，只告警。形状针对**原样值**校验（Ollama 拒、ollama 收），
# 内置名大小写兼容保持现状（先 lower 再比对内置表）。
CUSTOM_ENGINE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

# 各引擎默认端口：端口缺省不等于端口不同（与库的 normalize_target 同口径）。
DEFAULT_PORTS = {"rabbitmq": 5672, "kafka": 9092, "elasticsearch": 9200, "mongodb": 27017}

# 隔离单位字段。dev 与 prod 指向同一实例且同一隔离单位 → 捏在同一份数据上，硬校验拦。
# elasticsearch 的 index 前缀不是连接属性——拦不住也不假称拦得住，只告警（见 component_warnings）。
ISOLATION_FIELDS = {"rabbitmq": "vhost", "mongodb": "database",
                    "elasticsearch": "index_prefix", "kafka": None}

# 连接描述白名单基础键（比库少了 database——只有 mongodb 用它，经隔离单位字段引入）
BASE_KEYS = ("host", "port", "user", "engine", "container_host", "container_port")


def allowed_keys(engine: str) -> tuple[str, ...]:
    """该引擎的连接描述允许哪些键（基础键 + 它自己的隔离单位字段）。"""
    iso = ISOLATION_FIELDS.get(str(engine or "").strip().lower())
    return BASE_KEYS + ((iso,) if iso else ())


def _norm_instance(conn: dict, engine: str) -> tuple[str, int] | None:
    """归一化的实例标识 (host, port)：host 小写去尾点，端口缺省按引擎补默认。"""
    host = str(conn.get("host") or "").strip().lower().rstrip(".")
    if not host:
        return None
    port = externaldb._as_port(conn.get("port"), DEFAULT_PORTS.get(engine)) or 0
    return host, port


def _isolation_value(engine: str, conn: dict) -> str:
    field = ISOLATION_FIELDS.get(engine)
    if not field:
        return ""
    val = str(conn.get(field) or "").strip()
    if field == "vhost" and not val:
        return "/"       # RabbitMQ 的默认 vhost 就是 "/"
    return val


def _isolation_problem(name: str, engine: str, dev: dict, prod: dict) -> str | None:
    """dev 与 prod 同实例同隔离单位 → 问题文案；不同则 None（ES 不在这里判）。"""
    if engine not in COMP_ENGINES or engine == "elasticsearch":
        return None
    a, b = _norm_instance(dev, engine), _norm_instance(prod, engine)
    if not a or not b or a != b:
        return None
    if engine == "kafka":
        # Kafka 没有可隔离的命名单位：同 broker 就是同一套 topic。预览期发出的消息
        # 会被生产消费者取走，不报错也不可回放。
        return (f"组件 {name} 的 dev 与 prod 指向了同一套 kafka"
                f"（{a[0]}:{a[1]}）——kafka 没有可隔离的命名单位，预览期的消息会被生产"
                f"消费者取走，而且不会报错。请填两套不同的 broker")
    field = ISOLATION_FIELDS[engine]
    va, vb = _isolation_value(engine, dev), _isolation_value(engine, prod)
    if va != vb:
        return None
    shown = va or "（空）"
    return (f"组件 {name} 的 dev 与 prod 指向了同一实例的同一个 {field}（{shown}）——"
            f"预览期的读写会直接打到生产数据上，而且不会报错。请用不同的 {field}")


def component_problems(comps) -> list[str]:
    """外部组件的连接登记判据（空 = 可用）。纯函数，不连库；文案不回显值。"""
    problems: list[str] = []
    if not comps:
        return problems
    if not isinstance(comps, dict):
        return [f"外部组件描述形态非法（需 {{组件名: {{dev / prod}}}}）：{type(comps).__name__}"]
    for name, sides in comps.items():
        if not isinstance(sides, dict):
            problems.append(f"外部组件 {name} 需要 dev / prod 两侧的连接描述")
            continue
        engines: dict[str, str] = {}
        for env in externaldb.ENVS:
            conn = sides.get(env)
            if not isinstance(conn, dict) or not conn:
                problems.append(f"外部组件 {name} 需要登记 {env} 侧的连接（host / port / user 等）")
                continue
            raw_engine = str(conn.get("engine") or "").strip()
            engine = raw_engine.lower()
            if engine in COMP_ENGINES:
                engines[env] = engine
            elif CUSTOM_ENGINE_RE.fullmatch(raw_engine):
                engines[env] = engine
                if conn.get("port") in (None, ""):
                    problems.append(f"外部组件 {name} 的 {env} 侧缺端口"
                                    f"（自定义引擎没有默认端口可回退，请填写 port）")
            else:
                known = " / ".join(COMP_ENGINES)
                problems.append(f"外部组件 {name} 的 {env} 侧引擎标识非法：{conn.get('engine')!r}"
                                f"（内置可用：{known}；其它引擎须为小写字母开头的标识符段，"
                                f"最长 32 字符）")
            if not str(conn.get("host") or "").strip():
                problems.append(f"外部组件 {name} 的 {env} 侧缺 host")
            if conn.get("port") not in (None, "") and externaldb._as_port(conn.get("port")) is None:
                problems.append(f"外部组件 {name} 的 {env} 侧端口非法：需在 1-65535")
            if conn.get("container_port") not in (None, "") \
                    and externaldb._as_port(conn.get("container_port")) is None:
                problems.append(f"外部组件 {name} 的 {env} 侧容器视角端口非法：需在 1-65535")
            problems.extend(externaldb.conn_key_problems(
                conn, allowed_keys(engine), f"外部组件 {name} 的 {env} 侧连接描述"))
        if len(engines) == 2:
            if engines["dev"] != engines["prod"]:
                problems.append(f"外部组件 {name} 的 dev 与 prod 引擎不一致："
                                f"{engines['dev']} / {engines['prod']}")
            else:
                p = _isolation_problem(name, engines["dev"], sides["dev"], sides["prod"])
                if p:
                    problems.append(p)
    return problems


def component_warnings(comps) -> list[str]:
    """只告警不拦的项：判不了就不假称判得了（ES 的索引前缀、自定义引擎的隔离语义）。"""
    warns: list[str] = []
    if not isinstance(comps, dict):
        return warns
    for name, sides in comps.items():
        if not isinstance(sides, dict):
            continue
        dev, prod = sides.get("dev"), sides.get("prod")
        if not (isinstance(dev, dict) and isinstance(prod, dict)):
            continue
        eng_dev = str(dev.get("engine") or "").strip().lower()
        eng_prod = str(prod.get("engine") or "").strip().lower()
        if not eng_dev or eng_dev != eng_prod:
            continue
        a, b = _norm_instance(dev, eng_dev), _norm_instance(prod, eng_prod)
        if not (a and b and a == b):
            continue
        if eng_dev == "elasticsearch":
            warns.append(f"外部组件 {name} 的 dev 与 prod 指向同一台 Elasticsearch"
                         f"（{a[0]}:{a[1]}）——索引前缀不是连接属性，平台判断不了是否隔离；"
                         f"请自行确认预览写入不会进生产索引")
        elif eng_dev not in COMP_ENGINES and a[1] > 0:
            # a[1] > 0：端口还没填（归一成 0）的半成品草稿不告警，别拿噪声淹掉真风险
            warns.append(f"外部组件 {name} 的 dev 与 prod 指向同一实例（{a[0]}:{a[1]}）——"
                         f"引擎 {eng_dev} 不是平台内置引擎，平台判断不了它有没有隔离单位、"
                         f"预览期的读写会不会进生产数据；请自行确认两侧数据不会互相污染")
    return warns


def conn_from_raw(raw: dict, env: str = "") -> dict:
    """表单 / 清单里的原始连接描述 → 登记形态（补默认值、端口取整，丢掉不在白名单的键）。"""
    raw = dict(raw or {})
    engine = str(raw.get("engine") or "").strip().lower()
    port = externaldb._as_port(raw.get("port"), DEFAULT_PORTS.get(engine))
    out = {
        "engine": engine,
        "host": str(raw.get("host") or "").strip(),
        "port": port,
        "user": str(raw.get("user") or "").strip(),
        "container_host": str(raw.get("container_host") or "").strip()
                          or externaldb.DEFAULT_CONTAINER_HOST,
        "container_port": externaldb._as_port(raw.get("container_port"), port),
    }
    iso = ISOLATION_FIELDS.get(engine)
    if iso and str(raw.get(iso) or "").strip():
        out[iso] = str(raw.get(iso)).strip()
    if env:
        out["env"] = env
    return out


def cred_from_raw(conn: dict, password: str, env: str = "") -> dict:
    """连接描述 + 口令 → 登记进 `<kind>cred.<slug>.<env>` 的那份 dict。"""
    out = conn_from_raw(conn, env)
    out["password"] = password or ""
    return out


def clean_comps(comps) -> dict:
    """清单里 `comps` 的落盘归一：每侧只留该引擎允许的键（绕过校验直接构造的路径也兜住）。"""
    out: dict = {}
    for name, sides in (comps or {}).items():
        if not isinstance(sides, dict):
            continue
        per_env: dict = {}
        for env in externaldb.ENVS:
            conn = sides.get(env)
            if not isinstance(conn, dict):
                continue
            engine = str(conn.get("engine") or "").strip().lower()
            per_env[env] = {k: v for k, v in conn.items() if k in allowed_keys(engine)}
        out[str(name)] = per_env
    return out


def comp_token(name: str) -> str:
    """组件名 → 占位符 / 环境变量里的 token（大写、非字母数字折成 _）。"""
    return re.sub(r"[^A-Za-z0-9_]", "_", str(name)).upper()


def comp_env_key(name: str, env: str) -> str:
    """已声明组件在 `.env` 里的口令键（每组件每环境一行）。"""
    return f"ZC_COMP_{comp_token(name)}_{env.upper()}_PASSWORD"


async def with_comp_creds(sf, slug: str, meta, creds: dict | None) -> dict:
    """给 `ensure_deploy_files` 的 creds 挂上 `comps`：已声明组件的两侧凭据登记。

    未声明 `comps` 的应用原样返回（不查库）——存量调用点零感知。
    """
    from app.deploy.manifest import as_manifest      # 延迟导入：manifest 顶层 import 本模块

    m = as_manifest(meta)
    out = dict(creds or {})
    if not (m.comps or {}):
        return out
    out["comps"] = {}
    for name in m.comps:
        out["comps"][name] = {}
        for env in externaldb.ENVS:
            from app.deploy import provision
            out["comps"][name][env] = await provision.read_cred(sf, slug, env, kind=name)
    return out


# ============================ 连通性预检（票 004）============================
# 与外部库的 probe_all 同形（两侧 × 两环境），但组件一期只到 **TCP 级**：
# 分不出口令错与来源/白名单，文案不许承诺它们（见 _explain / _REASON_LABELS）。

_COMP_REASON_LABELS = {
    "container_address": "应用容器到不了组件登记的那个地址",
    "dns": "域名解析不出来",
    "port": "地址或端口不通",
    "unknown": "那边报了一句我们没认出的错",
}

_COMP_FIX = {
    "container_address": ("核对「容器视角地址」那一栏：应用容器住在容器命名空间，"
                          "宿主机上能连通的地址在容器里不一定通（Docker Desktop 用 "
                          "host.docker.internal；Linux 侧需容器真能到达的地址）"),
    "port": "核对那一栏的地址与端口（部署机到那个地址是否可达）",
    "dns": "核对地址拼写（域名解析不出来）",
}


def _probe_port(conn, key: str) -> int:
    engine = str((conn or {}).get("engine") or "").strip().lower()
    return (externaldb._as_port((conn or {}).get(key))
            or externaldb._as_port((conn or {}).get("port"))
            or DEFAULT_PORTS.get(engine, 0))


async def probe_host_side(env: str, conn: dict, *, timeout=None) -> dict:
    """宿主命名空间：平台进程侧 TCP 探。"""
    timeout = externaldb.PROBE_TIMEOUT if timeout is None else timeout
    host = str((conn or {}).get("host") or "").strip()
    port = _probe_port(conn, "port")
    ok, detail = await externaldb._with_deadline(
        externaldb._tcp_reachable(host, port, timeout), timeout + 1)
    return {"side": "host", "env": env, "layer": "tcp", "ok": ok,
            "reason": None if ok else externaldb.classify_failure(detail), "detail": detail}


async def probe_container_side(env: str, conn: dict, *, timeout=None) -> dict:
    """容器命名空间：一次性容器里 `nc -z` 探端口（不握手）。"""
    import shlex
    timeout = externaldb.PROBE_TIMEOUT if timeout is None else timeout
    from app.deploy import sqlrun
    await externaldb._prepare_probe_image()
    host = shlex.quote(
        str((conn or {}).get("container_host") or "").strip() or externaldb.DEFAULT_CONTAINER_HOST)
    port = int(_probe_port(conn, "container_port") or 0)
    args = ("run", "--rm", "--network", "zcnet", "--entrypoint", "sh", sqlrun.IMAGE,
            "-c", f"nc -z -w {int(timeout) or 5} {host} {port}")
    code, out = await externaldb._with_deadline(externaldb._docker(*args), timeout + 12)
    if code is True or code is False:          # 超时那一路给的是 (bool, text)
        code, out = 124, out
    ok = code == 0
    detail = "" if ok else str(out or "")[-800:]
    return {"side": "container", "env": env, "layer": "tcp", "ok": ok,
            "reason": None if ok else externaldb.classify_failure(detail), "detail": detail}


def _explain(name: str, host: dict, container: dict, engine: str) -> dict:
    """合成一份报告：判据来自两侧的差；哪一侧失败说清；只说 TCP 级能说的。"""
    failing = []
    for env in externaldb.ENVS:
        for side, results in (("host", host or {}), ("container", container or {})):
            obj = results.get(env)
            if not obj or obj.get("ok"):
                continue
            reason = obj.get("reason") or externaldb.classify_failure(obj.get("detail"))
            if side == "container" and reason in ("port", "dns"):
                reason = "container_address"
            failing.append((env, side, reason, obj))
    if failing:
        envs = sorted({e for e, _, _, _ in failing})
        env, side, reason, obj = failing[0]
        detail = str(obj.get("detail") or "").strip()
        who = "平台进程" if side == "host" else "应用容器"
        message = (f"组件 {name} 的 {envs[0] if len(envs) == 1 else '、'.join(envs)} 侧预检没通过"
                   f"（{_COMP_REASON_LABELS.get(reason, reason)}，{who}这一侧）")
        if detail:
            message += f"：{detail[-300:]}"
        return {"ok": False, "reason": reason, "layer": "tcp", "engine": engine,
                "message": message, "failed_envs": envs, "failed_side": side,
                "fix": _COMP_FIX.get(reason, "把上面那句原文贴给运维")}
    return {"ok": True, "reason": None, "layer": "tcp", "engine": engine,
            "message": f"组件 {name} 两侧端口都可达（仅端口级判据：口令与权限未验证）",
            "failed_envs": [], "failed_side": None, "fix": None}


async def probe_all_components(comps, *, timeout=None) -> dict:
    """逐个组件做两侧 × 两环境 TCP 预检，返回 `{组件名: 报告}`。"""
    out: dict = {}
    for name, sides in (comps or {}).items():
        host: dict = {}
        container: dict = {}
        engine = "rabbitmq"
        for env in externaldb.ENVS:
            conn = (sides or {}).get(env) or {}
            engine = str((conn or {}).get("engine") or engine).strip().lower()
            host[env] = await probe_host_side(env, conn, timeout=timeout)
            container[env] = await probe_container_side(env, conn, timeout=timeout)
        out[name] = {**_explain(name, host, container, engine),
                     "host": host, "container": container}
    return out
