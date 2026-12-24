# tests/test_agent_git_tools.py
"""版本线的模型侧写工具（票 010）：只给语义、不给 argv；通道与确认档由注册表钉。"""
import subprocess
import pytest

from app.agent import registry
from app.agent.tools import ToolContext, ToolError, execute_tool
from app.services import workspace_git


class Recorder:
    def __init__(self):
        self.sent = []

    async def __call__(self, ev):
        self.sent.append(ev)


def _sh(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          encoding="utf-8", check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "a.py").write_text("# a1\n", encoding="utf-8", newline="")
    import asyncio
    asyncio.get_event_loop_policy()
    return tmp_path


def _ctx(root):
    return ToolContext(root=root, session_id=7, session_factory=None, send=Recorder())


@pytest.mark.asyncio
async def test_checkpoint_commits_current_state(repo):
    await workspace_git.ensure_repo(repo)
    (repo / "backend" / "b.py").write_text("# b1\n", encoding="utf-8", newline="")
    r = await execute_tool(_ctx(repo), "git_checkpoint", {"label": "大改之前"})
    assert r["ok"] is True and r["committed"] is True
    subject = _sh(repo, "log", "-1", "--format=%s")
    assert "模型存版" in subject and "大改之前" in subject
    assert "ZeroCode-Kind: model" in _sh(repo, "log", "-1", "--format=%b")


@pytest.mark.asyncio
async def test_checkpoint_with_nothing_changed_says_so(repo):
    await workspace_git.ensure_repo(repo)
    r = await execute_tool(_ctx(repo), "git_checkpoint", {})
    assert r["ok"] is True and r["committed"] is False and r["notice"]


@pytest.mark.asyncio
async def test_revert_restores_tree_and_appends_a_commit(repo):
    await workspace_git.ensure_repo(repo)
    first = _sh(repo, "rev-parse", "HEAD")
    (repo / "backend" / "a.py").write_text("# broken\n", encoding="utf-8", newline="")
    await execute_tool(_ctx(repo), "git_checkpoint", {"label": "改坏之前"})
    r = await execute_tool(_ctx(repo), "git_revert", {"sha": first[:7]})
    assert r["ok"] is True and r["committed"] is True and r["scope"] == "整仓"
    assert (repo / "backend" / "a.py").read_text(encoding="utf-8") == "# a1\n"
    assert "回滚" in _sh(repo, "log", "-1", "--format=%s")
    assert _sh(repo, "rev-list", "--count", "HEAD") == "3", "历史只长不短"


@pytest.mark.asyncio
async def test_revert_rejects_missing_and_unknown_sha(repo):
    await workspace_git.ensure_repo(repo)
    with pytest.raises(ToolError) as ei:
        await execute_tool(_ctx(repo), "git_revert", {})
    assert "sha" in str(ei.value)
    with pytest.raises(ToolError) as ei2:
        await execute_tool(_ctx(repo), "git_revert", {"sha": "deadbeef"})
    assert "提交不存在" in str(ei2.value)


@pytest.mark.asyncio
async def test_revert_refuses_escaping_path_and_protected_area(repo):
    (repo / "app.json").write_text('{"slug":"demo"}', encoding="utf-8", newline="")
    (repo / "deploy").mkdir()
    (repo / "deploy" / ".env").write_text("SECRET=1\n", encoding="utf-8", newline="")
    await workspace_git.ensure_repo(repo)
    sha = _sh(repo, "rev-parse", "HEAD")
    with pytest.raises(ToolError) as ei:
        await execute_tool(_ctx(repo), "git_revert", {"sha": sha, "path": "../outside.py"})
    assert "越界" in str(ei.value) or "outside" not in str(repo)
    with pytest.raises(ToolError) as ei2:
        await execute_tool(_ctx(repo), "git_revert", {"sha": sha, "path": "deploy/.env"})
    assert "平台管理" in str(ei2.value)


def test_git_write_tools_are_not_in_readonly_channels():
    """写侧不进子 run 白名单与 IM 问答名单（ADR-0091 / ADR-0097）。"""
    for name in ("git_checkpoint", "git_revert"):
        assert name not in registry.SUBRUN_TOOL_NAMES
        assert name not in registry.QA_TOOL_NAMES
        spec = registry.spec_of(name)
        assert spec is not None, name
        assert spec.confirm == registry.CONFIRM_WRITE, name
        assert spec.scope == registry.SCOPE_APP, name
        assert spec.clarify_gate is True, name
    assert "git_revert" not in {t["function"]["name"] for t in registry.build_subrun_tools(app=True)}
    assert "git_revert" not in {t["function"]["name"] for t in registry.build_qa_tools(app=True)}
