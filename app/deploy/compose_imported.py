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

import json
import os
import re
from pathlib import Path

import yaml

from app.deploy import components, externaldb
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


def _comp_conn(m: Manifest, name: str, side: str) -> dict:
    """已声明组件的某一侧连接描述；缺侧当场报错（不回落另一侧、不渲染空串）。"""
    sides = (m.comps or {}).get(name) or {}
    conn = sides.get(side) if isinstance(sides, dict) else None
    if not isinstance(conn, dict) or not conn:
        raise DeployError(
            f"外部组件 {name} 的 {side} 侧连接描述缺失——请在清单/应用页把两侧地址补全")
    return conn


def _ph(token: str, suffix: str) -> str:
    return "${ZC_" + token + "_" + suffix + "}"


def _comp_placeholders(m: Manifest, side: str) -> dict:
    """每个已声明组件一族占位符 → 该侧的容器视角值。

    HOST / PORT 取**容器视角**（与库同理：同一个地址串在宿主与容器两侧含义相反）；
    PASSWORD 指向 `.env` 的组件口令键（真值只落 deploy/.env，不进清单也不进 compose）。
    URL 按组件方言拼；kafka 没有 URL 语义，`_URL` 给 bootstrap 列表。
    """
    table: dict[str, str] = {}
    for name in (m.comps or {}):
        conn = _comp_conn(m, name, side)
        token = components.comp_token(name)
        engine = str(conn.get("engine") or "").strip().lower()
        host = (str(conn.get("container_host") or "").strip()
                or str(conn.get("host") or "").strip())
        port = str(externaldb._as_port(conn.get("container_port"), None)
                   or externaldb._as_port(conn.get("port"), components.DEFAULT_PORTS.get(engine))
                   or "")
        user = str(conn.get("user") or "").strip()
        pw = "${" + components.comp_env_key(name, side) + "}"
        cred = f"{user}:{pw}@" if user else ""
        if engine == "rabbitmq":
            vhost = str(conn.get("vhost") or "").strip()
            path = "" if vhost in ("", "/") else "/" + vhost.lstrip("/")
            url = f"amqp://{cred}{host}:{port}{path}"
        elif engine == "kafka":
            url = f"{host}:{port}"
        elif engine == "mongodb":
            database = str(conn.get("database") or "").strip()
            url = f"mongodb://{cred}{host}:{port}" + (f"/{database}" if database else "")
        elif engine == "elasticsearch":
            url = f"http://{host}:{port}"
        else:
            url = ""
        table[_ph(token, "HOST")] = host
        table[_ph(token, "PORT")] = port
        table[_ph(token, "USER")] = user
        table[_ph(token, "PASSWORD")] = pw
        table[_ph(token, "URL")] = url
    return table


