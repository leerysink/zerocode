"""数据引用解析（规格 2026-12-01-cross-tool-data-flow）：引用只定位，授权按会话归属。

接缝：artifact_service.resolve(ctx, ref) —— 类型白名单 + 会话归属 + 单件上限 + 读字节。
"""
import struct

import pytest

from app.agent.tools import ToolContext
from app.services import artifact_service, browser_shot_service as shots


class Recorder:
    def __init__(self):
        self.sent = []

    async def __call__(self, ev):
        self.sent.append(ev)


def make_ctx(tmp_path, session_id=1):
    return ToolContext(root=tmp_path, session_id=session_id, session_factory=None, send=Recorder())


def png_bytes(w=2, h=2):
    return (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR"
            + struct.pack(">II", w, h) + b"\x08\x06\x00\x00\x00" + b"\x00" * 8)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    return tmp_path


async def test_shot_ref_resolves_to_bytes_of_own_session(data_dir, tmp_path):
    """示踪弹：本会话落盘的截图，用 shot:<文件名> 引用能取回逐字节一致的内容。"""
    saved = shots.save(1, png_bytes())
    out = await artifact_service.resolve(make_ctx(tmp_path), f"shot:{saved['filename']}")
    assert out["data"] == png_bytes()
    assert out["name"] == saved["filename"]


async def test_shot_ref_of_other_session_is_rejected_even_if_file_exists(data_dir, tmp_path):
    """引用不构成授权：别的会话的截图文件在磁盘上，也取不到（防 IDOR）。"""
    saved = shots.save(2, png_bytes())
    with pytest.raises(artifact_service.ArtifactError):
        await artifact_service.resolve(make_ctx(tmp_path, session_id=1), f"shot:{saved['filename']}")


async def test_malformed_refs_are_rejected(data_dir, tmp_path):
    """未知前缀、穿越、绝对路径、URL、空串一律拒，不把引用当路径拼接。"""
    for bad in ("", "nocolon", "bogus:1", "shot:../x.png", "shot:/etc/x.png",
                "shot:a/../../b.png", "http://8.8.8.8/x.png", "shot:C:\\x.png"):
        with pytest.raises(artifact_service.ArtifactError):
            await artifact_service.resolve(make_ctx(tmp_path), bad)


async def test_oversize_shot_ref_rejected(data_dir, tmp_path):
    """US-11：单件超 5MB 上限拒（绕开 save 直接落盘的脏文件也拦）。"""
    d = data_dir / "browser_shots" / "1"
    d.mkdir(parents=True)
    name = "20261201-000000-aaaaaaaa.png"
    (d / name).write_bytes(b"\x00" * (shots.MAX_SHOT_BYTES + 1))
    with pytest.raises(artifact_service.ArtifactError):
        await artifact_service.resolve(make_ctx(tmp_path), f"shot:{name}")


async def test_upload_ref_resolves_bytes_of_own_session(test_engine, tmp_path, monkeypatch):
    """US-03/05：upload:<附件ID> 取回本会话附件字节与文件名。"""
    from app.db import make_session_factory
    from app.services import attachment_service as att
    from tests.test_agent_loop import mk_session
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    row = await att.create_attachment(sf, 7, sid, "a.png", png_bytes(), "image/png")
    ctx = ToolContext(root=tmp_path, session_id=sid, session_factory=sf, send=Recorder())
    out = await artifact_service.resolve(ctx, f"upload:{row['id']}")
    assert out["data"] == png_bytes() and out["name"] == "a.png"


async def test_upload_ref_limit_follows_kind(test_engine, tmp_path, monkeypatch):
    """输入件上限按档取值（ADR-0076 决策 5）：文件档吃到 MAX_FILE_BYTES，
    图片档仍受 MAX_ATTACHMENT_BYTES——把 resolve 里的常量换成任意一个，本用例必红。"""
    from sqlalchemy import text as sql

    from app.db import make_session_factory
    from app.services import attachment_service as att
    from tests.test_agent_loop import mk_session
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(att, "MAX_ATTACHMENT_BYTES", 100)
    monkeypatch.setattr(att, "MAX_FILE_BYTES", 200)
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    ctx = ToolContext(root=tmp_path, session_id=sid, session_factory=sf, send=Recorder())

    doc = await att.create_attachment(sf, 7, sid, "a.docx",
                                      b"PK\x03\x04" + b"z" * 150, att.FILE_MIME)
    assert doc["kind"] == "file"
    out = await artifact_service.resolve(ctx, f"upload:{doc['id']}")
    assert len(out["data"]) == 154 and out["name"] == "a.docx"

    # 图片档越限：绕过 create_attachment 的闸直接灌字节 + 改行数，模拟库里既有超限行
    img = await att.create_attachment(sf, 7, sid, "b.png", png_bytes(), "image/png")
    payload = png_bytes() + b"y" * 120
    async with sf() as s:
        path = img["id"]
        stored = (await s.execute(sql(
            "SELECT storage_path FROM message_attachment WHERE id=:i"),
            {"i": path})).scalar()
        att.resolve_storage_path(stored).write_bytes(payload)
        await s.execute(sql("UPDATE message_attachment SET size_bytes=:n WHERE id=:i"),
                        {"n": len(payload), "i": path})
        await s.commit()
    with pytest.raises(artifact_service.ArtifactError) as e:
        await artifact_service.resolve(ctx, f"upload:{img['id']}")
    assert "图片" in str(e.value)


async def test_upload_ref_of_other_session_or_missing_is_rejected(test_engine, tmp_path, monkeypatch):
    """US-05/06：跨会话、不存在、非数字 id 一律拒。"""
    from app.db import make_session_factory
    from app.services import attachment_service as att
    from tests.test_agent_loop import mk_session
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    other = await mk_session(test_engine, tmp_path / "other")
    row = await att.create_attachment(sf, 7, sid, "a.png", png_bytes(), "image/png")
    ctx_other = ToolContext(root=tmp_path, session_id=other, session_factory=sf, send=Recorder())
    with pytest.raises(artifact_service.ArtifactError):
        await artifact_service.resolve(ctx_other, f"upload:{row['id']}")
    ctx = ToolContext(root=tmp_path, session_id=sid, session_factory=sf, send=Recorder())
    for bad in (f"upload:{row['id'] + 9999}", "upload:abc", "upload:-1", "upload:"):
        with pytest.raises(artifact_service.ArtifactError):
            await artifact_service.resolve(ctx, bad)
