"""Week 3 预设自检：run_check 只能选平台写死的 preset（ADR-0046）。

三条不变式钉在这里：
- 模型给不出命令/参数/路径——未知 preset 直接拒，且**一个容器都不起**；
- 命令由平台按 stack/工程事实选（vue-tsc 有就用，没有就降级为 vite build 并如实说明）；
- 结果只报告：检查未通过是 `ok=True, passed=False`，只有平台侧故障才是 `ok=False`。
"""
import pytest

from app.agent.tools import ToolContext, execute_tool
from app.deploy import engine

APP = {"id": 7, "slug": "demo", "stack": "vue3-fastapi", "current_version": "b1"}


class Recorder:
    def __init__(self):
        self.sent = []

    async def __call__(self, ev):
        self.sent.append(ev)


def make_ctx(tmp_path):
    return ToolContext(root=tmp_path, session_id=1, session_factory=None, send=Recorder())


@pytest.fixture
def wired(monkeypatch, tmp_path):
    async def fake_fetch_app(ctx):
        return dict(APP)

    async def fake_root(sf, app):
        return tmp_path

    async def fake_preflight():
        return None

    monkeypatch.setattr("app.agent.preview_tools.fetch_app", fake_fetch_app)
    monkeypatch.setattr(engine, "_app_root", fake_root)
    monkeypatch.setattr(engine, "preflight_docker", fake_preflight)
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "dev-compose.yml").write_text("services: {}", encoding="utf-8")
    return tmp_path


class DockerSpy:
    def __init__(self, code=0, log="ok"):
        self.calls = []
        self.code, self.log = code, log

    async def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.code, self.log


def _frontend(root, scripts=None, dev_deps=None):
    import json
    (root / "frontend").mkdir(exist_ok=True)
    (root / "frontend" / "package.json").write_text(json.dumps({
        "scripts": scripts or {"dev": "vite", "build": "vite build"},
        "devDependencies": dev_deps or {},
    }), encoding="utf-8")


def _backend(root, kind="py"):
    if kind == "py":
        (root / "backend" / "app").mkdir(parents=True, exist_ok=True)
    elif kind == "node":
        (root / "backend" / "src").mkdir(parents=True, exist_ok=True)
        (root / "backend" / "tsconfig.json").write_text('{"compilerOptions": {}}', encoding="utf-8")
    else:
        (root / "backend").mkdir(exist_ok=True)
        (root / "backend" / "pom.xml").write_text("<project/>", encoding="utf-8")


def _run_args(spy):
    (args, kwargs), = spy.calls
    return list(args), kwargs


@pytest.mark.asyncio
async def test_frontend_typecheck_uses_vue_tsc_when_present(wired, monkeypatch):
    _frontend(wired, dev_deps={"vue-tsc": "^2.0.0"})
    spy = DockerSpy(0, "no errors")
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "frontend_typecheck"})
    assert r["ok"] is True and r["passed"] is True and r["exit_code"] == 0
    args, kwargs = _run_args(spy)
    assert tuple(args[:4]) == ("compose", "-f", str(wired / "deploy" / "dev-compose.yml"), "run")
    assert "--rm" in args and "--no-deps" in args and "frontend" in args
    joined = " ".join(args)
    assert "vue-tsc --noEmit" in joined and "vite build" not in joined
    assert kwargs["cwd"] == str(wired)


@pytest.mark.asyncio
async def test_frontend_typecheck_falls_back_to_build_and_says_so(wired, monkeypatch):
    _frontend(wired)
    spy = DockerSpy(1, "src/App.vue:3:5 error TS2304: Cannot find name 'foo'")
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "frontend_typecheck"})
    args, _ = _run_args(spy)
    assert "vite build" in " ".join(args) and "--outDir /tmp/" in " ".join(args)
    assert r["ok"] is True and r["passed"] is False and r["exit_code"] == 1
    assert "TS2304" in r["output"] and "降级" in r["note"]


@pytest.mark.asyncio
async def test_backend_compile_fastapi_uses_compileall(wired, monkeypatch):
    _backend(wired)
    spy = DockerSpy(0, "")
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_compile"})
    args, _ = _run_args(spy)
    assert "backend" in args and "compileall" in " ".join(args)
    assert r["passed"] is True


