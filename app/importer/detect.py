# app/importer/detect.py
"""导入清单自动探测（票 002）。

设计约束有两条，都是被测试钉住的：

1. **输出键名与 `zc-app/2` 清单一致**（`name/context/expose/build/container_port/dev_port/
   dev_mode/command/health/env`）。草稿经用户确认后要原样喂给 `manifest_from_v2`，中间加一层
   键名翻译就会变成「探测说的和清单记的不是一回事」。
2. **不确定就标 `needs_confirm`，不许猜得很自信**。探测错了用户能在向导里改；探测错了却没标记，
   用户会以为那是事实——表现是预览起不来，而他根本不知道要去改哪一格。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from app.importer.zipguard import ARTIFACT_DIRS

FRONTEND_DEPS = {"vue", "react", "svelte", "next", "nuxt", "vite", "@angular/core", "solid-js"}
NODE_BACKEND_DEPS = {"express", "koa", "@koa/router", "fastify", "@nestjs/core", "@hapi/hapi"}
PYTHON_PORTS = (("fastapi", 8000), ("django", 8000), ("flask", 5000))
ENTRY_HINTS = ("gateway", "nginx", "web", "front", "ui", "server", "api", "app", "main")
NAME_MAX = 40

# 语言 → 挂卷预览的运行时基座名（取值必须在 manifest.RUNTIME_NAMES 里，否则清单校验会拦下来）。
# go 与「只有 Dockerfile」的项目没有平台基座镜像，探测成 build 跑法，不给 runtime。
_RUNTIME_OF = {"frontend": "node", "node": "node", "python": "python", "jvm": "jvm"}

_EXPOSE_RE = re.compile(r"(?im)^\s*EXPOSE\s+(.+)$")
_PORT_FLAG_RE = re.compile(r"--(?:port|p)[= ]+(\d+)")
_MODULE_RE = re.compile(r"<module>\s*([^<\s]+)\s*</module>")


def _read_text(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _read_json(p: Path) -> dict:
    try:
        got = json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _is_artifact_dir(name: str) -> bool:
    return name in ARTIFACT_DIRS or name.startswith(".")


def _safe_name(raw: str, taken: set[str]) -> str:
    s = re.sub(r"[^a-z0-9_-]", "-", (raw or "").lower()).strip("-_")
    if not s or not s[0].isalpha():
        s = "svc-" + s
    s = s[:NAME_MAX]
    out, i = s, 2
    while out in taken:
        out = f"{s[:NAME_MAX - 2]}{i}"
        i += 1
    return out


def _child_dirs(root: Path) -> list[Path]:
    try:
        return sorted((p for p in root.iterdir() if p.is_dir() and not _is_artifact_dir(p.name)),
                      key=lambda p: p.name)
    except OSError:
        return []


def _maven_modules(d: Path) -> list[Path]:
    """列 `<modules>` 指向的子目录（Spring Cloud 常见是父 pom + 若干模块）。"""
    pom = d / "pom.xml"
    if not pom.is_file():
        return []
    out = []
    for m in _MODULE_RE.findall(_read_text(pom)):
        sub = (d / m).resolve()
        try:
            sub.relative_to(d.resolve())
        except ValueError:
            continue                      # 模块写在仓库外：不跟
        if sub.is_dir() and not _is_artifact_dir(sub.name):
            out.append(sub)
    return out


def _candidates(root: Path) -> list[Path]:
    """服务候选目录：根（若它自己就是工程）+ 一层子目录 + maven 模块（递归到有界深度）。"""
    out: list[Path] = []
    seen: set[Path] = set()

    def add(d: Path):
        if d not in seen:
            seen.add(d)
            out.append(d)

    if _has_marker(root):
        add(root)
    for d in _child_dirs(root):
        add(d)
        for sub in _maven_modules(d):
            add(sub)
            for s2 in _maven_modules(sub):
                add(s2)
    return out


def _markers(d: Path) -> dict:
    return {"pkg": d / "package.json", "pom": d / "pom.xml",
            "gradle": d / "build.gradle" if (d / "build.gradle").is_file() else d / "build.gradle.kts",
            "req": d / "requirements.txt", "pyproject": d / "pyproject.toml",
            "gomod": d / "go.mod", "docker": d / "Dockerfile"}


def _has_marker(d: Path) -> bool:
    return any(p.is_file() for p in _markers(d).values())


def _exposed_port(d: Path) -> int | None:
    text = _read_text(d / "Dockerfile")
    ports = [int(x) for line in _EXPOSE_RE.findall(text) for x in re.findall(r"\d+", line) if int(x) < 65536]
    return max(ports) if ports else None


_SRV_PORT_RE = re.compile(r"\s+port\s*:\s*(\d+)\s*$")
_SRV_PROP_RE = re.compile(r"(?m)^\s*server\.port\s*=\s*(\d+)\s*$")


def _spring_port(d: Path) -> int | None:
    """`server.port`（Spring 约定）：src/main/resources 与工程根两处找 application.*。

    读配置而不是猜默认端口：后端实际监听 8381 而清单写 8080 时，前端的 localhost:<端口>
    代理桥与 prod 的 nginx 反代都会指错。只扫顶层 server 块，不引 YAML 依赖。
    """
    names = ("application.yml", "application.yaml", "application.properties")
    candidates = [d / "src" / "main" / "resources" / n for n in names] + [d / n for n in names]
    for p in candidates:
        text = _read_text(p)
        if not text:
            continue
        if p.suffix == ".properties":
            m = _SRV_PROP_RE.search(text)
            if m:
                return int(m.group(1))
            continue
        in_server = False
        for line in text.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if not line[0].isspace():
                in_server = line.split(":", 1)[0].strip() == "server"
                continue
            if in_server:
                m = _SRV_PORT_RE.match(line)
                if m:
                    return int(m.group(1))
    return None


def _classify(d: Path) -> dict | None:
    """一个目录 → 服务画像（role/port/dev/health/confidence）。认不出返回 None。"""
    m = _markers(d)
    port = _exposed_port(d)
    confident_port = port is not None

    if m["pkg"].is_file():
        pkg = _read_json(m["pkg"])
        deps = set(pkg.get("dependencies") or {}) | set(pkg.get("devDependencies") or {})
        scripts = pkg.get("scripts") or {}
        dev_script = scripts.get("dev") or scripts.get("start") or ""
        is_fe = bool(deps & FRONTEND_DEPS) and (
            (d / "index.html").is_file() or any((d / "src" / f"main.{ext}").is_file()
                                                for ext in ("js", "ts", "jsx", "tsx")))
        if is_fe:
            return {"role": "frontend", "port": port if confident_port else 80,
                    "confident_port": confident_port, "dev_mode": "mount" if dev_script else "build",
                    "command": "npm install && npm run dev" if dev_script else None,
                    "dev_port": int(_PORT_FLAG_RE.search(dev_script).group(1))
                                if _PORT_FLAG_RE.search(dev_script) else 5173,
                    "health": ["/"], "confident_health": True, "needs_command": False}
        if not dev_script and not (deps & NODE_BACKEND_DEPS) and not (d / "Dockerfile").is_file():
            # 纯工具脚本包（pptx 生成、运维脚本一类）：没有 dev/start、没有服务框架、
            # 也没有 Dockerfile——不是可运行服务。当成服务会让文档目录背上一次必挂的构建。
            return None
        return {"role": "node", "port": port if confident_port else 3000,
                "confident_port": confident_port, "dev_mode": "mount" if dev_script else "build",
                "command": "npm install && npm run dev" if dev_script else None,
                "dev_port": int(_PORT_FLAG_RE.search(dev_script).group(1))
                            if _PORT_FLAG_RE.search(dev_script) else 3000,
                "health": ["/api/health"], "confident_health": bool(deps & NODE_BACKEND_DEPS),
                "needs_command": not dev_script,
                "looks_backend": bool(deps & NODE_BACKEND_DEPS) or not is_fe}

    if m["pom"].is_file() or m["gradle"].is_file():
        build = _read_text(m["pom"]) if m["pom"].is_file() else _read_text(m["gradle"])
        runnable = ("spring-boot-maven-plugin" in build or "org.springframework.boot" in build
                    or "com.github.node-gradle" in build or "application" in build
                    or (d / "Dockerfile").is_file())
        if not runnable:
            return None                   # 纯依赖模块（common/api 包）不是可部署单元
        actuator = "spring-boot-starter-actuator" in build
        listen = port if port is not None else _spring_port(d)
        return {"role": "jvm", "port": listen if listen is not None else 8080,
                "confident_port": listen is not None, "dev_mode": "mount",
                "command": "mvn -B spring-boot:run", "dev_port": listen or 8080,
                "health": ["/actuator/health"] if actuator else ["/"],
                "confident_health": actuator, "needs_command": False}

    if m["req"].is_file() or m["pyproject"].is_file():
        body = (_read_text(m["req"]) + _read_text(m["pyproject"])).lower()
        fw = next(((name, p) for name, p in PYTHON_PORTS if name in body), None)
        return {"role": "python", "port": port if confident_port else (fw[1] if fw else 8000),
                "confident_port": confident_port, "dev_mode": "mount", "command": None,
                "dev_port": port or (fw[1] if fw else 8000),
                "health": ["/api/health"], "confident_health": fw is not None,
                "needs_command": True, "redis": "redis" in body}

    if m["gomod"].is_file():
        return {"role": "go", "port": port if confident_port else 8080,
                "confident_port": confident_port, "dev_mode": "build", "command": None,
                "dev_port": port or 8080, "health": ["/healthz"], "confident_health": False,
                "needs_command": True}

    if m["docker"].is_file():
        return {"role": "docker", "port": port if confident_port else 8080,
                "confident_port": confident_port, "dev_mode": "build", "command": None,
                "dev_port": port or 8080, "health": ["/"], "confident_health": False,
                "needs_command": True}

    return None


def _service(d: Path, root: Path, taken: set[str]) -> dict | None:
    profile = _classify(d)
    if profile is None:
        return None
    name = "app" if d == root else _safe_name(d.name, taken)
    taken.add(name)
    needs: list[str] = []
    if not profile["confident_port"]:
        needs.append("container_port")
    if not profile["confident_health"]:
        needs.append("health")
    if profile["needs_command"]:
        needs.append("command")
    if profile["dev_mode"] == "mount" and not profile["command"]:
        needs.append("dev_mode")
    return {"name": name, "context": "." if d == root else d.relative_to(root).as_posix(),
            "expose": False, "build": "dockerfile", "runtime": _RUNTIME_OF.get(profile["role"]),
            "container_port": profile["port"],
            "dev_port": profile["dev_port"], "dev_mode": profile["dev_mode"],
            "command": profile["command"], "health": profile["health"], "env": {},
            "needs_confirm": needs}


def _collect_sql(root: Path, limit: int = 20) -> list[dict]:
    out = []
    for p in sorted(root.rglob("*.sql")):
        rel_parts = p.relative_to(root).parts
        if any(part in ARTIFACT_DIRS for part in rel_parts[:-1]):
            continue
        try:
            size = p.stat().st_size
        except OSError:
            continue
        out.append({"path": p.relative_to(root).as_posix(), "bytes": size})
    if len(out) > limit:
        out = sorted(out, key=lambda s: -s["bytes"])[:limit]
    return out


def detect(root) -> dict:
    """扫一棵工程目录 → 清单草稿 `{services, infra, sql, notes}`。纯函数，不写盘。"""
    root = Path(root)
    notes: list[str] = []
    taken: set[str] = set()
    services = [s for s in (_service(d, root, taken) for d in _candidates(root)) if s]

    if not services:
        notes.append("未探测到可运行服务：请手工补全清单（至少要有一个对外服务）。")
        return {"services": [], "infra": [], "sql": [], "notes": notes}

    frontend = next((s for s in services if s["name"] in ("frontend", "web", "ui")
                     and "." not in s["context"]), None)
    entry = frontend
    if entry is None:
        hint = next((s for s in services if any(h in s["name"] for h in ENTRY_HINTS)), None)
        entry = hint or services[0]
        notes.append(f"入口服务按名称推断为「{entry['name']}」（对外只暴露它一个），请确认。")
    entry["expose"] = True

    if len(services) > 1 and frontend is None:
        notes.append("识别到多个可运行服务：其余服务不占宿主端口，走容器网络互访。")

    for s in services:
        if s["needs_confirm"]:
            notes.append("待确认：" + f"{s['name']} 的 " + "、".join(s["needs_confirm"]))
    if any(s["dev_mode"] == "build" for s in services):
        notes.append("部分服务没有可用的开发启动命令，预览时按镜像构建运行（改代码需重建）。")

    req_blobs = "".join(_read_text(d / "requirements.txt") + _read_text(d / "pyproject.toml")
                        + _read_text(d / "pom.xml") + _read_text(d / "go.mod")
                        for d in _candidates(root)).lower()
    infra: list[dict] = []
    if "redis" in req_blobs or "jedis" in req_blobs or "lettuce" in req_blobs:
        infra.append({"name": "appredis", "image": "redis:7-alpine", "command": None,
                      "volumes": [], "env": {}, "needs_confirm": ["image", "version"]})
        notes.append("探测到 Redis 依赖，已提出一个 appredis 基础设施容器，请确认镜像与版本。")

    sql = _collect_sql(root)
    if sql:
        # 只作信息性列出（ADR-0083）：平台不再从导入包里挑一份 SQL 去执行——库是使用者已有的，
        # 数据已经在里面。列出来但不给「选一个跑」的语义，否则用户会以为选了就会建表。
        notes.append(f"发现 {len(sql)} 个 .sql 文件，已列出供参考；平台不会自动执行它们。")
    else:
        notes.append("未发现 .sql 文件：库结构由后续数据轨建立。")

    return {"services": services, "infra": infra, "sql": sql, "notes": notes}
