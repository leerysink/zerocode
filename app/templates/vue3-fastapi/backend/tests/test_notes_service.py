"""服务层用例样板：不起 HTTP、不连库，业务规则与数据访问的边界在这里钉住。

它和 tests/test_notes_api.py 分工：那边验「HTTP 形状对不对」（经过完整入口与真实库），
这边验「规则本身对不对」——把 repository 替成探针，规则失败时连库都不会被碰。
哪层改坏了，看报错落在哪个文件就知道该修哪层。
"""
import pytest

from app.core.errors import BizError
from app.services import notes as notes_service


async def test_blank_title_is_rejected_before_touching_the_repository():
    """纯空白字符串骗得过路由上的 min_length=1（长度够），语义判断只在这层有。"""
    with pytest.raises(BizError) as ei:
        await notes_service.create_note("   ")
    assert ei.value.status == 400


async def test_title_is_normalized_before_persistence(monkeypatch):
    """落库的必须是清洗后的标题：service 对入参做的每一件事都要有断言看着。"""
    seen = {}

    async def fake_insert(title):
        seen["title"] = title
        return {"id": 1, "title": title}

    monkeypatch.setattr(notes_service.notes_repo, "insert_note", fake_insert)
    note = await notes_service.create_note("  两端空白  ")
    assert note["title"] == "两端空白"
    assert seen["title"] == "两端空白"


async def test_title_over_column_width_is_rejected(monkeypatch):
    """列宽是业务常量（services.TITLE_MAX），超长要在写库之前被挡，而不是等 PG 报 22001。"""
    async def boom(title):
        raise AssertionError("超长标题不该走到 repository")

    monkeypatch.setattr(notes_service.notes_repo, "insert_note", boom)
    with pytest.raises(BizError) as ei:
        await notes_service.create_note("长" * (notes_service.TITLE_MAX + 1))
    assert ei.value.status == 400


async def test_get_note_maps_missing_to_404(monkeypatch):
    async def fake_get(note_id):
        return None

    monkeypatch.setattr(notes_service.notes_repo, "get_note", fake_get)
    with pytest.raises(BizError) as ei:
        await notes_service.get_note(999)
    assert ei.value.status == 404
