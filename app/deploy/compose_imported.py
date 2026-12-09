# app/deploy/compose_imported.py
"""导入应用（stack=imported）的 compose 渲染：按清单逐服务生成（票 003 / ADR-0078）。

v1 的五个栈各有一份写死的 YAML 模板（`compose.py` 的 `_DEV_COMPOSE` 系列），因为形状是平台自己
定的。导入应用的形状由项目决定——服务数、构建方式、端口、环境变量都不固定，所以这里改成
「构造 dict 再 dump」：清单里的 `command` / `context` 是外部输入，手工拼 YAML 字符串会在含
`:`、`#`、`&` 的命令上产出一个解析不了的文档，而那要到 `docker compose up` 才报出来。

两条与 v1 共用的不变式：**只有入口服务对外发布端口**（网关一个应用一个地址）、
**平台托管档才有迁移闸门**（外部实例上没有可跑的迁移，见 ADR-0077）。
"""
from __future__ import annotations

import re

import yaml

from app.deploy import externaldb
from app.deploy.errors import DeployError
from app.deploy.manifest import Manifest

DB_HOST = "zerocode-pg16"
DB_PORT = "5432"

# 挂卷跑法的运行时基座：镜像 + (依赖缓存挂载路径, 卷名后缀)。
# 不给依赖卷的后果不在第一次预览，在每一次：compose down 不带 -v，容器可写层里的依赖跟着没了，
# 下一次预览面对空缓存只能全量重下（与 v1 的 fe_node_modules / pip / m2 卷同一个理由）。
RUNTIMES = {
    "node": {"image": "node:20-alpine", "deps": ("/src/node_modules", "node_modules")},
    "python": {"image": "python:3.12-slim", "deps": ("/root/.cache/pip", "pip_cache")},
    "jvm": {"image": "maven:3.9-eclipse-temurin-17", "deps": ("/root/.m2", "m2")},
}

# 平台自己写进 deploy/.env 的键：清单里的环境变量不许占用它们，否则渲染出的 compose
# 会引用一个语义已经被平台定义过的名字（DEV_DB 指平台库，不是项目想的那个）。
RESERVED_ENV = {"DEV_PORT", "PROD_PORT", "DEV_DB", "DEV_USER", "DEV_PASSWORD",
                "PROD_DB", "PROD_USER", "PROD_PASSWORD", "PROD_VERSION"}

_ZC_RE = re.compile(r"\$\{ZC_[A-Z0-9_]+\}")
_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::[?-][^}]*)?\}")
_ENVKEY_RE = re.compile(r"[^A-Za-z0-9_]")


def _external_db_view(m: Manifest, side: str) -> tuple[str, str, str]:
    """外部直连时的库地址：应用容器住在容器命名空间，所以取登记的**容器视角**那一栏。

    缺登记必须响，不能退回平台别名：那等于让一个直连客户库的应用悄悄去连平台的空库——
    创建、预检、起栈全是绿的，只有数据不对。
    """
    conn = externaldb.conn_from_raw((m.dbs or {}).get(side) or {}, side)
    if not conn["container_host"] or not conn["database"]:
        raise DeployError(
            f"外部直连的应用缺 {side} 侧的库地址登记：请在导入清单的连接表单里补全"
            "（容器视角地址与库名缺一不可）", status=500)
    port = conn["container_port"] or conn["port"]
    scheme = "mysql" if conn["engine"] == "mysql" else "postgresql"
    return conn["container_host"], str(port or ""), scheme


def _zc_map(m: Manifest, side: str, port) -> dict:
    """平台占位符 → 渲染值。多数解析成 compose 的 `${}` 插值引用，真值留在 deploy/.env。"""
    up = side.upper()
    if externaldb.is_external(m):
        host, db_port, scheme = _external_db_view(m, side)
    else:
        host, db_port, scheme = DB_HOST, DB_PORT, "postgresql"
    return {
        "${ZC_ENV}": side,
        "${ZC_DB_HOST}": host,
        "${ZC_DB_PORT}": db_port,
        f"${{ZC_DB_NAME}}": f"${{{up}_DB}}",
        "${ZC_DB_USER}": f"${{{up}_USER}}",
        "${ZC_DB_PASSWORD}": f"${{{up}_PASSWORD}}",
        "${ZC_DB_URL}": (f"{scheme}://${{{up}_USER}}:${{{up}_PASSWORD}}"
                         f"@{host}:{db_port}/${{{up}_DB}}"),
        "${ZC_PORT}": str(port),
    }


