"""会话级判权矩阵（ADR-0102 / 票 000）：session_access 单点。

owner 看任何会话 full；被共享者看所有者会话（含 created_by NULL 历史）watch；
陌生人/不存在 404。写端点 watch→403、读面 watch→200。
"""
import pytest
from sqlalchemy import text

pytestmark = pytest.mark.asyncio


async def _plant(owner_app, owner_id, root, *, slug="accessapp"):
    from app.deploy import ports
    sf = owner_app.state.session_factory
    async with sf() as s:
        prod_port, dev_port = await ports.allocate_pair(s)
        wid = (await s.execute(text(
            "INSERT INTO workspace (name, root_path, owner_user_id) "
            "VALUES (:n, :p, :o) RETURNING id"),
            {"n": "共享工作区", "p": str(root), "o": owner_id})).scalar()
        aid = (await s.execute(text(
            "INSERT INTO app_project (workspace_id, name, slug, scale, stack, prod_port, "
            "dev_port, owner_user_id) "
            "VALUES (:w, :n, :sl, 'small', 'vue3-fastapi', :pp, :dp, :o) RETURNING id"),
            {"w": wid, "n": "共享应用", "sl": slug, "pp": prod_port, "dp": dev_port,
             "o": owner_id})).scalar()
        await s.commit()
    return wid, aid


@pytest.fixture
async def env(app_, tmp_path, monkeypatch):
    from httpx import AsyncClient, ASGITransport
    from tests.conftest import mint_invite

    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path / "data"))
    clients = {}
    for name in ("access-owner", "access-collab", "access-collab2", "access-stranger"):
        c = AsyncClient(transport=ASGITransport(app=app_), base_url="http://t")
        body = {"nickname": name, "password": "pw-" + name}
        if clients:
            body["invite_code"] = (await mint_invite(app_))[0]
        r = await c.post("/api/auth/register", json=body)
        assert r.status_code == 200, r.text
        c.app = app_
        clients[name] = c
    owner, collab, collab2, stranger = (
        clients["access-owner"], clients["access-collab"],
        clients["access-collab2"], clients["access-stranger"])
    ids = {k: (await c.get("/api/auth/me")).json()["id"] for k, c in
           (("owner", owner), ("collab", collab), ("collab2", collab2),
            ("stranger", stranger))}
    root = tmp_path / "ws"
    root.mkdir()
    wid, aid = await _plant(app_, ids["owner"], root)
    r = await owner.post(f"/api/apps/{aid}/share", json={"user_id": ids["collab"]})
    assert r.status_code == 201, r.text
    r = await owner.post(f"/api/apps/{aid}/share", json={"user_id": ids["collab2"]})
    assert r.status_code == 201, r.text
    yield {"app": app_, "owner": owner, "collab": collab, "collab2": collab2,
           "stranger": stranger, "ids": ids, "wid": wid, "aid": aid, "root": root,
           "data_dir": tmp_path / "data"}
    for c in clients.values():
        await c.aclose()


async def test_owner_session_access_matrix(env):
    owner, collab, stranger = env["owner"], env["collab"], env["stranger"]
    sid = (await owner.post("/api/sessions", json={"workspace_id": env["wid"]})).json()["id"]

    # 所有者：full
    rows = (await owner.get("/api/sessions", params={"workspace_id": env["wid"]})).json()
    assert rows[0]["id"] == sid and rows[0]["access"] == "full"
    detail = (await owner.get(f"/api/sessions/{sid}")).json()
    assert detail["access"] == "full"
    assert (await owner.patch(f"/api/sessions/{sid}", json={"title": "改名"})).status_code == 200

    # 被共享者：watch（读面 200、写面 403）
    rows = (await collab.get("/api/sessions", params={"workspace_id": env["wid"]})).json()
    assert [(x["id"], x["access"]) for x in rows] == [(sid, "watch")]
    assert (await collab.get(f"/api/sessions/{sid}")).json()["access"] == "watch"
    assert (await collab.get(f"/api/sessions/{sid}/messages")).status_code == 200
    assert (await collab.patch(f"/api/sessions/{sid}", json={"title": "x"})).status_code == 403
    assert (await collab.patch(f"/api/sessions/{sid}/model",
                               json={"model_config_id": None})).status_code == 403
    assert (await collab.delete(f"/api/sessions/{sid}")).status_code == 403

    # 陌生人：404
    assert (await stranger.get("/api/sessions", params={"workspace_id": env["wid"]})).status_code == 404
    assert (await stranger.get(f"/api/sessions/{sid}")).status_code == 404
    assert (await stranger.get(f"/api/sessions/{sid}/messages")).status_code == 404


