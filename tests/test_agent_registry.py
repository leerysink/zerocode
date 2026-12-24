"""工具注册表是 schema / 挂载 / 分派 / 前端口径的单一真值（2026-11-10）。

这些用例防的不是「今天内容对不对」，而是「将来加一个工具时有没有漏改某一处」：
- 后端 llm.py 的兼容别名必须由 registry 派生，不能各自留一份字面量；
- 前端 ChatMessages.vue 的工具名数组必须与 registry 分组同名同序；
- 每个会挂载的工具都必须有可解析的 handler，循环自处理的工具不能混进 handler 面。
"""
import re
from pathlib import Path

from app.agent import registry

ROOT = Path(__file__).resolve().parents[1]
BASE_NAMES = ["list_dir", "read_file", "search", "write_file", "edit_file",
              "delete_file", "move_file", "revert_change", "import_artifact",
              "ask_user", "todo_write", "memory_write",
              "web_fetch", "web_download", "web_open", "web_step", "web_close", "delegate",
              "run_python", "run_shell"]
# 循环自处理、没有 handler 的工具（delegate 的实现在执行器，与 ask_user 同列）
LOOP_OWNED = ("ask_user", "clarify_done", "delegate")
APP_NAMES = ["preview_status", "preview_logs", "preview_restart",
             "db_query", "db_write", "preview_page",
             "browser_open", "browser_step", "browser_close",
             "release_preflight", "db_schema", "sqlchange_status", "run_check",
             # 版本线写侧（ADR-0099）：语义化工具，只挂应用工作区
             "git_checkpoint", "git_revert"]


def test_sandbox_tools_are_exempt_from_clarify_gate():
    """ADR-0097：澄清门禁豁免只给沙箱执行面（run_python/run_shell），写盘工具一律仍受门禁。

    豁免位挂在注册表而非 loop 的 if 链：将来新增执行类工具要显式声明，漏声明即默认受门禁。
    """
    assert registry.spec_of("run_python").clarify_gate is False
    assert registry.spec_of("run_shell").clarify_gate is False
    # 写盘面必须留在触发集里——豁免面一旦扩大到这些工具，门禁就形同虚设
    for name in ("write_file", "edit_file", "delete_file", "move_file",
                 "revert_change", "import_artifact", "web_download",
                 "git_checkpoint", "git_revert"):
        assert registry.spec_of(name).clarify_gate is True, name
    # 豁免只免门禁，不免确认卡：确认档仍是 write
    for name in ("run_python", "run_shell"):
        assert registry.spec_of(name).confirm == registry.CONFIRM_WRITE, name


def _names(app=False, clarify=False):
    return [t["function"]["name"] for t in registry.build_tools(app=app, clarify=clarify)]


def _js_list(const_name: str) -> list[str]:
    text = (ROOT / "frontend/src/components/ChatMessages.vue").read_text(encoding="utf-8")
    m = re.search(rf"const {const_name} = \[(.*?)\]", text, re.S)
    assert m, f"前端缺少工具名单常量 {const_name}"
    return re.findall(r"'([^']+)'", m.group(1))


def test_specs_have_unique_names_and_matching_schemas():
    names = [s.name for s in registry.SPECS]
    assert len(names) == len(set(names))
    for spec in registry.SPECS:
        assert spec.schema["type"] == "function"
        assert spec.schema["function"]["name"] == spec.name


def test_base_scope_keeps_the_existing_order():
    assert _names() == BASE_NAMES


def test_app_scope_mounts_exactly_the_app_tools():
    assert _names(app=True) == BASE_NAMES + APP_NAMES


def test_clarify_scope_mounts_only_clarify_done():
    assert _names(clarify=True) == BASE_NAMES + ["clarify_done"]


def test_app_and_clarify_mount_in_a_stable_order():
    assert _names(app=True, clarify=True) == BASE_NAMES + APP_NAMES + ["clarify_done"]


def test_confirm_policy_is_registry_metadata():
    assert registry.spec_of("write_file").confirm == "write"
    assert registry.spec_of("edit_file").confirm == "write"
    assert registry.spec_of("web_download").confirm == "write"
    assert registry.spec_of("run_python").confirm == "write"
    assert registry.spec_of("run_shell").confirm == "write"
    assert registry.spec_of("db_write").confirm == "always"
    assert registry.spec_of("preview_restart").confirm == "preview_restart"
    assert registry.spec_of("read_file").confirm == "none"


