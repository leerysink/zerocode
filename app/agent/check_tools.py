"""Agent 预设自检：`run_check` 只在一次性容器里跑平台写死的检查项（ADR-0046）。

模型能给的只有 preset 名，命令/参数/路径全部由这里按 stack 与工程事实决定——它是**不是**命令
模板，新增一项必须改这份代码。执行载体与迁移容器同构：`docker compose run --rm --no-deps -T`，
复用 dev 栈的 node_modules / .m2 具名卷，冷启动之后才快；但**不**依赖 dev 栈在跑。

结果是报告而非闸门：检查未通过返回 `ok=True, passed=False`（模型按输出里的 file:line 去修），
只有平台侧故障（docker 不可用、超时、deploy/ 还没渲染）才是 `ok=False`。
"""
from __future__ import annotations

import json
import logging
import time

logger = logging.getLogger(__name__)

PRESETS = ("frontend_typecheck", "backend_compile", "backend_test", "frontend_test")
OUTPUT_CHARS = 8_000
RUN_TIMEOUT = 900        # 冷启动 + npm install / mvn 首次下载都可能上分钟
# 测试档另给一档：compose run 要先把 migrate 跑到 service_completed_successfully（重放结构轨 +
# 数据轨）才起一次性容器，再装依赖、跑用例。Maven 首包下载最容易越过 900s，
# 而「超时」在结果里是 ok=False 的平台故障，会让一个本该通过的测试档白烧一轮。
TEST_TIMEOUT = 1800

_TS_CHECK = "npm install --no-audit --no-fund --loglevel=error && npx vue-tsc --noEmit"
# Node 小栈的后端类型检查：与工程自己的 `npm run typecheck` 同一条命令（模板 package.json 里就是
# tsc --noEmit），所以模型自检红了与本地跑红的会是同一批 file:line。
_BE_TS_CHECK = "npm install --no-audit --no-fund --loglevel=error && npx tsc --noEmit"
_FE_BUILD = ("npm install --no-audit --no-fund --loglevel=error && "
             "npx vite build --outDir /tmp/zc-check-dist --emptyOutDir")
_FALLBACK_NOTE = ("工程未装类型检查器（vue-tsc），已降级为 vite build 编译检查"
                  "（产物写容器内 /tmp，不落工作区）")

# 测试档的命令与各栈自己的口径对齐（与 backend_compile 同一个道理：模型自检红了与本地跑红的
# 必须是同一批用例）。Python 侧的测试依赖走 requirements-dev.txt，运行期镜像不装测试件。
_BE_PYTEST = ("pip install -q -r requirements.txt -r requirements-dev.txt"
              " && python -m pytest -q")
_BE_VITEST = "npm install --no-audit --no-fund --loglevel=error && npm test"


class _CheckError(Exception):
    """检查项无法执行（不是「检查没通过」）：文案直接回给模型。"""


def _frontend_check(root) -> dict:
    pkg = root / "frontend" / "package.json"
    if not pkg.is_file():
        raise _CheckError("frontend/package.json 不存在，无法做前端检查")
    raw = pkg.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except ValueError:
        data = {}
    dev = data.get("devDependencies") or {}
    scripts = data.get("scripts") or {}
    has_tsc = "vue-tsc" in dev or "vue-tsc" in scripts.get("build", "")
    if has_tsc:
        return {"service": "frontend", "argv": ["sh", "-c", _TS_CHECK]}
    return {"service": "frontend", "argv": ["sh", "-c", _FE_BUILD], "note": _FALLBACK_NOTE}


def _frontend_test(root) -> dict:
    """`frontend_test` 的选路：纪律与 `backend_test` 同一条——缺前置拒跑，不把空跑报成一个绿。

    vitest 没有用例文件时自己会报错，但「补一个空 spec」就能骗过它；判据提前挡在起容器之前，
    并点名该往哪个目录补。这一档不连库（组件用例的接口一律 mock），所以保持 `--no-deps`。
    """
    from app.services.test_result_service import has_specs

    pkg = root / "frontend" / "package.json"
    if not pkg.is_file():
        raise _CheckError("frontend/package.json 不存在，无法跑前端测试")
    try:
        data = json.loads(pkg.read_text(encoding="utf-8"))
    except ValueError:
        data = {}
    if not (data.get("scripts") or {}).get("test"):
        raise _CheckError('frontend/package.json 没有 test 脚本：先加 vitest 与 '
                          '"test": "vitest run"（见应用契约的测试基建条款）')
    if not has_specs(root / "frontend" / "src"):
        raise _CheckError("frontend/src 下没有任何 *.spec.* / *.test.* 用例：vitest 会空跑报错。"
                          "先补一条真挂载、真断言的组件用例（样板见模板的 App.spec.js）")
    return {"service": "frontend", "argv": ["sh", "-c", _BE_VITEST]}