def _zc_map(m: Manifest, side: str, port) -> dict:
    """平台占位符 → 渲染值。多数解析成 compose 的 `${}` 插值引用，真值留在 deploy/.env。"""
    up = side.upper()
    if externaldb.is_external(m):
        host, db_port, scheme = _external_db_view(m, side)
    else:
        host, db_port, scheme = DB_HOST, DB_PORT, "postgresql"
    table = {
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
    table.update(_comp_placeholders(m, side))
    return table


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


def auto_db_env(m: Manifest, svc) -> dict:
    """JVM 服务的自动连接键：外部库（SPRING_DATASOURCE_*）、appredis 与外部组件。

    这是「工程包一行不改」的落点之一：项目自己的 application.yml 写死 localhost 或只认
    `MYSQL_PASSWORD` 一类变量，平台用 Spring Boot 的标准覆盖键（SPRING_DATASOURCE_*）
    指到登记的外部库。engine 取自清单登记的连接；不认识的引擎不注入——宁可不猜。
    外部组件的标准键见 `auto_comp_env`；清单里声明过的同名键优先（`_Render.service` 的合并）。
    """
    if (svc.runtime or "") != "jvm":
        return {}
    env: dict = {}
    if externaldb.is_external(m):
        conn = ((m.dbs or {}).get("dev") or (m.dbs or {}).get("prod") or {})
        engine = str(conn.get("engine") or "").strip().lower()
        if engine == "mysql":
            # MySQL 8 账号默认 caching_sha2_password，服务端认证缓存冷时（外部库重启后第一次连）必须走完整认证：
            # 要么 TLS，要么显式允许取 RSA 公钥。原先的 useSSL=false 把两条路都堵死 → "Public Key Retrieval is not allowed"。
            url = ("jdbc:mysql://${ZC_DB_HOST}:${ZC_DB_PORT}/${ZC_DB_NAME}"
                   "?useUnicode=true&characterEncoding=utf8&serverTimezone=Asia/Shanghai"
                   "&sslMode=PREFERRED&allowPublicKeyRetrieval=true")
        elif engine == "postgres":
            url = "jdbc:postgresql://${ZC_DB_HOST}:${ZC_DB_PORT}/${ZC_DB_NAME}"
        else:
            url = None      # 不认识的引擎不猜
        if url:
            env = {"SPRING_DATASOURCE_URL": url,
                   "SPRING_DATASOURCE_USERNAME": "${ZC_DB_USER}",
                   "SPRING_DATASOURCE_PASSWORD": "${ZC_DB_PASSWORD}"}
            if any(getattr(i, "name", "") == "appredis" for i in (m.infra or ())):
                env["SPRING_DATA_REDIS_HOST"] = "appredis"
                env["SPRING_DATA_REDIS_PORT"] = "6379"
    env.update(auto_comp_env(m))
    return env


def auto_comp_env(m: Manifest) -> dict:
    """外部组件 → Spring Boot 标准键（只给 JVM 服务；清单里声明的同名键优先）。

    键名按 Spring Boot 文档写死，不从项目配置文件提取。user 为空的组件（免认证的
    ES / Mongo）不注 USERNAME / PASSWORD——注空串会把框架默认值覆盖掉。
    ES 的 Boot 3 与 Boot 2.x 两套键都注：Spring 忽略不认识的属性，省掉版本探测。
    """
    env: dict = {}
    for name in (m.comps or {}):
        sides = (m.comps or {}).get(name) or {}
        if not isinstance(sides, dict):
            continue
        conns = [c for c in (sides.get("dev"), sides.get("prod")) if isinstance(c, dict)]
        if not conns:
            continue
        engine = str(conns[0].get("engine") or "").strip().lower()
        has_user = any(str(c.get("user") or "").strip() for c in conns)
        token = components.comp_token(name)
        if engine == "rabbitmq":
            env["SPRING_RABBITMQ_HOST"] = _ph(token, "HOST")
            env["SPRING_RABBITMQ_PORT"] = _ph(token, "PORT")
            if has_user:
                env["SPRING_RABBITMQ_USERNAME"] = _ph(token, "USER")
                env["SPRING_RABBITMQ_PASSWORD"] = _ph(token, "PASSWORD")
        elif engine == "kafka":
            env["SPRING_KAFKA_BOOTSTRAPSERVERS"] = _ph(token, "URL")
        elif engine == "elasticsearch":
            env["SPRING_ELASTICSEARCH_URIS"] = _ph(token, "URL")
            env["SPRING_ELASTICSEARCH_REST_URIS"] = _ph(token, "URL")
            if has_user:
                env["SPRING_ELASTICSEARCH_USERNAME"] = _ph(token, "USER")
                env["SPRING_ELASTICSEARCH_PASSWORD"] = _ph(token, "PASSWORD")
                env["SPRING_ELASTICSEARCH_REST_USERNAME"] = _ph(token, "USER")
                env["SPRING_ELASTICSEARCH_REST_PASSWORD"] = _ph(token, "PASSWORD")
        elif engine == "mongodb":
            env["SPRING_DATA_MONGODB_URI"] = _ph(token, "URL")
    return env


# 工程自己的 dev server 配置：平台只读，用来发现「前端把 /api 代理到 localhost:<端口>」这层约定。
_DEV_CONF_FILES = ("vite.config.ts", "vite.config.js", "vite.config.mjs",
                   "vue.config.js", "webpack.config.js")
_LOCAL_TARGET_RE = re.compile(r"https?://(?:localhost|127\.0\.0\.1):(\d+)")


def dev_local_bridge(m: Manifest, root) -> str | None:
    """入口服务的开发代理指向 localhost:<某内部服务端口> 时，返回该内部服务的名字。

    容器里 `localhost` 指向入口服务自己，代理注定 ECONNREFUSED。让那个内部服务并入入口的
    网络命名空间（compose 的 `network_mode: service:<入口>`），`localhost:<端口>` 在容器里
    就重新成立了——**不改工程的 vite 配置**。只在「恰好一个入口 + 一个内部服务」且端口
    对得上时启用；多服务或代理指向 DNS 名的情况不动，沿用原语义。
    """
    if root is None:
        return None
    entries = [s for s in m.services if s.expose]
    inners = [s for s in m.services if not s.expose]
    if len(entries) != 1 or len(inners) != 1:
        return None
    entry, inner = entries[0], inners[0]
    ports = {p for p in (inner.dev_port, inner.container_port) if p}
    if not ports:
        return None
    base = Path(root) / entry.context
    for name in _DEV_CONF_FILES:
        conf = base / name
        if not conf.is_file():
            continue
        text = conf.read_text(encoding="utf-8", errors="replace")
        if any(int(p) in ports for p in _LOCAL_TARGET_RE.findall(text)):
            return inner.name
    return None


MAVEN_SETTINGS = "maven-settings.xml"
MAVEN_MIRROR_ENV = "ZEROCODE_MAVEN_MIRROR"
DEFAULT_MAVEN_MIRROR = "https://maven.aliyun.com/repository/public"


def _maven_mirror() -> str:
    """构建期 Maven 镜像；`off`/空串显式关闭。默认值面向境内部署（Central 实测 7-17KB/s）。"""
    raw = os.environ.get(MAVEN_MIRROR_ENV)
    if raw is None:
        return DEFAULT_MAVEN_MIRROR
    raw = raw.strip()
    return "" if raw.lower() in ("", "off", "none") else raw


def _vite_project(ctx: Path) -> bool:
    pkg = ctx / "package.json"
    if not pkg.is_file():
        return False
    try:
        data = json.loads(pkg.read_text(encoding="utf-8", errors="replace"))
    except ValueError:
        return False
    deps = set(data.get("dependencies") or ()) | set(data.get("devDependencies") or ())
    return "vite" in deps


def _nginx_conf(upstream: str | None, upstream_port: int | None) -> str:
    proxy = ""
    if upstream and upstream_port:
        proxy = f"""
    location /api/ {{
        proxy_pass http://{upstream}:{upstream_port};
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
    }}
"""
    return f"""server {{
    listen 80;
    server_name _;
    root /usr/share/nginx/html;
    index index.html;
    client_max_body_size 50m;
{proxy}
    location / {{
        try_files $uri $uri/ /index.html;
    }}
}}
"""


def write_build_assets(root: Path, m: Manifest) -> None:
    """为「工程没自带 Dockerfile」的服务在 `deploy/`（平台保留区）生成构建件。

    US-22 的原口径是「不改工程、但工程要自己可构建」；现在改成平台兜底：生成的 Dockerfile
    与 nginx 反代都落在 deploy/ 里，工程目录一个字节都不动，prod 发布照常七步走。
    已自带 Dockerfile 的服务不生成（render_prod 仍用工程自己的）。
    """
    root = Path(root)
    deploy = root / "deploy"
    mirror = _maven_mirror()
    jvm_needs_mirror = mirror and any(
        (s.runtime or "") == "jvm" and (root / s.context / "pom.xml").is_file()
        for s in m.services)
    if jvm_needs_mirror:
        settings = (f'<?xml version="1.0" encoding="UTF-8"?>\n<settings>\n  <mirrors>\n'
                    f'    <mirror>\n      <id>platform-mirror</id>\n      <url>{mirror}</url>\n'
                    f'      <mirrorOf>*</mirrorOf>\n    </mirror>\n  </mirrors>\n</settings>\n')
        _write(deploy / MAVEN_SETTINGS, settings)

    entries = [s for s in m.services if s.expose]
    inners = [s for s in m.services if not s.expose and s.container_port]
    upstream = inners[0].name if len(inners) == 1 else None
    upstream_port = inners[0].container_port if len(inners) == 1 else None

    for svc in m.services:
        ctx = root / svc.context
        if (ctx / "Dockerfile").is_file():
            continue
        port = svc.container_port or 8080
        if (ctx / "pom.xml").is_file():
            settings_line = (f"COPY deploy/{MAVEN_SETTINGS} /root/.m2/settings.xml\n"
                             if jvm_needs_mirror else "")
            _write(deploy / f"Dockerfile.{svc.name}", f"""# syntax=docker/dockerfile:1
# 平台生成（工程未自带 Dockerfile）：构建上下文 = 应用根，产物落在 deploy/ 保留区。
FROM maven:3.9-eclipse-temurin-17 AS build
WORKDIR /src
{settings_line}COPY {svc.context}/pom.xml ./pom.xml
COPY {svc.context}/src ./src
RUN --mount=type=cache,target=/root/.m2 mvn -B -q -DskipTests -Dmaven.test.skip=true package

FROM eclipse-temurin:17-jre
WORKDIR /app
COPY --from=build /src/target/*.jar /app/app.jar
EXPOSE {port}
ENTRYPOINT ["java", "-jar", "/app/app.jar"]
""")
            continue
        if svc.expose and _vite_project(ctx):
            lock = (f"COPY {svc.context}/package-lock.json ./package-lock.json\n"
                    if (ctx / "package-lock.json").is_file() else "")
            _write(deploy / f"nginx.{svc.name}.conf", _nginx_conf(upstream, upstream_port))
            _write(deploy / f"Dockerfile.{svc.name}", f"""# syntax=docker/dockerfile:1
# 平台生成（工程未自带 Dockerfile）：vite 构建静态产物，nginx 托管并反代 /api。
FROM node:20-alpine AS build
WORKDIR /src
COPY {svc.context}/package.json ./package.json
{lock}RUN npm install --no-audit --no-fund
COPY {svc.context} .
RUN npx vite build

FROM nginx:1.27-alpine
COPY deploy/nginx.{svc.name}.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/dist /usr/share/nginx/html
EXPOSE 80
""")


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.read_text(encoding="utf-8") != content:
        path.write_text(content, encoding="utf-8", newline="")


class _Render:
    """一次渲染的可变累加器：卷声明、.env 追加行、已定义的变量名。"""

    def __init__(self, m: Manifest, side: str, *, root=None):
        self.m = m
        self.side = side
        self.root = Path(root) if root is not None else None
        self.volumes: dict[str, dict] = {}
        self.env_lines: list[str] = []
        # 已声明组件在 .env 里的口令键（ZC_COMP_<NAME>_<ENV>_PASSWORD）由 render_env 落盘；
        # 这里先登记名字，doc() 的「未定义变量」核对才知道它们是平台提供的。
        self.defined: set[str] = set(RESERVED_ENV) | {
            components.comp_env_key(name, side) for name in (m.comps or {})}
        self.bridge = None      # 并入入口网络命名空间的内部服务名（dev only）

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
        # 自动连接键打底、清单里声明的覆盖：声明优先是「用户说了算」的唯一口径。
        env = self.env_of(svc.name, {**auto_db_env(self.m, svc), **(svc.env or {})},
                          port, namespaced=True)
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
            if svc.runtime == "jvm" and self.root is not None \
                    and (self.root / "deploy" / MAVEN_SETTINGS).is_file():
                # 构建期镜像源：文件住在 deploy/（平台保留区），不占工程目录；容器里
                # 没有别的 settings.xml，这个挂载不会覆盖用户自己的配置。
                vols.append(f"../deploy/{MAVEN_SETTINGS}:/root/.m2/settings.xml:ro")
            block["volumes"] = vols
        else:
            if dev:
                # 显式命名而不是让 compose 按「项目名-服务名:latest」隐式起名：删除链路要能
                # 指名清掉它，而隐式名一旦跟着 compose 版本变，就留下一批没人认领的镜像。
                block["image"] = f"zc-{self.m.slug}-{svc.name}:dev"
                block["build"] = f"../{svc.context}"
            else:
                block["image"] = f"zc-{self.m.slug}-{svc.name}:prod-${{PROD_VERSION}}"
                generated = (self.root is not None
                             and not (self.root / svc.context / "Dockerfile").is_file()
                             and (self.root / "deploy" / f"Dockerfile.{svc.name}").is_file())
                block["build"] = ({"context": "..", "dockerfile": f"deploy/Dockerfile.{svc.name}"}
                                  if generated else f"../{svc.context}")
                block["restart"] = "unless-stopped"
        # `command` 是**挂卷预览**的启动命令（mvn spring-boot:run / npm run dev 一类）。
        # prod 跑的是构建出的镜像，入口归镜像自己的 CMD/ENTRYPOINT；把 dev 命令一并渲进
        # prod，会把 nginx/JRE 镜像覆盖成一条容器里根本不存在的命令，起栈必炸。
        if dev and svc.dev_mode == "mount" and svc.command:
            block["command"] = ["sh", "-c", svc.command]
        if env:
            block["environment"] = env
        if self.bridge and svc.name == self.bridge:
            # 并入入口的网络命名空间：前端容器里的 `localhost:<后端端口>` 重新成立，
            # 工程自己的 dev 代理配置一行都不用改。并网后不能再声明自己的 networks。
            block["network_mode"] = f"service:{self.entry_name}"
        else:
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
        self.entry_name = entry[0].name
        self.bridge = dev_local_bridge(m, self.root) if dev else None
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


def render_dev(m: Manifest, *, root=None) -> str:
    """root 是可选的工程根：给了才能做「localhost 代理桥」与 Maven 镜像挂载。"""
    return _Render(m, "dev", root=root).doc(dev=True)


def render_prod(m: Manifest, *, root=None) -> str:
    return _Render(m, "prod", root=root).doc(dev=False)


def env_lines(m: Manifest) -> list[str]:
    """清单里那些字面量环境变量的 .env 行（服务级加前缀、基础设施用自己的名字）。

    平台自动注入的连接键（`auto_db_env`）必须一起进 .env：compose 对未定义变量是
    静默展开成空串，漏写这行等于 Redis 主机名被展开成空。
    """
    r = _Render(m, "dev")
    for inf in m.infra:
        r.env_of(inf.name, inf.env, None, namespaced=False)
    for svc in m.services:
        r.env_of(svc.name, {**auto_db_env(m, svc), **(svc.env or {})},
                 svc.dev_port or svc.container_port, namespaced=True)
    return r.env_lines


def comp_env_lines(m: Manifest, comps_creds: dict) -> list[str]:
    """已声明组件在 .env 里的口令行（每组件每环境一行，真值只落 deploy/.env）。

    缺口令 fail-closed：不渲染成空串、也不回落另一侧的口令；报出组件与侧别，文案不带值。
    免认证组件（user 为空）允许空口令行（仍写出键名，免得 compose 报变量未定义）。
    """
    lines: list[str] = []
    for name in (m.comps or {}):
        sides = (m.comps or {}).get(name) or {}
        for env in ("dev", "prod"):
            conn = sides.get(env) if isinstance(sides, dict) else None
            cred = ((comps_creds or {}).get(name) or {}).get(env)
            if not isinstance(cred, dict):
                raise DeployError(
                    f"外部组件 {name} 的 {env} 侧凭据还没登记——请在应用页「外部组件」区补填口令")
            pw = str(cred.get("password") or "")
            user = str((conn or {}).get("user") or "").strip()
            if not pw and user:
                raise DeployError(
                    f"外部组件 {name} 的 {env} 侧口令还没登记（账号 {user} 已填、口令为空）——"
                    f"请在应用页「外部组件」区补填")
            lines.append(f"{components.comp_env_key(name, env)}={pw}")
    return lines