def _resolve(m: Manifest, value, side: str, port, svc: str) -> str | None:
    """含平台占位符 → 就地解析成内联值；不含 → None，表示该值要落 deploy/.env。

    未知占位符必须响：原样透传会让 compose 在起栈时报一句看不懂的「变量未定义」，
    而用户手里的清单看着完全正常。
    """
    s = str(value)
    if "${ZC_" not in s:
        return None
    table = _zc_map(m, side, port)
    unknown = sorted({ph for ph in _ZC_RE.findall(s) if ph not in table})
    if unknown:
        raise DeployError(
            f"服务 {svc} 的环境变量用了不认识的平台占位符：{'、'.join(unknown)}"
            f"（可用：{'、'.join(sorted(table))}）")
    for k, v in table.items():
        s = s.replace(k, v)
    return s


def _svc_env_key(svc: str, name: str) -> str:
    """服务级变量的 .env 键名：按服务加前缀，两个服务各有一个 APP_NAME 时才不会互相覆盖。"""
    return ("ZC_SVC_" + _ENVKEY_RE.sub("_", f"{svc}_{name}")).upper()


def _env_key(name: str) -> str:
    return _ENVKEY_RE.sub("_", str(name)).upper()


class _Render:
    """一次渲染的可变累加器：卷声明、.env 追加行、已定义的变量名。"""

    def __init__(self, m: Manifest, side: str):
        self.m = m
        self.side = side
        self.volumes: dict[str, dict] = {}
        self.env_lines: list[str] = []
        self.defined: set[str] = set(RESERVED_ENV)

    def env_of(self, svc: str, env: dict, port, *, namespaced: bool) -> dict:
        out: dict[str, str] = {}
        for k, v in (env or {}).items():
            if _env_key(k) in RESERVED_ENV:
                raise DeployError(f"{svc} 的环境变量 {k} 与平台保留键冲突，请改名")
            got = _resolve(self.m, v, self.side, port, svc)
            if got is not None:
                out[k] = got
                continue
            key = _svc_env_key(svc, k) if namespaced else _env_key(k)
            out[k] = "${" + key + "}"
            self.env_lines.append(f"{key}={v}")
            self.defined.add(key)
        return out

    def wants_db(self, env: dict) -> bool:
        return any("${ZC_DB" in str(v) for v in (env or {}).values())

    def service(self, svc, *, dev: bool) -> dict:
        port = (svc.dev_port or svc.container_port) if dev else svc.container_port
        env = self.env_of(svc.name, svc.env, port, namespaced=True)
        needs_db = self.wants_db(svc.env) and not externaldb.is_external(self.m)
        block: dict = {}
        rt = RUNTIMES.get(svc.runtime or "")
        if dev and svc.dev_mode == "mount" and rt:
            block["image"] = rt["image"]
            block["working_dir"] = "/src"
            vols = [f"../{svc.context}:/src"]
            deps_path, deps_suffix = rt["deps"]
            vol_name = f"{_ENVKEY_RE.sub('_', svc.name)}_{deps_suffix}"
            vols.append(f"{vol_name}:{deps_path}")
            self.volumes[vol_name] = {}
            block["volumes"] = vols
        else:
            if dev:
                # 显式命名而不是让 compose 按「项目名-服务名:latest」隐式起名：删除链路要能
                # 指名清掉它，而隐式名一旦跟着 compose 版本变，就留下一批没人认领的镜像。
                block["image"] = f"zc-{self.m.slug}-{svc.name}:dev"
                block["build"] = f"../{svc.context}"
            else:
                block["image"] = f"zc-{self.m.slug}-{svc.name}:prod-${{PROD_VERSION}}"
                block["build"] = f"../{svc.context}"
                block["restart"] = "unless-stopped"
        if svc.command:
            block["command"] = ["sh", "-c", svc.command]
        if env:
            block["environment"] = env
        block["networks"] = ["default"] + (["zcnet"] if needs_db else [])
        # 依赖顺序只给 `service_started`：平台不知道别人家的服务什么时候「就绪」，
        # 谎报 service_healthy 会让整栈卡在等一个不存在的健康检查上。
        # 迁移闸门是唯一例外——那个容器是平台的，退出码就是就绪信号。
        deps: dict[str, dict] = {d: {"condition": "service_started"} for d in svc.depends_on}
        if needs_db:
            deps["migrate"] = {"condition": "service_completed_successfully"}
        if deps:
            block["depends_on"] = deps
        if svc.expose:
            host_port = self.m.ports["dev"] if dev else self.m.ports["prod"]
            block["ports"] = [f"{host_port}:{port}"]
        return block

    def infra(self, inf, *, dev: bool) -> dict:
        block: dict = {"image": inf.image}
        if inf.command:
            block["command"] = inf.command
        # 基础设施的变量按自己的名字进 .env（不加服务前缀）：它的 command 常常直接引用
        # `${REDIS_PASSWORD}` 这类名字，加了前缀就没人能解析它。
        env = self.env_of(inf.name, inf.env, None, namespaced=False)
        if env:
            block["environment"] = env
        vols = []
        for v in inf.volumes or ():
            vols.append(v)
            name = str(v).split(":", 1)[0]
            if not name.startswith((".", "/", "~", "$")):
                self.volumes[name] = {}
        if vols:
            block["volumes"] = vols
        block["networks"] = ["default"]
        if inf.depends_on:
            block["depends_on"] = {d: {"condition": "service_started"} for d in inf.depends_on}
        if not dev:
            block["restart"] = "unless-stopped"
        return block

    def migrate(self) -> dict:
        up = self.side.upper()
        return {"image": "zerocode-sqlrunner:2",
                "environment": {"TARGET_DB": f"${{{up}_DB}}", "TARGET_USER": f"${{{up}_USER}}",
                                "TARGET_PASSWORD": f"${{{up}_PASSWORD}}", "TARGET_ENV": self.side},
                "volumes": ["../schema:/schema:ro", "../sqlchange:/sql:ro"],
                "networks": ["zcnet"], "restart": "no"}

    def doc(self, *, dev: bool) -> str:
        m = self.m
        entry = [s for s in m.services if s.expose]
        if len(entry) != 1:
            raise DeployError(f"清单的入口服务必须恰好一个，当前 {len(entry)} 个", status=500)
        managed = not externaldb.is_external(m)
        services: dict[str, dict] = {}
        if managed:
            services["migrate"] = self.migrate()
        for inf in m.infra:
            services[inf.name] = self.infra(inf, dev=dev)
        for svc in m.services:
            services[svc.name] = self.service(svc, dev=dev)

        # 变量出处核对：compose 对未定义变量是**静默展开成空串**，不是报错。
        # Redis 口令被展成空、连接串缺一段密码，都属于「栈起来了但业务是坏的」，
        # 而日志里一行提示都没有——所以宁可在渲染期就拦下来。
        text = yaml.safe_dump(services, sort_keys=False, allow_unicode=True)
        undefined = sorted({v for v in _VAR_RE.findall(text)
                            if v not in self.defined and v != "PROD_VERSION"})
        if undefined:
            raise DeployError(
                f"清单引用了平台不会提供的环境变量：{'、'.join(undefined)}。"
                f"请在该服务的 env 里声明它（值可含 ${{ZC_*}} 平台占位符）")

        doc: dict = {"name": f"zc-{m.slug}-{self.side}",
                     "networks": {"default": {}}}
        if managed or any("zcnet" in s.get("networks", []) for s in services.values()):
            doc["networks"]["zcnet"] = {"external": True}
        doc["services"] = services
        if self.volumes:
            doc["volumes"] = self.volumes
        return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)


def render_dev(m: Manifest) -> str:
    return _Render(m, "dev").doc(dev=True)


def render_prod(m: Manifest) -> str:
    return _Render(m, "prod").doc(dev=False)


def env_lines(m: Manifest) -> list[str]:
    """清单里那些字面量环境变量的 .env 行（服务级加前缀、基础设施用自己的名字）。"""
    r = _Render(m, "dev")
    for inf in m.infra:
        r.env_of(inf.name, inf.env, None, namespaced=False)
    for svc in m.services:
        r.env_of(svc.name, svc.env, svc.dev_port or svc.container_port, namespaced=True)
    return r.env_lines
