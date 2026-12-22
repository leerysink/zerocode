"""IM 问答离线执行器与问答专属名单（规格 2026-12-22-im-qa-offline-executor，票 001/002；ADR-0094）。"""
import pytest

from app.agent import prompts, registry
from app.agent.tools import ToolContext, execute_tool
from app.deploy import engine

EXPECTED_QA_TOOL_NAMES = ["list_dir", "read_file", "search", "web_fetch", "qa_run_python",
                          "preview_status", "preview_logs", "db_query", "preview_page",
                          "release_preflight", "db_schema"]
FORBIDDEN_TOOLS = ["write_file", "edit_file", "delete_file", "move_file", "revert_change",
                   "import_artifact", "web_download", "run_python", "run_shell", "db_write",
                   "preview_restart", "ask_user", "todo_write", "memory_write",
                   "clarify_done", "delegate", "web_open", "web_step", "web_close",
                   "browser_open", "browser_step", "browser_close"]


class Recorder:
    def __init__(self):
        self.sent = []

    async def __call__(self, ev):
        self.sent.append(ev)


def make_ctx(tmp_path, **kw):
    return ToolContext(root=tmp_path, session_id=1, session_factory=None, send=Recorder(), **kw)


class DockerSpy:
    def __init__(self, code=0, log=""):
        self.calls = []
        self.code, self.log = code, log

    async def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.code, self.log


@pytest.fixture
def preflight_ok(monkeypatch):
    async def fake_preflight():
        return None

    monkeypatch.setattr(engine, "preflight_docker", fake_preflight)


def _names(tools):
    return [t["function"]["name"] for t in tools]


def test_qa_tool_list_is_dedicated_and_subrun_unchanged():
    tools = registry.build_qa_tools(app=True)
    assert _names(tools) == EXPECTED_QA_TOOL_NAMES
    assert all(n not in _names(tools) for n in FORBIDDEN_TOOLS)
    # 非应用工作区：应用级工具不挂，基础只读三件 + web_fetch + 离线执行器仍在
    assert _names(registry.build_qa_tools(app=False)) == [
        "list_dir", "read_file", "search", "web_fetch", "qa_run_python"]
    # 子 run / delegate 名单零变化（变异塞入其中之一必红）
    assert "preview_logs" not in registry.SUBRUN_TOOL_NAMES
    assert "qa_run_python" not in registry.SUBRUN_TOOL_NAMES
    sub = _names(registry.build_subrun_tools(app=True))
    assert "preview_logs" not in sub and "qa_run_python" not in sub
    assert set(sub) == set(registry.SUBRUN_TOOL_NAMES)


def test_qa_executor_not_mounted_in_main_run_and_not_in_python_group():
    spec = registry.spec_of("qa_run_python")
    assert spec is not None
    assert spec.confirm == registry.CONFIRM_NONE
    assert spec.scope not in (registry.SCOPE_ALWAYS, registry.SCOPE_APP, registry.SCOPE_CLARIFY)
    for tools in (registry.build_tools(), registry.build_tools(app=True, clarify=True)):
        assert "qa_run_python" not in _names(tools)
    assert registry.names("python") == ("run_python", "run_shell")
    assert "preview_logs" in registry.names("preview")


async def test_qa_run_python_argv_is_offline_and_fenced(preflight_ok, monkeypatch, tmp_path):
    spy = DockerSpy(0, "")
    monkeypatch.setattr(engine, "docker", spy)
    ctx = make_ctx(tmp_path, run_state={})
    r = await execute_tool(ctx, "qa_run_python", {"code": "print(1)"})
    assert r["ok"] is True and r["exit_code"] == 0
    (args, kwargs), = spy.calls
    assert args[0] == "run" and "--rm" in args
    i = args.index("--network")
    assert args[i + 1] == "none"
    assert not any("container:" in str(a) for a in args)        # 不共享 egress router netns
    assert f"{tmp_path}:/workspace:ro" in args
    assert "--user" in args and "1000:1000" in args
    assert any(str(a).endswith(":/scratch") for a in args)
    assert kwargs.get("timeout") == 60