@pytest.mark.asyncio
async def test_backend_compile_springboot_uses_mvn_compile(wired, monkeypatch):
    async def sb_app(ctx):
        return {**APP, "stack": "vue3-springboot-mobile"}

    monkeypatch.setattr("app.agent.preview_tools.fetch_app", sb_app)
    _backend(wired, "maven")
    spy = DockerSpy(1, "[ERROR] cannot find symbol")
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_compile"})
    joined = " ".join(_run_args(spy)[0])
    assert "mvn" in joined and "compile" in joined and "-DskipTests" in joined
    assert r["passed"] is False and "cannot find symbol" in r["output"]


@pytest.mark.asyncio
async def test_backend_compile_node_uses_tsc_not_python(wired, monkeypatch):
    """Node 小栈的后端是 TypeScript：自检 = 装依赖 + `npx tsc --noEmit`，与工程自己的 typecheck 脚本同口径。

    这是一家三口的错账（ADR-0046 落地时 vue3-node 还没交付，却被归进 Python 分支）：容器基座是
    node:20-alpine，里面既没有 python、也没有 backend/app，模型每跑一次自检都收到「backend/app
    不存在」，白烧一轮对话。所以这里同时钉反向半边：命令串里不许再出现 python/compileall。
    """
    async def node_app(ctx):
        return {**APP, "stack": "vue3-node"}

    monkeypatch.setattr("app.agent.preview_tools.fetch_app", node_app)
    _backend(wired, "node")
    spy = DockerSpy(2, "src/index.ts:7:18 - error TS2304: Cannot find name 'foo'")
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_compile"})
    args, _ = _run_args(spy)
    joined = " ".join(args)
    assert "backend" in args                                    # 跑在 backend 服务自己的基座里
    assert "tsc --noEmit" in joined and "npm install" in joined
    assert "python" not in joined and "compileall" not in joined
    assert r["ok"] is True and r["passed"] is False and "TS2304" in r["output"]


@pytest.mark.asyncio
async def test_backend_compile_node_without_tsconfig_is_not_runnable(wired, monkeypatch):
    """没有 tsconfig.json 就无从检查：报「无法执行」（ok=False），不起容器、不假装通过。

    判据用 tsconfig 而不是 src/index.ts：应用可以把源码放进子目录、改 rootDir，但 `npx tsc --noEmit`
    没有配置就是全盘扫描 + 默认 compilerOptions，结果必然与工程真实构建口径不一致。
    """
    async def node_app(ctx):
        return {**APP, "stack": "vue3-node"}

    monkeypatch.setattr("app.agent.preview_tools.fetch_app", node_app)
    _backend(wired, "node")
    (wired / "backend" / "tsconfig.json").unlink()
    spy = DockerSpy()
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_compile"})
    assert r["ok"] is False and "tsconfig" in r["error"]
    assert spy.calls == []


def test_check_prompt_names_every_backend_runtime():
    """提示词里的后端运行时清单与 _backend_check 的分支同源：漏写一个，模型就以为这项检查不存在。"""
    from app.agent import check_tools
    text = check_tools.build_check_prompt()
    for kw in ("compileall", "tsc --noEmit", "mvn compile"):
        assert kw in text, kw


@pytest.mark.asyncio
async def test_unknown_preset_is_rejected_without_running_anything(wired, monkeypatch):
    spy = DockerSpy()
    monkeypatch.setattr(engine, "docker", spy)
    for bogus in ("rm -rf /", "frontend_typecheck --fix", "", None):
        r = await execute_tool(make_ctx(wired), "run_check", {"preset": bogus})
        assert r["ok"] is False and "preset" in r["error"]
    assert spy.calls == []


@pytest.mark.asyncio
async def test_missing_compose_file_tells_user_to_start_preview(wired, monkeypatch):
    (wired / "deploy" / "dev-compose.yml").unlink()
    spy = DockerSpy()
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_compile"})
    assert r["ok"] is False and "预览" in r["error"]
    assert spy.calls == []