async def test_attachment_watch_reads_but_cannot_upload(env):
    owner, collab, stranger = env["owner"], env["collab"], env["stranger"]
    sid = (await owner.post("/api/sessions", json={"workspace_id": env["wid"]})).json()["id"]
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    r = await owner.post(f"/api/sessions/{sid}/attachments", params={"filename": "p.png"},
                         content=png, headers={"content-type": "image/png"})
    assert r.status_code == 201, r.text
    att_id = r.json()["id"]
    assert (await collab.get(f"/api/attachments/{att_id}")).status_code == 200
    r = await collab.post(f"/api/sessions/{sid}/attachments", params={"filename": "x.png"},
                          content=png, headers={"content-type": "image/png"})
    assert r.status_code == 403
    assert (await stranger.get(f"/api/attachments/{att_id}")).status_code == 404


async def test_legacy_null_creator_session_is_owner_session(env):
    """历史会话 created_by IS NULL 视为所有者会话（被共享者 watch）。"""
    owner, collab = env["owner"], env["collab"]
    sf = env["app"].state.session_factory
    async with sf() as s:
        sid = (await s.execute(text(
            "INSERT INTO chat_session (workspace_id, title, created_by) "
            "VALUES (:w, '历史会话', NULL) RETURNING id"), {"w": env["wid"]})).scalar()
        await s.commit()
    row = (await collab.get("/api/sessions", params={"workspace_id": env["wid"]})).json()[0]
    assert (row["id"], row["access"], row["created_by"]) == (sid, "watch", None)
    assert (await owner.get(f"/api/sessions/{sid}")).json()["access"] == "full"


async def test_own_session_visibility_and_full_controls(env):
    """票 001：被共享者新建独立会话 → 自有 full 可读写；他人独立会话不可见；所有者全见。"""
    owner, collab, collab2, stranger = (
        env["owner"], env["collab"], env["collab2"], env["stranger"])
    wid, ids = env["wid"], env["ids"]
    owner_sid = (await owner.post("/api/sessions", json={"workspace_id": wid})).json()["id"]
    r = await collab.post("/api/sessions", json={"workspace_id": wid})
    assert r.status_code == 200, r.text
    c_sid = r.json()["id"]
    assert r.json()["access"] == "full" and r.json()["created_by"] == ids["collab"]
    c2_sid = (await collab2.post("/api/sessions", json={"workspace_id": wid})).json()["id"]

    # 列表可见性：各自只见「自己创建(full) + 所有者会话(watch)」
    mine = (await collab.get("/api/sessions", params={"workspace_id": wid})).json()
    assert sorted((x["id"], x["access"]) for x in mine) == sorted([
        (owner_sid, "watch"), (c_sid, "full")])
    other = (await collab2.get("/api/sessions", params={"workspace_id": wid})).json()
    assert sorted((x["id"], x["access"]) for x in other) == sorted([
        (owner_sid, "watch"), (c2_sid, "full")])
    all_rows = (await owner.get("/api/sessions", params={"workspace_id": wid})).json()
    assert sorted((x["id"], x["access"]) for x in all_rows) == sorted([
        (owner_sid, "full"), (c_sid, "full"), (c2_sid, "full")])

    # 批量接口同一口径（带 access）
    batch = (await collab.get("/api/sessions/batch",
                              params={"workspace_ids": str(wid)})).json()[str(wid)]
    assert sorted((x["id"], x["access"]) for x in batch) == sorted([
        (owner_sid, "watch"), (c_sid, "full")])
    # 所有者通过 batch 看全部会话（含被共享者创建的，access=full）——走查回归
    owner_batch = (await owner.get("/api/sessions/batch",
                                   params={"workspace_ids": str(wid)})).json()[str(wid)]
    assert sorted((x["id"], x["access"]) for x in owner_batch) == sorted([
        (owner_sid, "full"), (c_sid, "full"), (c2_sid, "full")])

    # 他人独立会话：列表不出现、直取 404（读写均 404，不泄露存在性）
    assert (await collab.get(f"/api/sessions/{c2_sid}")).status_code == 404
    assert (await collab.get(f"/api/sessions/{c2_sid}/messages")).status_code == 404
    assert (await collab.patch(f"/api/sessions/{c2_sid}", json={"title": "x"})).status_code == 404
    assert (await collab.delete(f"/api/sessions/{c2_sid}")).status_code == 404
    assert (await stranger.get(f"/api/sessions/{c_sid}")).status_code == 404

    # 自有会话 full：改名/切模型/附件上传/删除全部可用
    assert (await collab.patch(f"/api/sessions/{c_sid}", json={"title": "我的会话"})).status_code == 200
    assert (await collab.patch(f"/api/sessions/{c_sid}/model",
                               json={"model_config_id": None})).status_code == 200
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    r = await collab.post(f"/api/sessions/{c_sid}/attachments", params={"filename": "c.png"},
                          content=png, headers={"content-type": "image/png"})
    assert r.status_code == 201, r.text

    # 所有者对被共享者会话也有全权（续聊/删除）
    assert (await owner.patch(f"/api/sessions/{c_sid}", json={"title": "所有者改名"})).status_code == 200
    assert (await owner.delete(f"/api/sessions/{c_sid}")).status_code == 200

    # live-status 过滤：collab2 在跑的会话不能泄露给 collab
    hub = env["app"].state.hub
    hub.running.add(c2_sid)
    try:
        ls = [x["session_id"] for x in (await collab.get("/api/sessions/live-status")).json()["sessions"]]
        assert c2_sid not in ls
        ls2 = [x["session_id"] for x in (await collab2.get("/api/sessions/live-status")).json()["sessions"]]
        assert c2_sid in ls2
    finally:
        hub.running.discard(c2_sid)

    # 删除自有会话同样生效
    d_sid = (await collab.post("/api/sessions", json={"workspace_id": wid})).json()["id"]
    assert (await collab.delete(f"/api/sessions/{d_sid}")).status_code == 200


