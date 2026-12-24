"""后端用例样板——`run_check(preset=backend_test)` 跑的就是这一层。

它示范的是「断言业务行为」而不是「断言实现细节」：走完整的 HTTP 入口（ASGITransport，
不起 uvicorn 进程），落到 dev 库的真实表上，再把读回来的结果一起验掉。dev-compose 里
backend 的 depends_on 会让 migrate 先跑完结构轨与数据轨，所以这里的库是真实建好表、
真实灌过种子的库。

加新用例跟着这个形状走：一个行为一条，断言里写清「应该是什么」，失败信息要能直接指向层。
"""
import httpx
import pytest
from sqlalchemy import text

from app.core.db import Session, engine
from app.main import app, engine


@pytest.fixture(autouse=True)
async def _return_connections():
    """每个用例跑在一个新事件循环里，而 `app/main.py` 的引擎是模块级的：连接跨循环复用会炸成
    「Event loop is closed」或「another operation is in progress」，且只在第二条用例起才现。
    用例结束先销毁连接池，下一用例在自己的循环里重建。
    """
    yield
    if engine is not None:
        await engine.dispose()


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


async def test_health_reports_db_reachability(client):
    """health 连不上库时也回 200，所以真信号是 db 字段——别只断状态码。"""
    r = await client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["db"] is True, "health 说库不可达：先确认预览起过、migrate 跑过"


async def test_list_notes_returns_seeded_rows(client):
    r = await client.get("/api/notes")
    assert r.status_code == 200
    rows = r.json()
    assert isinstance(rows, list) and rows, "数据轨种子没落到 dev 库"
    for row in rows:
        assert {"id", "title", "created_at"} <= set(row)


async def test_post_note_persists_and_reads_back(client):
    """写入 → 读回 的闭环：只断 200 测不出「返回了对象但没落库」这一类错。"""
    title = "backend_test 用例写入的一条"
    created = await client.post("/api/notes", json={"title": title})
    assert created.status_code == 200
    row = created.json()
    assert row["id"] and row["title"] == title

    listed = await client.get("/api/notes")
    assert title in [n["title"] for n in listed.json()]

    # 用例自己收尾：dev 库是用户会在界面上看见的数据，测试不该留下垃圾行。
    async with Session() as s:
        await s.execute(text("DELETE FROM demo_notes WHERE id = :i"), {"i": row["id"]})
        await s.commit()


async def test_get_missing_note_is_404_not_500(client):
    """「不存在的 id」是最常被漏的边界：翻成 404 是 service 的职责，这里钉的是最终形状。"""
    r = await client.get("/api/notes/99999999")
    assert r.status_code == 404
    assert "error" in r.json()


async def test_whitespace_only_title_is_400_from_service(client):
    """纯空白骗得过路由上的 min_length=1（长度够），语义判断在 service——回 400 而不是 422。"""
    r = await client.post("/api/notes", json={"title": "   "})
    assert r.status_code == 400
    assert "error" in r.json()


async def test_post_note_rejects_empty_title(client):
    """入参校验要有反例：空标题必须被挡在边界，而不是写出一条空记录。"""
    r = await client.post("/api/notes", json={"title": ""})
    assert r.status_code == 422, "空 title 没被拦下，说明校验没落在边界上"