@pytest.mark.asyncio
async def test_docker_unavailable_is_an_error_result(wired, monkeypatch):
    from app.deploy.errors import DeployError

    async def down():
        raise DeployError("docker 不可用", status=503)

    _backend(wired)
    monkeypatch.setattr(engine, "preflight_docker", down)
    spy = DockerSpy()
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_compile"})
    assert r["ok"] is False and "docker" in r["error"]
    assert spy.calls == []


@pytest.mark.asyncio
async def test_timeout_is_reported_as_error_not_as_failed_check(wired, monkeypatch):
    from app.deploy.errors import DeployError

    async def slow(*args, **kwargs):
        raise DeployError("docker compose run… 超时（900s）", status=504)

    _backend(wired)
    monkeypatch.setattr(engine, "docker", slow)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_compile"})
    assert r["ok"] is False and "超时" in r["error"]


# ---- backend_test（2026-12-24）：把「行为」接进验收面 ----
# 这一档存在的理由就是旧形状只能证明「编译过」：mvn -DskipTests、python -m compileall、
# tsc --noEmit 三者都看不见一条断言。于是测试档最容易自暴自弃的地方——空跑成一个绿——
# 全部钉在下面，宁可拒跑并给出缺哪一样，也不回一个 passed=True。

def _py_project(root, *, dev=True, cases=True):
    _backend(root)
    if dev:
        (root / "backend" / "requirements-dev.txt").write_text("pytest\n", encoding="utf-8")
    if cases:
        (root / "backend" / "tests").mkdir(exist_ok=True)
        (root / "backend" / "tests" / "test_notes_api.py").write_text(
            "def test_ok():\n    assert True\n", encoding="utf-8")


def _sb_project(root, *, cases=True):
    _backend(root, "maven")
    if cases:
        d = root / "backend" / "src" / "test" / "java" / "com" / "zerocode" / "app"
        d.mkdir(parents=True, exist_ok=True)
        (d / "DemoTest.java").write_text("class DemoTest {}\n", encoding="utf-8")


def _node_project(root, *, script=True):
    import json
    _backend(root, "node")
    scripts = {"dev": "tsx watch src/index.ts", "build": "tsc", "typecheck": "tsc --noEmit"}
    if script:
        scripts["test"] = "vitest run"
    (root / "backend" / "package.json").write_text(json.dumps({"scripts": scripts}),
                                                   encoding="utf-8")


async def _use_stack(monkeypatch, stack):
    async def app_ctx(ctx):
        return {**APP, "stack": stack}

    monkeypatch.setattr("app.agent.preview_tools.fetch_app", app_ctx)


@pytest.mark.asyncio
async def test_backend_test_fastapi_runs_real_suite_with_migrated_db(wired, monkeypatch):
    """不带 --no-deps 是这一档的核心：compose run 会先把 migrate 跑到完成，测试面对的是真实建好表的库。"""
    from app.agent.check_tools import RUN_TIMEOUT, TEST_TIMEOUT

    _py_project(wired)
    spy = DockerSpy(0, "4 passed in 1.20s")
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_test"})
    args, kwargs = _run_args(spy)
    joined = " ".join(args)
    assert "--rm" in args and "--no-deps" not in args
    assert "backend" in args
    assert "requirements-dev.txt" in joined and "python -m pytest -q" in joined
    assert kwargs["timeout"] == TEST_TIMEOUT and kwargs["timeout"] > RUN_TIMEOUT
    assert r["ok"] is True and r["passed"] is True


@pytest.mark.asyncio
async def test_backend_test_keeps_no_deps_for_compile_and_typecheck(wired, monkeypatch):
    """反向钉：带依赖只属测试档。编译档一旦继承，每次自检都要空等一轮 migrate。"""
    _backend(wired)
    spy = DockerSpy(0, "")
    monkeypatch.setattr(engine, "docker", spy)
    await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_compile"})
    assert "--no-deps" in _run_args(spy)[0]