def _backend_check(root, stack: str) -> dict:
    if stack in ("vue3-springboot", "vue3-springboot-mobile"):
        if not (root / "backend" / "pom.xml").is_file():
            raise _CheckError("backend/pom.xml 不存在，无法编译 Java 后端")
        return {"service": "backend", "argv": ["mvn", "-B", "-DskipTests", "compile"]}
    if stack == "vue3-node":
        if not (root / "backend" / "tsconfig.json").is_file():
            raise _CheckError("backend/tsconfig.json 不存在，无法执行 TypeScript 类型检查")
        return {"service": "backend", "argv": ["sh", "-c", _BE_TS_CHECK]}
    if stack == "vue3-fastapi":
        if not (root / "backend" / "app").is_dir():
            raise _CheckError("backend/app 不存在，无法编译 Python 后端")
        return {"service": "backend", "argv": ["python", "-m", "compileall", "-q", "app"]}
    raise _CheckError(f"该技术栈没有后端编译预设：{stack}")


def _backend_test(root, stack: str) -> dict:
    """`backend_test` 的选路：命令由平台按栈定死，前置条件不满足就**拒跑而不是空跑**。

    判据刻意包含「有没有用例」：surefire 在用例数为 0 时是 BUILD SUCCESS，pytest 没有用例是
    退出码 5，`npm test` 没有测试文件是 vitest 直接报错——三者里最阴的是 Java 那一个，
    它会把「什么都没测」报成一个绿。宁可在这里停下并告诉模型去补，也不让一个空跑进结果。
    """
    if stack in ("vue3-springboot", "vue3-springboot-mobile"):
        if not (root / "backend" / "pom.xml").is_file():
            raise _CheckError("backend/pom.xml 不存在，无法跑 Java 后端测试")
        if not any((root / "backend" / "src" / "test").rglob("*.java")):
            raise _CheckError("backend/src/test 下没有任何用例：mvn test 会空跑成一个绿。"
                              "先补一个能断言真实行为的用例（纯单测即可，不必起 Spring 上下文）")
        return {"service": "backend", "argv": ["mvn", "-B", "test"],
                "with_deps": True, "timeout": TEST_TIMEOUT}
    if stack == "vue3-node":
        pkg = root / "backend" / "package.json"
        if not pkg.is_file():
            raise _CheckError("backend/package.json 不存在，无法跑后端测试")
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
        except ValueError:
            data = {}
        if not (data.get("scripts") or {}).get("test"):
            raise _CheckError('backend/package.json 没有 test 脚本：先加 vitest 与 '
                              '"test": "vitest run"（见应用契约的测试基建条款）')
        return {"service": "backend", "argv": ["sh", "-c", _BE_VITEST],
                "with_deps": True, "timeout": TEST_TIMEOUT}
    if stack == "vue3-fastapi":
        if not (root / "backend" / "app").is_dir():
            raise _CheckError("backend/app 不存在，无法跑 Python 后端测试")
        if not (root / "backend" / "requirements-dev.txt").is_file():
            raise _CheckError("backend/requirements-dev.txt 不存在：测试依赖（pytest 等）"
                              "与运行期依赖分开装（见应用契约的测试基建条款）")
        if not list((root / "backend").rglob("test_*.py")):
            raise _CheckError("backend 下没有 test_*.py：pytest 会以退出码 5 空跑。"
                              "先补一个能观测真实行为的用例")
        return {"service": "backend", "argv": ["sh", "-c", _BE_PYTEST],
                "with_deps": True, "timeout": TEST_TIMEOUT,
                "note": "pytest 退出码 5 = 没发现用例；1 = 有用例失败，按输出里的 file:line 修"}
    raise _CheckError(f"该技术栈没有后端测试预设：{stack}")


def _build(preset: str, root, stack: str) -> dict:
    if preset == "frontend_typecheck":
        return _frontend_check(root)
    if preset == "frontend_test":
        return _frontend_test(root)
    if preset == "backend_test":
        return _backend_test(root, stack)
    return _backend_check(root, stack)


