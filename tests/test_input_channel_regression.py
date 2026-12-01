"""输入件通道回归矩阵（规格 2026-12-01 US-30）：两个沙箱工具统一过同一张拒绝面。

独立成文件是刻意的：矩阵是通道的验收不变式，散在各工具测试里会随工具演化漏改。
"""
import struct

import pytest

from app.agent import python_tools, registry
from app.agent.tools import ToolContext, ToolError, execute_tool
from app.deploy import engine
from app.services import browser_shot_service as shots


class Recorder:
    def __init__(self):
        self.sent = []

    async def __call__(self, ev):
        self.sent.append(ev)


class DockerSpy:
    def __init__(self):
        self.calls = []

    async def __call__(self, *args, **kwargs):
        self.calls.append(args)
        return 0, ""


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path / "data"))

    async def preflight():
        return None

    monkeypatch.setattr(engine, "preflight_docker", preflight)
    spy = DockerSpy()
    monkeypatch.setattr(engine, "docker", spy)
    png = (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 2, 2) + b"\x00" * 12)
    saved = shots.save(1, png)
    return spy, f"shot:{saved['filename']}", png


def ctx_of(tmp_path):
    return ToolContext(root=tmp_path, session_id=1, session_factory=None, send=Recorder())


@pytest.mark.parametrize("tool", ["run_python", "run_shell"])
async def test_rejection_matrix(env, tmp_path, tool):
    """US-17/30：非法引用与非法目标在两个工具上一律启动前拒，容器不起。"""
    spy, ref, _ = env
    bad_inputs = [
        [{"ref": "shot:/etc/passwd.png"}],
        [{"ref": "shot:../escape.png"}],
        [{"ref": "http://8.8.8.8/x.png"}],
        [{"ref": "bogus:1"}],
        [{"ref": ref, "content": "aGVsbG8="}],          # 内联字节不得成为通道
        [{"ref": ref, "path": "/abs.png"}],
        [{"ref": ref, "path": "../up.png"}],
        [{"ref": ref, "path": "a//b.png"}],
        [{"ref": ref, "path": "..\\up.png"}],
        [{"ref": ref}, {"ref": ref}],                    # 缺省目标同名 → 重复
    ]
    for bad in bad_inputs:
        with pytest.raises(ToolError):
            await execute_tool(ctx_of(tmp_path), tool, {**tool_args(tool), "inputs": bad})
    assert spy.calls == []


def tool_args(tool):
    return {"code": "print(1)"} if tool == "run_python" else {"command": "ls"}


@pytest.mark.parametrize("tool", ["run_python", "run_shell"])
async def test_argv_invariant_with_inputs(env, tmp_path, tool):
    """US-16/30：输入件不改变 argv（两个工具同一断言）。"""
    spy, ref, _ = env
    ctx = ctx_of(tmp_path)
    await execute_tool(ctx, tool, tool_args(tool))
    await execute_tool(ctx, tool, {**tool_args(tool), "inputs": [{"ref": ref}]})
    assert spy.calls[0] == spy.calls[1]


async def test_materialization_audit_log_has_no_content(env, tmp_path, caplog):
    """US-29：物化留痕（会话/条数/字节），不记内容。"""
    import logging

    spy, ref, png = env
    with caplog.at_level(logging.INFO, logger="app.agent.python_tools"):
        r = await execute_tool(ctx_of(tmp_path), "run_python",
                               {"code": "print(1)", "inputs": [{"ref": ref}]})
    assert r["ok"] is True
    text = caplog.text
    assert "输入件" in text and "session=1" in text
    assert png.hex() not in text and "bytes=" in text


def test_registry_declares_input_output_artifact_types():
    """US-28：沙箱两工具声明吃 shot/upload、产 artifact；import_artifact 吃 artifact。"""
    assert registry.spec_of("run_python").input_artifacts == ("shot", "upload")
    assert registry.spec_of("run_shell").input_artifacts == ("shot", "upload")
    assert registry.spec_of("run_python").output_artifacts == ("artifact",)
    assert registry.spec_of("import_artifact").input_artifacts == ("artifact",)
    assert registry.spec_of("read_file").input_artifacts == ()