async def test_qa_run_python_budget_five_calls_per_run(preflight_ok, monkeypatch, tmp_path):
    spy = DockerSpy(0, "")
    monkeypatch.setattr(engine, "docker", spy)
    ctx = make_ctx(tmp_path, run_state={})
    for _ in range(5):
        r = await execute_tool(ctx, "qa_run_python", {"code": "print(1)"})
        assert r["ok"] is True
    r6 = await execute_tool(ctx, "qa_run_python", {"code": "print(1)"})
    assert r6["ok"] is False and "5" in r6["error"]
    assert len(spy.calls) == 5                                   # 第 6 次不起容器
    # 新 run（新 run_state）预算重置
    ctx2 = make_ctx(tmp_path, run_state={})
    r_new = await execute_tool(ctx2, "qa_run_python", {"code": "print(2)"})
    assert r_new["ok"] is True and len(spy.calls) == 6


async def test_qa_run_python_empty_code_rejected_without_container(preflight_ok, monkeypatch, tmp_path):
    spy = DockerSpy()
    monkeypatch.setattr(engine, "docker", spy)
    ctx = make_ctx(tmp_path, run_state={})
    r = await execute_tool(ctx, "qa_run_python", {})
    assert r["ok"] is False and "code" in r["error"]
    assert spy.calls == []


async def test_qa_run_python_scratch_cap_post_run(preflight_ok, monkeypatch, tmp_path):
    import app.agent.python_tools as pt
    monkeypatch.setattr(pt, "QA_SCRATCH_BYTES_CAP", 10)
    spy = DockerSpy(0, "")
    monkeypatch.setattr(engine, "docker", spy)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "big.txt").write_bytes(b"x" * 100)
    ctx = make_ctx(tmp_path, run_state={pt.SCRATCH_KEY: str(scratch)})
    r = await execute_tool(ctx, "qa_run_python", {"code": "print(1)"})
    assert r["ok"] is False and "超出 scratch 配额" in r["error"]
    assert not scratch.exists()                                  # 超限丢弃并清理


async def test_qa_run_python_inputs_over_cap_rejected_before_start(preflight_ok, monkeypatch, tmp_path):
    import app.agent.python_tools as pt
    from app.agent.tools import ToolError
    monkeypatch.setattr(pt, "QA_SCRATCH_BYTES_CAP", 10)
    spy = DockerSpy()
    monkeypatch.setattr(engine, "docker", spy)
    ctx = make_ctx(tmp_path, run_state={})
    with pytest.raises(ToolError):
        await pt._run_sandbox(ctx, ["python", "-c", "print(1)"], [],
                              [("a.txt", b"x" * 100)], qa=True)
    assert spy.calls == []


async def test_qa_run_python_missing_image_readable_error(preflight_ok, monkeypatch, tmp_path):
    spy = DockerSpy(125, "Unable to find image zerocode-sandbox:dev locally")
    monkeypatch.setattr(engine, "docker", spy)
    ctx = make_ctx(tmp_path, run_state={})
    r = await execute_tool(ctx, "qa_run_python", {"code": "print(1)"})
    assert r["ok"] is False and "未构建" in r["error"]


def test_qa_prompt_names_offline_executor_reach_and_escalation():
    text = prompts.build_qa_prompt()
    assert "qa_run_python" in text
    assert "离线" in text and "pip install" in text
    assert "preview_logs" in text and "dev" in text and "prod" in text
    assert "upload:" in text and "inputs" in text
    assert "owner" in text


def test_qa_constants_pinned():
    from app.agent import python_tools as pt
    assert pt.QA_RUN_TIMEOUT == 60
    assert pt.QA_RUN_MAX_CALLS == 5
    assert pt.QA_SCRATCH_BYTES_CAP == 32 * 1024 * 1024
