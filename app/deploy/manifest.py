# app/deploy/manifest.py
"""应用清单（zc-app/2）：一个应用 = N 个服务 + M 个基础设施容器（ADR-0078）。

清单是 compose 渲染、`prod_roles`、健康判据、回滚与 keep-N 的共同入参。`zc-app/1`（五个模板栈）
经 `manifest_from_stack` 适配成同一形状，但**渲染仍读 `raw`**——逐字节兼容靠的是不搬字段，
不是靠把字段搬一遍（票 001 的硬门槛：五栈产物一个字节都不许动）。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from app.deploy import components, externaldb
from app.deploy.errors import DeployError
from app.deploy.slugs import SLUG_RE

SCHEMA_V1 = "zc-app/1"
SCHEMA_V2 = "zc-app/2"
IMPORTED_STACK = "imported"

# 挂卷跑法认得的运行时名。镜像与依赖卷路径住在 compose_imported.RUNTIMES（渲染细节），
# 两张表必须同键——由 tests/test_compose_imported.py 的钉子对齐，别各写一份。
RUNTIME_NAMES = ("node", "python", "jvm")

_SERVICE_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


@dataclass(frozen=True)
class Service:
    name: str
    context: str                       # 构建上下文（相对应用根）
    expose: bool = False               # 入口服务：唯一占宿主端口对、接受网关路由
    build: str = "dockerfile"          # dockerfile | image
    image: str | None = None
    command: str | None = None
    container_port: int | None = None
    dev_port: int | None = None         # 挂卷跑法下开发服务器监听的容器内端口（缺省同 container_port）
    runtime: str | None = None          # node | python | jvm | None：挂卷跑法靠它选基座镜像与依赖卷
    depends_on: tuple[str, ...] = ()    # 启动顺序：注册中心/配置中心一类要先起来的依赖（票 014）
    health: tuple[str, ...] | None = None   # None = 未声明（缺省 /）；() = 声明了但为空（校验报错）
    env: dict[str, str] = field(default_factory=dict)
    dev_mode: str = "build"            # mount（挂卷跑开发命令）| build（构建镜像跑）


@dataclass(frozen=True)
class Infra:
    name: str
    image: str
    command: str | None = None
    volumes: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    depends_on: tuple[str, ...] = ()


@dataclass(frozen=True)
class Manifest:
    schema: str
    slug: str
    name: str
    stack: str
    ports: dict[str, int]
    services: tuple[Service, ...] = ()
    infra: tuple[Infra, ...] = ()
    db_mode: str | None = None         # None = 平台托管 PG；'external' = 用户外部实例
    dbs: dict = field(default_factory=dict)   # external 时的连接描述（ADR-0084，不含口令）
    comps: dict = field(default_factory=dict)  # 外部组件连接描述（票 002 / ADR-0090，不含口令）
    raw: dict = field(default_factory=dict)

    @property
    def entry(self) -> str:
        """入口服务名；不唯一或没有时返回空串——判据不成立时不谎报入口。"""
        exposed = [s.name for s in self.services if s.expose]
        return exposed[0] if len(exposed) == 1 else ""


def _health_of(raw) -> tuple[str, ...] | None:
    """未声明 → None（缺省 /）；字符串 → 单元素；列表 → 元组；其它形态 → 空元组（交 validate 报）。"""
    if raw is None:
        return None
    if isinstance(raw, str):
        return (raw,)
    if isinstance(raw, (list, tuple)):
        return tuple(str(x) for x in raw)
    return ()


def _env_of(raw) -> dict[str, str]:
    return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


def _ports_of(meta: dict) -> dict[str, int]:
    ports = meta.get("ports")
    if not isinstance(ports, dict):
        return {}
    return {k: v for k, v in ports.items() if isinstance(v, int) and not isinstance(v, bool)}


def manifest_from_stack(meta: dict) -> Manifest:
    """zc-app/1（或 `get_app` 的扁平行）→ 清单对象。

    刻意**不抛**：形态不对由 `validate` 报，渲染侧的报错口径保持原样（存量调用点传进来的可能是
    没有 `schema` 键的行字典，不能因此换一种失败方式）。
    v1 的健康路径与端口真相仍住在 `raw` 里（engine/prod 读的是那一份），清单层不另造一份。
    """
    stack = meta.get("stack") or ""
    names = ("frontend",) if stack == "static" else ("frontend", "backend")
    services = tuple(Service(name=n, context=n, expose=(n == "frontend"), dev_mode="mount")
                     for n in names)
    return Manifest(schema=meta.get("schema") or SCHEMA_V1, slug=meta.get("slug") or "",
                    name=meta.get("name") or "", stack=stack, ports=_ports_of(meta),
                    services=services, raw=meta)


def _deps_of(raw) -> tuple[str, ...]:
    if isinstance(raw, str):
        return (raw,)
    if isinstance(raw, (list, tuple)):
        return tuple(str(x) for x in raw)
    return ()


def manifest_from_v2(meta: dict) -> Manifest:
    """zc-app/2 → 清单对象。字段形态不对不抛，交给 `validate` 统一报。"""
    services = tuple(
        Service(name=str(s.get("name") or ""), context=str(s.get("context") or ""),
                expose=bool(s.get("expose")), build=str(s.get("build") or "dockerfile"),
                image=s.get("image") or None, command=s.get("command") or None,
                container_port=s.get("container_port")
                if isinstance(s.get("container_port"), int) else None,
                dev_port=s.get("dev_port") if isinstance(s.get("dev_port"), int) else None,
                runtime=s.get("runtime") or None,
                health=_health_of(s.get("health")), env=_env_of(s.get("env")),
                dev_mode=str(s.get("dev_mode") or "build"),
                depends_on=_deps_of(s.get("depends_on")))
        for s in (meta.get("services") or []) if isinstance(s, dict))
    infra = tuple(
        Infra(name=str(i.get("name") or ""), image=str(i.get("image") or ""),
              command=i.get("command") or None,
              volumes=tuple(str(v) for v in (i.get("volumes") or [])),
              env=_env_of(i.get("env")),
              depends_on=_deps_of(i.get("depends_on")))
        for i in (meta.get("infra") or []) if isinstance(i, dict))
    db_mode = meta.get("db_mode")
    dbs = meta.get("dbs")
    comps = meta.get("comps")
    return Manifest(schema=SCHEMA_V2, slug=meta.get("slug") or "", name=meta.get("name") or "",
                    stack=meta.get("stack") or IMPORTED_STACK, ports=_ports_of(meta),
                    services=services, infra=infra,
                    db_mode=db_mode if isinstance(db_mode, str) else None,
                    dbs=dbs if isinstance(dbs, dict) else {},
                    comps=comps if isinstance(comps, dict) else {}, raw=meta)


def as_manifest(meta) -> Manifest:
    """渲染入参收敛：清单对象原样返回；字典按 `schema` 分派（缺省按 v1，存量行字典没有这个键）。"""
    if isinstance(meta, Manifest):
        return meta
    if not isinstance(meta, dict):
        raise DeployError(f"应用清单形态非法：{type(meta).__name__}", status=500)
    if meta.get("schema") == SCHEMA_V2 or "services" in meta:
        return manifest_from_v2(meta)
    if meta.get("stack") == IMPORTED_STACK:
        # 导入应用没有「按栈推导服务」这条路：它的服务住在 app.json 里。走到这里说明调用方
        # 把 app_project 行字典当成了清单——v1 适配器会凭空造一对 frontend/backend，
        # 渲染出不存在的构建上下文与 `8211:None` 这种废端口映射，而且一声不响。
        raise DeployError(
            "导入应用的 compose 渲染需要 zc-app/2 清单：请先 load_manifest(应用目录)，"
            "不要把 app_project 行字典直接传进来", status=500)
    return manifest_from_stack(meta)


def _context_escapes(context: str) -> bool:
    """构建上下文是否越出应用工作区（绝对路径 / 盘符 / 任意 `..` 段 / 空）。"""
    if not context or not isinstance(context, str):
        return True
    if _DRIVE_RE.match(context):
        return True
    posix = context.replace("\\", "/")
    p = PurePosixPath(posix)
    return p.is_absolute() or any(part == ".." for part in p.parts)


def validate(m: Manifest, *, require_ports: bool = True) -> list[str]:
    """清单问题清单（空 = 可用）。纯函数：不读盘、不连库、不起容器。

    `require_ports=False` 给**创建之前**用：`ports` 是平台在创建流程里分配后才写进清单的封套字段，
    在那之前判它等于要求一个此刻不可能存在的值。用户 authored 的部分（服务、入口、上下文、
    健康路径、变量）两种模式都判。
    """
    problems: list[str] = []
    if m.schema not in (SCHEMA_V1, SCHEMA_V2):
        problems.append(f"未知的应用清单 schema：{m.schema!r}")
    if not SLUG_RE.fullmatch(m.slug or ""):
        problems.append(f"slug 非法（需 ^[a-z][a-z0-9]{{1,39}}$）：{m.slug!r}")
    if require_ports and (not isinstance(m.ports.get("prod"), int)
                          or not isinstance(m.ports.get("dev"), int)):
        problems.append(f"端口对不完整（需 prod 与 dev 两个整数）：{m.ports!r}")
    exposed = [s.name for s in m.services if s.expose]
    if len(exposed) != 1:
        problems.append(f"入口服务必须恰好一个，当前 {len(exposed)} 个：{'、'.join(exposed) or '无'}")
    known = {s.name for s in m.services} | {i.name for i in m.infra}
    for node in (*m.services, *m.infra):
        for dep in node.depends_on:
            if dep == node.name:
                problems.append(f"{node.name} 不能依赖自己")
            elif dep not in known:
                # 引用不存在的服务不是「忽略就好」：compose 会在起栈时报一句
                # "service X depends on undefined service Y"，那是一条英文的、
                # 发生在用户已经点了启动之后的失败。
                problems.append(f"{node.name} 依赖了不存在的服务 {dep}"
                                f"（可用：{'、'.join(sorted(known)) or '无'}）")

    for s in m.services:
        if not _SERVICE_NAME_RE.fullmatch(s.name or ""):
            problems.append(f"服务名非法（需 ^[a-z][a-z0-9_-]{{0,39}}$）：{s.name!r}")
        if _context_escapes(s.context):
            problems.append(f"服务 {s.name} 的构建上下文越出工作区：{s.context!r}")
        if (m.stack == IMPORTED_STACK and s.dev_mode == "mount"
                and s.runtime not in RUNTIME_NAMES):
            # 只管导入应用：v1 五个栈同样是挂卷跑法，但基座镜像写在 compose 模板里，
            # 不走 runtime 字段，套这条规则会把五个存量栈全判成非法。
            # 渲染器对不认识的 runtime 会回落到「构建镜像跑」——那是静默降级：用户以为改代码
            # 即时生效，实际每次都要重建镜像。宁可在清单校验时就拦住。
            problems.append(f"服务 {s.name} 选了挂卷预览但没有可用的运行时基座"
                            f"（runtime 需为 {' / '.join(RUNTIME_NAMES)} 之一），"
                            f"请改 runtime 或把预览方式改成构建镜像")
        if s.health is not None:
            if not s.health:
                problems.append(f"服务 {s.name} 声明了健康路径但为空"
                                f"（未声明则缺省 /，只要连通请写 [\"tcp\"]）")
            for p in s.health:
                if p != "tcp" and not p.startswith("/"):
                    problems.append(f"服务 {s.name} 的健康路径必须以 / 开头或为 tcp：{p!r}")
    for i in m.infra:
        if not _SERVICE_NAME_RE.fullmatch(i.name or ""):
            problems.append(f"基础设施容器名非法：{i.name!r}")
        if not i.image:
            problems.append(f"基础设施容器 {i.name} 缺镜像")
    # 外部组件（票 002 / ADR-0090）：组件名与既有节点同族规则、不得与服务/基础设施撞名，
    # 连接描述与隔离判据的纯函数住在 components。
    comp_tokens: dict[str, str] = {}
    for name in (m.comps or {}):
        if not _SERVICE_NAME_RE.fullmatch(str(name)):
            problems.append(f"外部组件名非法（需 ^[a-z][a-z0-9_-]{{0,39}}$）：{name!r}")
        if name in known:
            problems.append(f"外部组件 {name} 与既有服务/基础设施容器重名，请改名")
        token = components.comp_token(name)
        if token == "DB":
            # 组件名 db 会与 ${ZC_DB_*} 数据库占位符族撞车（渲染时表会互相覆盖）
            problems.append(f"外部组件名 {name!r} 会占用数据库占位符（ZC_DB_*），请改名")
        elif token in comp_tokens:
            problems.append(f"外部组件 {name!r} 与 {comp_tokens[token]!r} 的占位符同名"
                            f"（ZC_{token}_*），请改名")
        else:
            comp_tokens[token] = name
    problems.extend(components.component_problems(m.comps))
    # 外部直连（ADR-0083/0084）：库不归平台建，dev 与 prod 登记的是使用者已有的两个库。
    # **dev ≠ prod 是硬校验不是提示**——同库时预览期写入直达生产数据且不会报错，
    # 这是整个设计里唯一能造成不可逆数据损失的路径。判据本身住在 externaldb，
    # 这里只挂那道闸：平台托管档（db_mode=None）与五栈一条都不判。
    if externaldb.is_external(m):
        problems.extend(externaldb.connection_problems(m.dbs))
    return problems


def load_manifest(root) -> Manifest:
    """读 `<root>/app.json` → 清单对象；缺失 / 损坏 / 未知 schema 一律 DeployError。"""
    f = Path(root) / "app.json"
    if not f.is_file():
        raise DeployError(f"应用清单缺失: {root}", status=404)
    try:
        meta = json.loads(f.read_text(encoding="utf-8"))
    except Exception as e:
        raise DeployError(f"app.json 损坏: {e}", status=500)
    if not isinstance(meta, dict):
        raise DeployError("app.json 顶层不是对象", status=500)
    schema = meta.get("schema")
    if schema == SCHEMA_V2:
        return manifest_from_v2(meta)
    if schema == SCHEMA_V1:
        return manifest_from_stack(meta)
    raise DeployError(f"未知的应用清单 schema: {schema!r}", status=500)