async def run_check_tool(ctx, name: str, args: dict, *, confirmed: bool = False) -> dict:
    """统一入口（registry 的 handler_ref 指向这里）；所有失败都作为正常结果返回。"""
    from app.agent.db_tools import _safe_error
    from app.deploy import engine
    from app.agent.diag_tools import _app_of

    args = args if isinstance(args, dict) else {}
    preset = args.get("preset")
    if preset not in PRESETS:
        return {"ok": False,
                "error": f"preset 只接受 {' / '.join(PRESETS)}，收到 {preset!r}；"
                         "检查项由平台写死，不能传命令或参数"}
    try:
        app = await _app_of(ctx)
        if app is None:
            return {"ok": False, "error": "应用已被删除或不可用"}
        root = await engine._app_root(ctx.session_factory, app)
        stack = app.get("stack") or "vue3-fastapi"
        compose = root / "deploy" / "dev-compose.yml"
        if not compose.is_file():
            return {"ok": False,
                    "error": "deploy/ 还没渲染：请先启动一次预览，让平台生成 dev-compose 与依赖卷"}
        spec = _build(preset, root, stack)
        await engine.preflight_docker()
        t0 = time.monotonic()
        # --no-deps 只留给「不需要别的服务就能判」的档位（编译 / 类型检查）。测试档要真的连得上库：
        # 去掉它之后 compose run 会按 depends_on 先把 migrate 跑到 service_completed_successfully
        # （重放结构轨 + 数据轨）再起一次性容器，凭据走渲染进 compose 的那份 environment。
        argv = ["compose", "-f", str(compose), "run", "--rm"]
        if not spec.get("with_deps"):
            argv.append("--no-deps")
        argv += ["-T", spec["service"], *spec["argv"]]
        code, log = await engine.docker(*argv, cwd=str(root),
                                        timeout=spec.get("timeout", RUN_TIMEOUT))
    except Exception as e:
        logger.exception("预设自检 %s 执行异常", preset)
        return {"ok": False, "error": _safe_error(e)}

    out = {"ok": True, "preset": preset, "stack": stack, "service": spec["service"],
           "passed": code == 0, "exit_code": code,
           "duration_seconds": round(time.monotonic() - t0, 1),
           "output": (log or "")[-OUTPUT_CHARS:]}
    if spec.get("note"):
        out["note"] = spec["note"]
    # 记账只给两个测试档，且只在**真跑过**时记：拒跑与平台故障落一条账，卡片就会为用户没发生过的
    # 运行亮徽章。写账本身是旁路（test_result_service 吞异常），不影响上面这份返回。
    from app.services import test_result_service as _ledger
    if preset in _ledger.TEST_PRESETS:
        await _ledger.record_result(ctx.session_factory, app_id=int(app["id"]), preset=preset,
                                    passed=out["passed"], exit_code=code,
                                    duration_seconds=out["duration_seconds"],
                                    fingerprint=_ledger.refresh_fingerprint(root),
                                    output_tail=out["output"])
    return out


def build_check_prompt() -> str:
    """`<app_checks>` 使用口径：与 run_check 同生同灭。"""
    return "\n".join([
        "\n\n<app_checks>",
        "run_check 在一次性容器里跑平台写死的检查项，只能选 preset、不能传命令：",
        "- frontend_typecheck：前端类型/编译检查（工程有 vue-tsc 就用它，否则降级为 vite build）；",
        "- backend_compile：后端编译（Python 走 compileall，TypeScript 走 tsc --noEmit，Java 走 mvn compile）。",
        "- backend_test：跑工程自己的后端测试（Python `python -m pytest -q`，TypeScript `npm test`，"
        "Java `mvn -B test`）。它**会先起 migrate 重放结构轨与数据轨**，所以测的是真实库上的真实行为；"
        "工程缺测试基建时这个 preset 直接拒跑并告诉你缺哪一样（requirements-dev.txt / test 脚本 / "
        "src/test 用例），不会把一个空跑报成绿。",
        "- frontend_test：跑工程自己的前端用例（`npm test`，vitest + happy-dom），不连库——"
        "组件用例的接口一律 `vi.mock` 挡住。缺 test 脚本或 `frontend/src` 下没有 `*.spec.*` 用例时"
        "同样拒跑并点名补哪里。",
        "改完后端必须有至少一次可观测验证再收尾：优先 backend_test，工程确实没有测试基建时"
        "先补最小 runner 与一个用例，补不动才退到 backend_compile + 预览/日志。"
        "改过前端界面同理：优先 frontend_test，别只用预览页看一眼就算验过。"
        "冷启动几十秒到几分钟；按输出里的 file:line 自己修，不要反复跑同一个检查。"
        "结果只作参考，不是发布闸门。",
        "</app_checks>",
    ])
