from app.db import make_session_factory
from app.services.session_title_service import DEFAULT_TITLE, ensure_session_title
from tests.test_agent_loop import mk_session


def _att(name, kind):
    return {"filename": name, "kind": kind}


async def test_pure_image_first_message_titles_from_filename(test_engine, tmp_path):
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    assert await ensure_session_title(
        sf, sid, "", [_att("截图 2026.png", "image")]) == "图片：截图 2026.png"


async def test_pure_file_first_message_titles_with_file_prefix(test_engine, tmp_path):
    """US-34：文件附件不能被标成「图片：report.docx」——前缀按档取。"""
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    assert await ensure_session_title(
        sf, sid, "", [_att("需求.docx", "file")]) == "文件：需求.docx"


async def test_first_attachment_decides_the_prefix(test_engine, tmp_path):
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    assert await ensure_session_title(
        sf, sid, "", [_att("a.html", "file"), _att("b.png", "image")]) == "文件：a.html"


async def test_text_still_wins_over_attachment(test_engine, tmp_path):
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    assert await ensure_session_title(sf, sid, "看看这个", [_att("a.png", "image")]) == "看看这个"


async def test_manual_title_never_overwritten(test_engine, tmp_path):
    sf = make_session_factory(test_engine)
    sid = await mk_session(test_engine, tmp_path)
    assert await ensure_session_title(sf, sid, "旧标题", [_att("a.png", "image")]) == "旧标题"
    assert await ensure_session_title(sf, sid, "", [_att("b.png", "image")]) is None