async def test_revoked_collaborator_loses_own_session_immediately(env):
    """撤销共享后被撤销者对自有独立会话也不再有访问权（share 校验先于创建者身份）。"""
    owner, collab = env["owner"], env["collab"]
    sid = (await collab.post("/api/sessions", json={"workspace_id": env["wid"]})).json()["id"]
    assert (await collab.get(f"/api/sessions/{sid}")).status_code == 200
    r = await owner.delete(f"/api/apps/{env['aid']}/share/{env['ids']['collab']}")
    assert r.status_code == 200
    assert (await collab.get(f"/api/sessions/{sid}")).status_code == 404
    assert (await collab.get(f"/api/sessions/{sid}/messages")).status_code == 404
    assert (await collab.post(f"/api/sessions/{sid}/attachments", params={"filename": "a.png"},
                              content=b"\x89PNG\r\n\x1a\n", headers={"content-type": "image/png"}
                              )).status_code == 404


async def test_delete_session_cleans_all_uploader_attachment_dirs(env):
    """多人续聊同一会话：删除会话要清所有上传者 uid 名下的附件目录（ADR-0102）。"""
    owner, collab, ids = env["owner"], env["collab"], env["ids"]
    sid = (await collab.post("/api/sessions", json={"workspace_id": env["wid"]})).json()["id"]
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    for client in (collab, owner):
        r = await client.post(f"/api/sessions/{sid}/attachments", params={"filename": "p.png"},
                              content=png, headers={"content-type": "image/png"})
        assert r.status_code == 201, r.text
    dirs = [env["data_dir"] / "users" / str(ids[k]) / "chat_uploads" / str(sid)
            for k in ("collab", "owner")]
    assert all(d.is_dir() for d in dirs)
    assert (await collab.delete(f"/api/sessions/{sid}")).status_code == 200
    assert not any(d.exists() for d in dirs)


async def test_memory_api_shared_workspace_for_collaborator(env):
    """票 002：记忆 API 归属闸改为工作区可见性——被共享者可 CRUD，陌生人 404。"""
    collab, collab2, stranger = env["collab"], env["collab2"], env["stranger"]
    url = f"/api/workspaces/{env['wid']}/memory"
    r = await collab.post(url, json={"type": "preference", "content": "导出统一走 pandas"})
    assert r.status_code == 201, r.text
    mid = r.json()["id"]
    assert (await collab.get(url)).status_code == 200
    assert (await collab2.get(url)).json()[0]["id"] == mid
    assert (await collab.patch(f"{url}/{mid}", json={"content": "改成 csv"})).status_code == 200
    assert (await collab2.delete(f"{url}/{mid}")).status_code == 200
    assert (await stranger.get(url)).status_code == 404
    assert (await stranger.post(url, json={"type": "preference", "content": "x"})).status_code == 404