def test_web_download_is_a_write_not_in_subrun_readonly_face():
    assert "web_download" not in registry.SUBRUN_TOOL_NAMES
    assert "web_fetch" in registry.SUBRUN_TOOL_NAMES


def test_run_python_is_execution_not_in_subrun_readonly_face():
    assert "run_python" not in registry.SUBRUN_TOOL_NAMES
    assert "run_shell" not in registry.SUBRUN_TOOL_NAMES


def test_every_executable_tool_resolves_a_handler():
    for spec in registry.SPECS:
        if spec.name in LOOP_OWNED:
            assert spec.handler_ref is None
            continue
        assert callable(registry.resolve_handler(spec)), spec.name


def test_loop_owned_tools_are_not_in_the_handler_face():
    for name in LOOP_OWNED:
        assert registry.spec_of(name).handler_ref is None


def test_llm_aliases_are_derived_from_the_registry():
    from app.agent import llm

    assert llm.TOOLS == registry.schemas(scope=registry.SCOPE_ALWAYS)
    assert tuple(llm.PREVIEW_TOOL_NAMES) == registry.names("preview")
    assert tuple(llm.DB_TOOL_NAMES) == registry.names("db")
    assert tuple(llm.BROWSER_TOOL_NAMES) == registry.names("browser")
    assert tuple(llm.BROWSER_SESSION_TOOL_NAMES) == registry.names("browser_session")
    assert tuple(llm.WEB_TOOL_NAMES) == registry.names("web")
    assert tuple(llm.WEB_SESSION_TOOL_NAMES) == registry.names("web_session")
    assert tuple(llm.PYTHON_TOOL_NAMES) == registry.names("python")
    assert llm.CLARIFY_TOOL_NAMES == registry.names("clarify")
    assert tuple(t["function"]["name"] for t in llm.PREVIEW_TOOLS) == registry.names("preview")
    assert tuple(t["function"]["name"] for t in llm.DB_TOOLS) == registry.names("db")
    assert tuple(t["function"]["name"] for t in llm.BROWSER_TOOLS) == registry.names("browser")
    assert tuple(t["function"]["name"] for t in llm.BROWSER_SESSION_TOOLS) == registry.names("browser_session")
    assert tuple(t["function"]["name"] for t in llm.CLARIFY_TOOLS) == registry.names("clarify")
    assert tuple(t["function"]["name"] for t in llm.PYTHON_TOOLS) == registry.names("python")


def test_browser_session_names_stay_the_same_object():
    """browser_session_tools 的位次名单读的是注册表派生的两份元组；复制一份字面量会静默漂移。"""
    from app.agent import browser_session_tools as bst
    from app.agent import llm

    assert bst.SESSION_TOOL_NAMES == (tuple(llm.BROWSER_SESSION_TOOL_NAMES)
                                      + tuple(llm.WEB_SESSION_TOOL_NAMES))


def test_frontend_tool_name_lists_match_registry_groups():
    assert _js_list("PREVIEW_TOOL_NAMES") == list(registry.names("preview"))
    assert _js_list("PAGE_TOOL_NAMES") == list(registry.names("browser"))
    assert _js_list("BROWSER_SESSION_TOOL_NAMES") == list(registry.names("browser_session"))
    assert _js_list("WEB_SESSION_TOOL_NAMES") == list(registry.names("web_session"))
    assert _js_list("WEB_FETCH_TOOL_NAMES") == list(registry.names("web"))
    assert _js_list("PYTHON_TOOL_NAMES") == list(registry.names("python"))


def test_sandbox_inputs_schema_limits_and_prompt():
    """US-22/24/26：inputs 上限进 schema；提示词教模型引用来源与物化落点；分组配置零漂移。"""
    from app.agent import python_tools, registry

    for name in ("run_python", "run_shell"):
        spec = registry.spec_of(name)
        props = spec.schema["function"]["parameters"]["properties"]
        assert props["inputs"]["maxItems"] == 10
        assert props["inputs"]["items"]["properties"]["path"]["maxLength"] == 256
        assert spec.scope == registry.SCOPE_ALWAYS and spec.confirm == registry.CONFIRM_WRITE
        assert spec.pass_confirmed is True
    prompt = python_tools.build_python_prompt()
    assert "inputs" in prompt and "/scratch/inputs/" in prompt
    assert "shot:" in prompt and "upload:" in prompt
