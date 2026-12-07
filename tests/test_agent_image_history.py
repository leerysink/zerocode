import asyncio
import pytest
from sqlalchemy import text as sql

from app.agent.llm import ScriptedLLM
from app.agent.loop import AgentRunner
from app.db import make_session_factory
from app.services import attachment_service as att
from app.services.message_service import add_message
from tests.test_agent_loop import Recorder, cfg_provider, done, mk_session, tool_call

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
DOCX = b"PK\x03\x04\x14\x00" + b"\x00" * 16
OCTET = "application/octet-stream"


def _cfg():
    async def _p():
        return {"agent.write_confirm": False, "agent.ask_timeout_seconds": 0,
                "agent.max_tool_rounds": 30, "agent.history_window": 40}
    return _p


async def _run(sf, sid, text_, ids=None):
    llm = ScriptedLLM([done("看到了")])
    rec = Recorder()
    runner = AgentRunner(sf, llm, _cfg(), rec,
                         lambda *a, **k: asyncio.sleep(0, None),
                         lambda *a, **k: True)
    await runner.run(sid, text_, asyncio.Event(), attachment_ids=ids)
    return llm.received[-1]


def _last_user(messages):
    return next(m for m in reversed(messages) if m["role"] == "user")


async def test_file_bytes_do_not_consume_inline_budget(test_engine, tmp_path, monkeypatch):
    """US-13 的另一半：内联账本只算图片。一个 20MB 的 pptx 不该把历史里的图挤成占位。"""
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(att, "MAX_INLINE_BYTES", 60)
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    img = await att.create_attachment(sf, 7, sid, "a.png", PNG, "image/png")   # 24 字节
    doc = await att.create_attachment(sf, 7, sid, "big.pptx", DOCX, OCTET)
    async with sf() as s:
        await s.execute(sql("UPDATE message_attachment SET size_bytes=:n WHERE id=:i"),
                        {"n": 20 * 1024 * 1024, "i": doc["id"]})
        await s.commit()
    msgs = await _run(sf, sid, "图 + 大文件", [img["id"], doc["id"]])
    user = _last_user(msgs)
    assert isinstance(user["content"], list)
    assert user["content"][1]["type"] == "image_url"


async def test_pure_file_message_stays_plain_string(test_engine, tmp_path, monkeypatch):
    """US-17：只有文件附件时 content 仍是字符串——非视觉模型也吃得住这个形状。"""
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    d = await att.create_attachment(sf, 7, sid, "需求.docx", DOCX, OCTET)
    msgs = await _run(sf, sid, "这份文档的要点", [d["id"]])
    user = _last_user(msgs)
    assert isinstance(user["content"], str)
    assert "[文件 ×1：需求.docx]" in user["content"]
    assert f"upload:{d['id']}（需求.docx）" in user["content"]
    assert "run_python" in user["content"]