@pytest.mark.asyncio
async def test_backend_test_springboot_does_not_inherit_skip_tests(wired, monkeypatch):
    """mvn test 必须不带 -DskipTests：从 backend_compile 复制命令时最容易漏这一处。"""
    await _use_stack(monkeypatch, "vue3-springboot")
    _sb_project(wired)
    spy = DockerSpy(1, "[ERROR] Tests run: 3, Failures: 1")
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_test"})
    joined = " ".join(_run_args(spy)[0])
    assert "mvn -B test" in joined and "-DskipTests" not in joined
    assert r["ok"] is True and r["passed"] is False and "Failures: 1" in r["output"]


@pytest.mark.asyncio
async def test_backend_test_springboot_refuses_vacuous_surefire_run(wired, monkeypatch):
    """surefire 在零用例时是 BUILD SUCCESS——最阴的假绿，必须在起容器之前挡掉。"""
    await _use_stack(monkeypatch, "vue3-springboot")
    _sb_project(wired, cases=False)
    spy = DockerSpy(0, "BUILD SUCCESS")
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_test"})
    assert r["ok"] is False and "src/test" in r["error"]
    assert spy.calls == []                       # 一个容器都不该起


@pytest.mark.asyncio
async def test_backend_test_fastapi_without_dev_deps_says_what_to_add(wired, monkeypatch):
    _py_project(wired, dev=False)
    spy = DockerSpy()
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_test"})
    assert r["ok"] is False and "requirements-dev.txt" in r["error"]
    assert spy.calls == []


@pytest.mark.asyncio
async def test_backend_test_fastapi_without_cases_is_refused(wired, monkeypatch):
    _py_project(wired, cases=False)
    spy = DockerSpy()
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_test"})
    assert r["ok"] is False and "test_*.py" in r["error"]
    assert spy.calls == []


@pytest.mark.asyncio
async def test_backend_test_node_uses_the_projects_own_test_script(wired, monkeypatch):
    await _use_stack(monkeypatch, "vue3-node")
    _node_project(wired)
    spy = DockerSpy(0, "Test Files  3 passed")
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_test"})
    joined = " ".join(_run_args(spy)[0])
    assert "npm test" in joined and "vitest" not in joined.split("npm test")[1]
    assert r["passed"] is True


@pytest.mark.asyncio
async def test_backend_test_node_without_test_script_says_what_to_add(wired, monkeypatch):
    await _use_stack(monkeypatch, "vue3-node")
    _node_project(wired, script=False)
    spy = DockerSpy()
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_test"})
    assert r["ok"] is False and "test 脚本" in r["error"]
    assert spy.calls == []


@pytest.mark.asyncio
async def test_backend_test_is_not_offered_for_stacks_without_a_backend(wired, monkeypatch):
    """static 没有后端、imported 的命令平台无从写死：两者都拒跑，而不是猜一条命令。"""
    for stack in ("static", "imported"):
        await _use_stack(monkeypatch, stack)
        spy = DockerSpy()
        monkeypatch.setattr(engine, "docker", spy)
        r = await execute_tool(make_ctx(wired), "run_check", {"preset": "backend_test"})
        assert r["ok"] is False and stack in r["error"], stack
        assert spy.calls == []


def test_check_prompt_and_registry_stay_in_sync_with_presets():
    """三处同源：schema 枚举 / 运行时白名单 / 提示词。漏任何一处就是一扇假门或一道看不见的闸。"""
    from app.agent import check_tools, registry

    schema = registry.spec_of("run_check").schema["function"]["parameters"]
    assert schema["properties"]["preset"]["enum"] == list(check_tools.PRESETS)
    text = check_tools.build_check_prompt()
    for preset in check_tools.PRESETS:
        assert preset in text, preset


def test_check_prompt_now_carries_backend_test_runtimes():
    """测试档的三条运行时都要在提示里点名：只写「跑测试」模型不知道各栈补什么。"""
    from app.agent import check_tools

    text = check_tools.build_check_prompt()
    for kw in ("python -m pytest", "npm test", "mvn -B test", "requirements-dev.txt"):
        assert kw in text, kw