async def test_file_only_message_without_text_has_no_image_placeholder(
        test_engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    d = await att.create_attachment(sf, 7, sid, "a.html", b"<html>x</html>", "text/html")
    msgs = await _run(sf, sid, "", [d["id"]])
    user = _last_user(msgs)
    assert isinstance(user["content"], str)
    assert "[图片]" not in user["content"] and "[文件 ×1：a.html]" in user["content"]


async def test_mixed_message_keeps_fixed_section_order(test_engine, tmp_path, monkeypatch):
    """US-16 / US-19：文字 → 图片 part → 图片引用行 → 文件桶，段序是契约。"""
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    img = await att.create_attachment(sf, 7, sid, "a.png", PNG, "image/png")
    d1 = await att.create_attachment(sf, 7, sid, "a.docx", DOCX, OCTET)
    d2 = await att.create_attachment(sf, 7, sid, "b.html", b"<html>y</html>", "text/html")
    msgs = await _run(sf, sid, "结合这份图和两个文档", [img["id"], d1["id"], d2["id"]])
    parts = _last_user(msgs)["content"]
    assert [p["type"] for p in parts] == ["text", "image_url", "text", "text"]
    assert parts[0]["text"] == "结合这份图和两个文档"
    assert "upload:" in parts[2]["text"] and "文件 ×" not in parts[2]["text"]
    assert "[文件 ×2：a.docx, b.html]" in parts[3]["text"]
    assert f"upload:{d1['id']}（a.docx）" in parts[3]["text"]
    assert f"upload:{d2['id']}（b.html）" in parts[3]["text"]


async def test_file_bucket_survives_inline_budget_pressure(
        test_engine, tmp_path, monkeypatch):
    """US-18：图片被预算挤成占位时，文件桶照旧列全——它不吃 token，没有退化的理由。"""
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(att, "MAX_INLINE_BYTES", 40)
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    big = PNG + b"x" * 30  # 46 字节 > 预算
    img = await att.create_attachment(sf, 7, sid, "old.png", big, "image/png")
    d = await att.create_attachment(sf, 7, sid, "old.docx", DOCX, OCTET)
    await add_message(sf, sid, "user", content="旧", attachment_ids=[img["id"], d["id"]])
    await add_message(sf, sid, "assistant", content="好")
    cur = await att.create_attachment(sf, 7, sid, "cur.png", PNG, "image/png")
    msgs = await _run(sf, sid, "新", [cur["id"]])
    user_msgs = [m for m in msgs if m["role"] == "user"]
    old = user_msgs[0]["content"]
    assert isinstance(old, str) and "较早的图片已省略" in old
    assert "[文件 ×1：old.docx]" in old and f"upload:{d['id']}（old.docx）" in old


async def test_current_message_with_image_uses_parts(test_engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    a = await att.create_attachment(sf, 7, sid, "a.png", PNG, "image/png")
    msgs = await _run(sf, sid, "这是什么", [a["id"]])
    user = _last_user(msgs)
    assert isinstance(user["content"], list)
    assert user["content"][0] == {"type": "text", "text": "这是什么"}
    assert user["content"][1]["type"] == "image_url"
    assert user["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


async def test_pure_image_message_has_image_placeholder_text(test_engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    a = await att.create_attachment(sf, 7, sid, "a.png", PNG, "image/png")
    msgs = await _run(sf, sid, "", [a["id"]])
    user = _last_user(msgs)
    assert user["content"][0] == {"type": "text", "text": "[图片]"}


async def test_only_last_two_user_messages_with_images_inline(
        test_engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    a = await att.create_attachment(sf, 7, sid, "old.png", PNG, "image/png")
    b = await att.create_attachment(sf, 7, sid, "mid.png", PNG, "image/png")
    c = await att.create_attachment(sf, 7, sid, "new.png", PNG, "image/png")
    await add_message(sf, sid, "user", content="第一", attachment_ids=[a["id"]])
    await add_message(sf, sid, "assistant", content="好")
    await add_message(sf, sid, "user", content="第二", attachment_ids=[b["id"]])
    await add_message(sf, sid, "assistant", content="好")
    await add_message(sf, sid, "user", content="第三", attachment_ids=[c["id"]])
    await add_message(sf, sid, "assistant", content="好")
    msgs = await _run(sf, sid, "第四")
    user_msgs = [m for m in msgs if m["role"] == "user"]
    assert isinstance(user_msgs[0]["content"], str)
    assert "较早的图片已省略" in user_msgs[0]["content"]
    # 第二、第三条带图消息内联
    assert isinstance(user_msgs[1]["content"], list)
    assert isinstance(user_msgs[2]["content"], list)


async def test_inline_budget_drops_oldest_history_keeps_current(
        test_engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(att, "MAX_INLINE_BYTES", 70)
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    big = PNG + b"x" * 50  # 每张 66 字节
    a = await att.create_attachment(sf, 7, sid, "a.png", big, "image/png")
    b = await att.create_attachment(sf, 7, sid, "b.png", big, "image/png")
    c = await att.create_attachment(sf, 7, sid, "c.png", big, "image/png")
    await add_message(sf, sid, "user", content="一", attachment_ids=[a["id"]])
    await add_message(sf, sid, "assistant", content="好")
    await add_message(sf, sid, "user", content="二", attachment_ids=[b["id"]])
    await add_message(sf, sid, "assistant", content="好")
    msgs = await _run(sf, sid, "三", [c["id"]])
    user_msgs = [m for m in msgs if m["role"] == "user"]
    assert isinstance(user_msgs[-1]["content"], list)  # 当前消息保留图片
    assert isinstance(user_msgs[-2]["content"], str)
    assert "较早的图片已省略" in user_msgs[-2]["content"]


async def test_inline_attachments_carry_data_refs(test_engine, tmp_path, monkeypatch):
    """US-03：模型侧表示带 upload:<id> 引用；图片 part 顺序不变、不泄露宿主路径。"""
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    a = await att.create_attachment(sf, 7, sid, "a.png", PNG, "image/png")
    b = await att.create_attachment(sf, 7, sid, "b.png", PNG, "image/png")
    msgs = await _run(sf, sid, "看图", [a["id"], b["id"]])
    parts = _last_user(msgs)["content"]
    assert len([p for p in parts if p["type"] == "image_url"]) == 2
    text = " ".join(p["text"] for p in parts if p["type"] == "text")
    assert f"upload:{a['id']}" in text and f"upload:{b['id']}" in text
    assert str(tmp_path) not in text


async def test_missing_file_degrades_to_placeholder(test_engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    a = await att.create_attachment(sf, 7, sid, "a.png", PNG, "image/png")
    next((tmp_path / "users" / "7" / "chat_uploads" / str(sid)).glob("*.png")).unlink()
    msgs = await _run(sf, sid, "看图", [a["id"]])
    user = _last_user(msgs)
    assert user["content"][0]["text"].endswith("[图片缺失：a.png]")


async def test_missing_file_does_not_consume_inline_budget(
        test_engine, tmp_path, monkeypatch):
    """外部删掉的文件不进内联账本：不能因为一张已经不发的图把有效旧图挤成占位。"""
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(att, "MAX_INLINE_BYTES", 100)
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    small = PNG + b"x" * 16  # 40 字节
    seen = await att.create_attachment(sf, 7, sid, "seen.png", small, "image/png")
    lost = await att.create_attachment(sf, 7, sid, "lost.png", small, "image/png")
    cur = await att.create_attachment(sf, 7, sid, "cur.png", small, "image/png")
    await add_message(sf, sid, "user", content="旧",
                      attachment_ids=[seen["id"], lost["id"]])
    await add_message(sf, sid, "assistant", content="好")
    await add_message(sf, sid, "user", content="新", attachment_ids=[cur["id"]])
    await add_message(sf, sid, "assistant", content="好")
    async with sf() as s:
        lost_path = (await s.execute(sql(
            "SELECT storage_path FROM message_attachment WHERE id=:i"),
            {"i": lost["id"]})).scalar()
    att.resolve_storage_path(lost_path).unlink()

    runner = AgentRunner(sf, ScriptedLLM([]), _cfg(), Recorder(),
                         lambda *a, **k: asyncio.sleep(0, None),
                         lambda *a, **k: True)
    msgs, _ = await runner._history(sid, 40)
    user_msgs = [m for m in msgs if m["role"] == "user"]
    # 正确账本 40(seen) + 40(cur) = 80 ≤ 100 → 旧消息保留内联；
    # 若把缺失的 lost 也算进去（120 > 100），旧消息会被整条降级成占位。
    assert runner._inline_used == 2 * len(small)
    assert isinstance(user_msgs[0]["content"], list)
    assert [p["type"] for p in user_msgs[0]["content"]] == ["text", "image_url", "text"]
    assert user_msgs[0]["content"][0]["text"].endswith("[图片缺失：lost.png]")
    assert isinstance(user_msgs[1]["content"], list)


async def _compact_to(test_engine, sid, up_to, summary="旧摘要"):
    sf = make_session_factory(test_engine)
    async with sf() as s:
        await s.execute(sql(
            "INSERT INTO compaction (session_id, summary, up_to_seq) VALUES (:i, :s, :u)"),
            {"i": sid, "s": summary, "u": up_to})
        await s.commit()


async def test_compacted_image_message_is_reattached(test_engine, tmp_path, monkeypatch):
    """ADR-0030：图片消息落在压缩水位之前，仍是最近 2 条带图消息 → 重挂回模型历史。"""
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    a = await att.create_attachment(sf, 7, sid, "a.png", PNG, "image/png")
    await add_message(sf, sid, "user", content="看图", attachment_ids=[a["id"]])
    for i in range(10):
        await add_message(sf, sid, "assistant", content=f"答{i}")
    await _compact_to(test_engine, sid, 6)
    runner = AgentRunner(sf, ScriptedLLM([]), _cfg(), Recorder(),
                         lambda *a, **k: asyncio.sleep(0, None),
                         lambda *a, **k: True)
    msgs, summary = await runner._history(sid, 40)
    assert summary == "旧摘要"
    user = next(m for m in msgs if m["role"] == "user")
    assert isinstance(user["content"], list)
    assert user["content"][1]["type"] == "image_url"
    assert user["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


async def test_compaction_releases_older_images(test_engine, tmp_path, monkeypatch):
    """只有最近 2 条带图消息重挂；水位前更早的图不再进原文窗口（只留摘要）。"""
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    a = await att.create_attachment(sf, 7, sid, "old.png", PNG, "image/png")
    b = await att.create_attachment(sf, 7, sid, "mid.png", PNG, "image/png")
    c = await att.create_attachment(sf, 7, sid, "new.png", PNG, "image/png")
    await add_message(sf, sid, "user", content="第一", attachment_ids=[a["id"]])
    await add_message(sf, sid, "assistant", content="好")
    await add_message(sf, sid, "user", content="第二", attachment_ids=[b["id"]])
    await add_message(sf, sid, "assistant", content="好")
    await add_message(sf, sid, "user", content="第三", attachment_ids=[c["id"]])
    await add_message(sf, sid, "assistant", content="好")
    await _compact_to(test_engine, sid, 3)
    runner = AgentRunner(sf, ScriptedLLM([]), _cfg(), Recorder(),
                         lambda *a, **k: asyncio.sleep(0, None),
                         lambda *a, **k: True)
    msgs, _ = await runner._history(sid, 40)
    user_msgs = [m for m in msgs if m["role"] == "user"]
    assert [p["type"] for p in user_msgs[0]["content"]] == ["text", "image_url", "text"]
    assert [p["type"] for p in user_msgs[1]["content"]] == ["text", "image_url", "text"]
    assert all("第一" not in (m["content"] if isinstance(m["content"], str)
                             else m["content"][0]["text"]) for m in user_msgs)


async def test_pinned_image_outside_history_window_not_reattached(
        test_engine, tmp_path, monkeypatch):
    """重挂范围与历史窗口对齐：超出最近 window 条的图不再回到模型上下文。"""
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    a = await att.create_attachment(sf, 7, sid, "a.png", PNG, "image/png")
    await add_message(sf, sid, "user", content="看图", attachment_ids=[a["id"]])
    for i in range(12):
        await add_message(sf, sid, "assistant", content=f"答{i}")
    await _compact_to(test_engine, sid, 2)
    runner = AgentRunner(sf, ScriptedLLM([]), _cfg(), Recorder(),
                         lambda *a, **k: asyncio.sleep(0, None),
                         lambda *a, **k: True)
    msgs, _ = await runner._history(sid, 10)
    assert not any(m["role"] == "user" for m in msgs)
    msgs_all, _ = await runner._history(sid, 40)
    assert any(m["role"] == "user" for m in msgs_all)


async def test_pinned_image_shares_inline_budget(test_engine, tmp_path, monkeypatch):
    """重挂图与当前消息共用 10MB 预算：超预算先降级最旧的历史图，当前消息保留。"""
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(att, "MAX_INLINE_BYTES", 70)
    small = PNG + b"x" * 16  # 40 字节
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    old = await att.create_attachment(sf, 7, sid, "old.png", small, "image/png")
    cur = await att.create_attachment(sf, 7, sid, "cur.png", small, "image/png")
    await add_message(sf, sid, "user", content="旧图", attachment_ids=[old["id"]])
    await add_message(sf, sid, "assistant", content="好")
    await add_message(sf, sid, "user", content="新图", attachment_ids=[cur["id"]])
    await _compact_to(test_engine, sid, 2)
    runner = AgentRunner(sf, ScriptedLLM([]), _cfg(), Recorder(),
                         lambda *a, **k: asyncio.sleep(0, None),
                         lambda *a, **k: True)
    msgs, _ = await runner._history(sid, 40)
    user_msgs = [m for m in msgs if m["role"] == "user"]
    assert isinstance(user_msgs[0]["content"], str)
    assert "较早的图片已省略" in user_msgs[0]["content"]
    assert isinstance(user_msgs[1]["content"], list)
    assert user_msgs[1]["content"][1]["type"] == "image_url"
    assert runner._inline_used == len(small)


def _pop_third(items):
    """只在第 3 次弹出时返回插话：第 1 次是 _inner 预清理，第 2 次是 round 0 边界。"""
    calls = {"n": 0}

    async def _pop(session_id):
        calls["n"] += 1
        return list(items) if calls["n"] == 3 else []

    return _pop


async def _run_with_steering(sf, sid, text_, ids, steering_items):
    llm = ScriptedLLM([done(None, [tool_call("t1", "list_dir")]), done("好")])
    rec = Recorder()
    runner = AgentRunner(sf, llm, _cfg(), rec,
                         lambda *a, **k: asyncio.sleep(0, None),
                         lambda *a, **k: True,
                         pop_pending=_pop_third(steering_items))
    await runner.run(sid, text_, asyncio.Event(), attachment_ids=ids)
    return llm, rec


async def test_steering_image_inlines_within_budget(test_engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    cur = await att.create_attachment(sf, 7, sid, "cur.png", PNG, "image/png")
    steer = await att.create_attachment(sf, 7, sid, "插话.png", PNG, "image/png")
    llm, rec = await _run_with_steering(sf, sid, "看图", [cur["id"]], [
        {"content": "再看这张", "attachment_ids": [steer["id"]],
         "client_msg_id": "s1"}])
    user = _last_user(llm.received[1])
    assert isinstance(user["content"], list)
    assert user["content"][0] == {"type": "text", "text": "再看这张"}
    assert user["content"][1]["type"] == "image_url"
    assert user["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert any(e["type"] == "steering_done" and e["client_msg_id"] == "s1"
               for e in rec.events)


async def test_steering_image_over_budget_falls_back_to_placeholder(
        test_engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(att, "MAX_INLINE_BYTES", 70)
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    small = PNG + b"x" * 16  # 40 字节：单张进预算，历史 40 + 插话 40 > 70
    cur = await att.create_attachment(sf, 7, sid, "cur.png", small, "image/png")
    steer = await att.create_attachment(sf, 7, sid, "插话.png", small, "image/png")
    llm, rec = await _run_with_steering(sf, sid, "看图", [cur["id"]], [
        {"content": "再看这张", "attachment_ids": [steer["id"]],
         "client_msg_id": "s2"}])
    user = _last_user(llm.received[1])
    assert isinstance(user["content"], str)
    assert "较早的图片已省略" in user["content"]
    assert "插话.png" in user["content"]
    # 预算先到先得：历史里的当前消息仍带着图
    user_msgs = [m for m in llm.received[1] if m["role"] == "user"]
    assert isinstance(user_msgs[0]["content"], list)
    # 送达不因降级中断
    assert any(e["type"] == "steering_done" and e["client_msg_id"] == "s2"
               for e in rec.events)