def test_templates_ship_what_backend_test_needs():
    """新铺的应用第一次跑 backend_test 就不该被拒：三栈的测试基建随模板一起交付。

    这条钉的是 preset 与模板之间的隐式契约——任何一侧被删，另一侧只会退化成「模型每次都被
    提示去补一个本来该有的东西」，全量里没人会红，所以必须在这里对账。
    """
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "app" / "templates"

    be = root / "vue3-fastapi" / "backend"
    dev = (be / "requirements-dev.txt").read_text(encoding="utf-8")
    assert "pytest" in dev and "httpx" in dev
    assert list((be / "tests").glob("test_*.py"))
    assert "asyncio_mode = auto" in (be / "pytest.ini").read_text(encoding="utf-8")

    nb = root / "vue3-node" / "backend"
    pkg = json.loads((nb / "package.json").read_text(encoding="utf-8"))
    assert pkg["scripts"]["test"] == "vitest run"     # run 才会在 CI 式一次性容器里退出
    assert pkg["devDependencies"]["vitest"].startswith("^2")   # node:20-alpine 装不了 vitest 5
    assert list((nb / "src").glob("*.test.ts"))

    sb = root / "vue3-springboot" / "backend"
    assert list((sb / "src" / "test").rglob("*Test.java"))
    assert "spring-boot-starter-test" in (sb / "pom.xml").read_text(encoding="utf-8")
    # 用例属自检档，不进 prod 构建：烘一次镜像不该等一轮测试
    assert "-DskipTests package" in (sb / "Dockerfile").read_text(encoding="utf-8")


# ---- frontend_test（2026-12-24，ADR-0098）：把「界面改动」也接进可观测验证面 ----
# 此前前端只有 vue-tsc / vite build，界面类改动的验收面实际只剩「打开预览页看渲染」。
# 这一档与 backend_test 同构：跑工程自己的用例、缺基建拒跑不空跑，但不连库（保持 --no-deps）。

def _fe_project(root, *, script=True, specs=True):
    scripts = {"dev": "vite", "build": "vite build"}
    if script:
        scripts["test"] = "vitest run"
    _frontend(root, scripts=scripts)
    if specs:
        d = root / "frontend" / "src"
        d.mkdir(parents=True, exist_ok=True)
        (d / "App.spec.js").write_text("it('ok', () => {})\n", encoding="utf-8")


@pytest.mark.asyncio
async def test_frontend_test_runs_the_projects_own_vitest(wired, monkeypatch):
    from app.agent.check_tools import RUN_TIMEOUT

    _fe_project(wired)
    spy = DockerSpy(0, "Test Files 1 passed")
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "frontend_test"})
    args, kwargs = _run_args(spy)
    joined = " ".join(args)
    assert "--rm" in args and "--no-deps" in args and "frontend" in args
    assert "npm test" in joined and "vitest run" not in joined   # 跑工程自己的 test 脚本，不替它挑命令
    assert kwargs["timeout"] == RUN_TIMEOUT
    assert r["ok"] is True and r["passed"] is True


@pytest.mark.asyncio
async def test_frontend_test_stays_off_the_database(wired, monkeypatch):
    """反向钉：前端档不带 with_deps。带上就要等 migrate 跑完，白烧几分钟换一个跟库无关的结论。"""
    from app.agent.check_tools import RUN_TIMEOUT, TEST_TIMEOUT

    _fe_project(wired)
    spy = DockerSpy(0, "")
    monkeypatch.setattr(engine, "docker", spy)
    await execute_tool(make_ctx(wired), "run_check", {"preset": "frontend_test"})
    args, kwargs = _run_args(spy)
    assert "--no-deps" in args and kwargs["timeout"] == RUN_TIMEOUT < TEST_TIMEOUT


@pytest.mark.asyncio
async def test_frontend_test_refuses_without_a_frontend_package(wired, monkeypatch):
    spy = DockerSpy(0, "")
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "frontend_test"})
    assert r["ok"] is False and "frontend/package.json" in r["error"]
    assert spy.calls == []


@pytest.mark.asyncio
async def test_frontend_test_refuses_without_a_test_script_and_says_what_to_add(wired, monkeypatch):
    _fe_project(wired, script=False)
    spy = DockerSpy(0, "")
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "frontend_test"})
    assert r["ok"] is False
    assert "vitest" in r["error"] and '"test": "vitest run"' in r["error"]
    assert spy.calls == []


@pytest.mark.asyncio
async def test_frontend_test_refuses_when_there_is_no_spec_file(wired, monkeypatch):
    """没有用例的 vitest run 会直接报错，但更阴的是「补一个空文件」蒙过去——判据点名目录。"""
    _fe_project(wired, specs=False)
    spy = DockerSpy(0, "")
    monkeypatch.setattr(engine, "docker", spy)
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "frontend_test"})
    assert r["ok"] is False and "frontend/src" in r["error"]
    assert spy.calls == []


@pytest.mark.asyncio
async def test_frontend_test_reports_a_red_suite_as_a_report(wired, monkeypatch):
    _fe_project(wired)
    monkeypatch.setattr(engine, "docker", DockerSpy(1, "src/App.spec.js:4:1 FAIL expected 1 to be 2"))
    r = await execute_tool(make_ctx(wired), "run_check", {"preset": "frontend_test"})
    assert r["ok"] is True and r["passed"] is False and r["exit_code"] == 1
    assert "App.spec.js" in r["output"]


@pytest.mark.asyncio
async def test_frontend_test_is_offered_for_every_web_stack(wired, monkeypatch):
    """5 个栈都有 frontend/ 服务：漏一个栈就是那条红线（模型被提示去跑一个不存在的档）。"""
    _fe_project(wired)
    spy = DockerSpy(0, "")
    monkeypatch.setattr(engine, "docker", spy)
    for stack in ("vue3-fastapi", "vue3-node", "vue3-springboot", "vue3-springboot-mobile", "static"):
        await _use_stack(monkeypatch, stack)
        r = await execute_tool(make_ctx(wired), "run_check", {"preset": "frontend_test"})
        assert r["ok"] is True and r["service"] == "frontend", stack
    assert len(spy.calls) == 5


def test_frontend_test_carries_in_the_description_and_prompt():
    from app.agent import check_tools, registry

    spec = registry.spec_of("run_check")
    assert "frontend_test" in spec.schema["function"]["description"]
    assert "frontend_test" in spec.schema["function"]["parameters"]["properties"]["preset"]["enum"]
    text = check_tools.build_check_prompt()
    assert "frontend_test" in text and "frontend/src" in text


def test_templates_ship_what_frontend_test_needs():
    """preset 与模板的隐式契约对账：任一栈的 `frontend/` 缺 test 脚本或样板用例，
    新建应用第一次跑 frontend_test 就被拒——全量里没人红，只有这条会。"""
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "app" / "templates"
    layers = {"vue3-fastapi": ("vue3-fastapi",), "vue3-node": ("vue3-node",),
              "vue3-springboot": ("vue3-springboot",), "vue3-springboot-mobile": ("vue3-springboot",),
              "static": ("static",)}
    for stack, dirs in layers.items():
        fe = None
        for d in dirs:
            cand = root / d / "frontend"
            if (cand / "package.json").is_file():
                fe = cand
        assert fe, stack
        pkg = json.loads(fe.joinpath("package.json").read_text(encoding="utf-8"))
        assert pkg["scripts"].get("test") == "vitest run", stack
        dev = pkg["devDependencies"]
        # 版本基线同一条理由：4 份 frontend Dockerfile 都是 node:20-alpine，vitest 5.x 要 Node 22+
        assert dev.get("vitest", "").startswith("^2"), (stack, dev.get("vitest"))
        assert dev.get("@vue/test-utils", "").startswith("^2"), (stack, dev.get("@vue/test-utils"))
        assert "happy-dom" in dev, (stack, sorted(dev))
        vite = fe / "vite.config.ts"
        assert vite.is_file() or (fe / "vite.config.js").is_file(), stack
        specs = list((fe / "src").rglob("*.spec.*"))
        assert specs, stack
        # 至少一条是「真挂载」的组件样板（纯逻辑单测不算：它证不了 happy-dom/@vue/test-utils 能跑）
        assert any("mount(" in p.read_text(encoding="utf-8") for p in specs), stack
