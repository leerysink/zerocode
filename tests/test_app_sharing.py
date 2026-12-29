# tests/test_app_sharing.py
"""共享授权与角色权限矩阵（规格 2026-11-16 §5.1/§5.3/§5.6）。

本文件靶心：
- 共享 CRUD 与状态码口径：自共享 400 / 重复共享 409 / 未知用户 404 / 未共享 404；
- 被共享者经 `get_app_for_user` 拿到 collaborator——自有列表不混排、共享给我带
  owner_nickname 与 role、详情带 role；
- 预览/观测面（Ticket 003）对被共享者放行；尚未开放的面（prod、移动端、DB、发布、删除等）
  一律 403（后续票逐条放行，放行时把对应行从 FENCED 移出并补正向断言）。

Docker 全部替身（与 test_app_access 同款）：本文件验判权与状态码，不碰真栈。
"""
import asyncio

import pytest
from sqlalchemy import text

import app.api.apps as apps_api
import app.deploy.engine as eng_mod
import app.deploy.mpruntime as mpruntime_mod
import app.deploy.prod as prod_mod
from app.deploy import ports, provision, sqlrun

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _stub_docker(monkeypatch):
    """平台启动清理与全部起停/发布引擎收成替身（Docker 不在靶内）。"""
    async def _noop(*args, **kwargs):
        return None

    async def _docker(*args, **kwargs):
        return 0, ""

    async def _stacks(slug):
        return []

    async def _prod_status(*args, **kwargs):
        return {"status_prod": "stopped", "compose_ps": "", "domain": ""}

    async def _egress(*args, **kwargs):
        return ""

    monkeypatch.setattr(eng_mod, "cleanup_orphans", _noop)
    monkeypatch.setattr(eng_mod, "stop_all_dev_on_exit", _noop)
    monkeypatch.setattr(eng_mod, "preflight_docker", _noop)
    monkeypatch.setattr(eng_mod, "start_dev", _noop)
    monkeypatch.setattr(eng_mod, "stop_dev", _noop)
    monkeypatch.setattr(eng_mod, "restart_dev", _noop)
    monkeypatch.setattr(eng_mod, "docker", _docker)
    monkeypatch.setattr(eng_mod, "down_app_stacks", _stacks)
    monkeypatch.setattr(provision, "ensure_zcnet", _noop)
    monkeypatch.setattr(sqlrun, "build_if_missing", _noop)
    monkeypatch.setattr(prod_mod, "preflight_docker", _noop)
    monkeypatch.setattr(prod_mod, "publish", _noop)
    monkeypatch.setattr(prod_mod, "rollback", _noop)
    monkeypatch.setattr(prod_mod, "prod_start", _noop)
    monkeypatch.setattr(prod_mod, "prod_stop", _noop)
    monkeypatch.setattr(prod_mod, "prod_restart", _noop)
    monkeypatch.setattr(prod_mod, "prod_status", _prod_status)
    # /mobile 的 readiness 会探测公网出口 IP（10s 超时）：与 Docker 同理收成替身
    monkeypatch.setattr(mpruntime_mod, "egress_ip", _egress)
    monkeypatch.setattr(apps_api, "_run_sqlchange", _noop)
    monkeypatch.setattr(apps_api, "_reset_dev", _noop)


async def _plant(owner, owner_id: int, root, *, slug="shareapp", stack="vue3-fastapi",
                 scale="small") -> int:
    """直插 workspace + app_project（判权靶心，不烧创建链）。"""
    sf = owner.app.state.session_factory
    async with sf() as s:
        prod_port, dev_port = await ports.allocate_pair(s)
        wid = (await s.execute(text(
            "INSERT INTO workspace (name, root_path, owner_user_id) "
            "VALUES (:n, :p, :o) RETURNING id"),
            {"n": "共享工作区", "p": str(root), "o": owner_id})).scalar()
        aid = (await s.execute(text(
            "INSERT INTO app_project (workspace_id, name, slug, scale, stack, prod_port, "
            "dev_port, owner_user_id) "
            "VALUES (:w, :n, :sl, :sc, :st, :pp, :dp, :o) RETURNING id"),
            {"w": wid, "n": "共享应用", "sl": slug, "sc": scale, "st": stack,
             "pp": prod_port, "dp": dev_port, "o": owner_id})).scalar()
        await s.commit()
    return aid


@pytest.fixture
async def env(app_, tmp_path, monkeypatch):
    """三账号：创始人 / 所有者（非创始人） / 被共享者。

    「陌生人」用创始人充当：创始人只有指标与 DB 域的既有 bypass，详情/共享面仍走
    同一条 404——这同时钉住「bypass 没有被共享改动扩散」。
    """
    from httpx import AsyncClient, ASGITransport

    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path / "data"))
    from tests.conftest import mint_invite

    clients = {}
    for i, name in enumerate(("share-founder", "share-owner", "share-collab")):
        c = AsyncClient(transport=ASGITransport(app=app_), base_url="http://t")
        body = {"nickname": name, "password": "pw-" + name}
        if i:
            # 首位免码自举、其余凭码（ADR-0069）：逐枚现签，签发者要等第一号落地才存在
            body["invite_code"] = (await mint_invite(app_))[0]
        r = await c.post("/api/auth/register", json=body)
        assert r.status_code == 200, r.text
        c.app = app_
        clients[name] = c
    founder, owner, collab = (clients["share-founder"], clients["share-owner"],
                              clients["share-collab"])
    me = {k: (await c.get("/api/auth/me")).json()
          for k, c in (("founder", founder), ("owner", owner), ("collab", collab))}
    assert me["founder"]["is_founder"] is True and me["owner"]["is_founder"] is False

    root = tmp_path / "ws"
    root.mkdir()
    aid = await _plant(owner, me["owner"]["id"], root)

    async def _skip(*args, **kwargs):
        return "skipped"

    for builder in (app_.state.apk_builder, app_.state.mp_builder):
        monkeypatch.setattr(builder, "enqueue", _skip)

    yield {
        "app": app_, "founder": founder, "owner": owner, "collab": collab,
        "founder_id": me["founder"]["id"], "owner_id": me["owner"]["id"],
        "collab_id": me["collab"]["id"], "aid": aid, "root": root,
    }
    for c in clients.values():
        await c.aclose()


async def _share(env) -> None:
    r = await env["owner"].post(f"/api/apps/{env['aid']}/share",
                                json={"user_id": env["collab_id"]})
    assert r.status_code == 201, r.text


async def test_share_grant_list_and_revoke_roundtrip(env):
    """S1/S2/S6：共享 → 出现在「共享给我」→ 撤销 → 消失；自有列表不混排。"""
    owner, collab, aid = env["owner"], env["collab"], env["aid"]

    own = (await owner.get("/api/apps")).json()
    assert [a["id"] for a in own] == [aid]
    assert own[0]["role"] == "owner" and "pending_publish" not in own[0]
    assert (await collab.get("/api/apps")).json() == []
    assert (await collab.get("/api/apps/shared")).json() == []
    assert (await owner.get(f"/api/apps/{aid}/share")).json() == {
        "members": [], "pending_request": None}

    await _share(env)

    shared = (await collab.get("/api/apps/shared")).json()
    assert len(shared) == 1
    item = shared[0]
    assert item["id"] == aid and item["role"] == "collaborator"
    assert item["owner_nickname"] == "share-owner"
    assert "pending_publish" not in item and "publish_request" not in item
    assert item["preview_url"] and "prod_url" in item          # 与 list_apps 同形状
    assert (await collab.get("/api/apps")).json() == []        # 不混进自有列表

    detail = (await collab.get(f"/api/apps/{aid}")).json()
    assert detail["role"] == "collaborator"
    assert (await owner.get(f"/api/apps/{aid}")).json()["role"] == "owner"

    members = (await owner.get(f"/api/apps/{aid}/share")).json()["members"]
    assert [(m["user_id"], m["nickname"]) for m in members] == [
        (env["collab_id"], "share-collab")]

    r = await owner.delete(f"/api/apps/{aid}/share/{env['collab_id']}")
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert (await collab.get("/api/apps/shared")).json() == []
    assert (await collab.get(f"/api/apps/{aid}")).status_code == 404


async def test_share_crud_guards(env):
    """S1/S13：自共享 400、重复 409、未知用户 404、未共享 404、owner 自退 404、
    被共享者自退后立即失效；共享管理端点对被共享者 403。"""
    owner, collab, aid = env["owner"], env["collab"], env["aid"]

    r = await owner.post(f"/api/apps/{aid}/share", json={"user_id": env["owner_id"]})
    assert r.status_code == 400 and "自己" in r.json()["detail"]
    r = await owner.post(f"/api/apps/{aid}/share", json={"user_id": 999999})
    assert r.status_code == 404 and "用户不存在" in r.json()["detail"]
    r = await owner.delete(f"/api/apps/{aid}/share/{env['collab_id']}")
    assert r.status_code == 404                              # 未共享
    r = await owner.post(f"/api/apps/{aid}/share/leave")
    assert r.status_code == 404                              # 所有者没有共享行

    await _share(env)
    r = await owner.post(f"/api/apps/{aid}/share", json={"user_id": env["collab_id"]})
    assert r.status_code == 409                              # 重复共享

    # S5：被共享者调任何共享管理端点 → 403
    assert (await collab.get(f"/api/apps/{aid}/share")).status_code == 403
    assert (await collab.post(f"/api/apps/{aid}/share",
                              json={"user_id": env["collab_id"]})).status_code == 403
    assert (await collab.delete(f"/api/apps/{aid}/share/{env['collab_id']}")).status_code == 403

    # S13：主动退出 → 立即失效；再退 404
    r = await collab.post(f"/api/apps/{aid}/share/leave")
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert (await collab.get(f"/api/apps/{aid}")).status_code == 404
    assert (await collab.post(f"/api/apps/{aid}/share/leave")).status_code == 404
    assert (await owner.get(f"/api/apps/{aid}/share")).json()["members"] == []


# 尚未开放的应用面（后续票逐条移出）：(method, path, kwargs)
# 指标 current/history 与 db/* 不在此列：创始人对它们有既有 bypass（200），
# 不在「陌生人 404」的断言形状里；被共享者的口径由专门的用例覆盖。
FENCED = [
    ("patch", "", {"json": {"name": "改名"}}),
    ("delete", "", None),
]


def _pub(tc, hub, aid, ev):
    """hub 的队列是 loop 仿的：投递必须发生在 app 那一侧的事件循环里。
    从测试自己的 loop 直接 publish，接收方唤不醒，只能等到保活 ping（表现成「帧全丢了」）。"""
    tc.portal.call(hub.publish, aid, ev)


def _next_frame(ws, limit=30):
    """跳过保活 ping 取下一帧业务事件；超过 limit 说明这条连接上根本没有业务帧到达。"""
    for _ in range(limit):
        ev = ws.receive_json()
        if ev.get("type") != "ping":
            return ev
    raise AssertionError("只收到保活 ping，没有业务帧")


async def test_ws_deploy_shows_prod_stream_to_collaborator(env, monkeypatch):
    """ADR-0102 / 票 006：被共享者的部署事件流也收 prod 侧帧（与 REST prod 日志同口径）。"""
    from fastapi.testclient import TestClient
    import app.api.deploy_ws as ws_api
    monkeypatch.setattr(ws_api, "_KEEPALIVE", 0.05)     # ping 变密，但判据不依赖它
    await _share(env)
    app_, collab, aid = env["app"], env["collab"], env["aid"]
    with TestClient(app_) as tc:
        # hub 必须在 with 里取：lifespan 启动会重建 app.state.deploy_hub，早拿会发到旧实例上
        hub = tc.app.state.deploy_hub
        tc.cookies.set("zc_actor", collab.cookies.get("zc_actor"))
        with tc.websocket_connect(f"/ws/deploy/{aid}") as ws:
            assert ws.receive_json()["type"] == "hello"
            _pub(tc, hub, aid, {"app_id": aid, "type": "runtime_log", "env": "prod", "line": "prod 步骤"})
            _pub(tc, hub, aid, {"app_id": aid, "type": "prod_status", "status": "running"})
            _pub(tc, hub, aid, {"app_id": aid, "type": "build_log", "line": "mvn package"})
            _pub(tc, hub, aid, {"app_id": aid, "type": "migrate_result", "env": "prod", "ok": True})
            assert [_next_frame(ws)["type"] for _ in range(4)] == [
                "runtime_log", "prod_status", "build_log", "migrate_result"]


async def test_ws_deploy_keeps_prod_stream_for_owner(env, monkeypatch):
    """反向：所有者同一条连接照样收得到 prod 帧（过滤只按角色，不是把 prod 流整条掐掉）。"""
    from fastapi.testclient import TestClient
    import app.api.deploy_ws as ws_api
    monkeypatch.setattr(ws_api, "_KEEPALIVE", 0.05)
    await _share(env)
    app_, owner, aid = env["app"], env["owner"], env["aid"]
    with TestClient(app_) as tc:
        hub = tc.app.state.deploy_hub
        tc.cookies.set("zc_actor", owner.cookies.get("zc_actor"))
        with tc.websocket_connect(f"/ws/deploy/{aid}") as ws:
            assert ws.receive_json()["type"] == "hello"
            _pub(tc, hub, aid, {"app_id": aid, "type": "runtime_log", "env": "prod", "line": "prod 步骤"})
            _pub(tc, hub, aid, {"app_id": aid, "type": "prod_status", "status": "running"})
            _pub(tc, hub, aid, {"app_id": aid, "type": "build_log", "line": "mvn package"})
            assert [_next_frame(ws)["type"] for _ in range(3)] == [
                "runtime_log", "prod_status", "build_log"]


@pytest.mark.parametrize("method, suffix, kwargs", FENCED,
                         ids=[f"{m} {s or '/'}" for m, s, _ in FENCED])
async def test_fenced_app_endpoints_403_for_collaborator_404_for_stranger(env, method, suffix, kwargs):
    """S15/S16（本票口径）：被共享者看得见应用，但未放行的动作 403；陌生人仍 404。

    403 是「已可见但无权」的诚实口径（规格 §5.6）；404 继续藏存在性。
    """
    await _share(env)
    aid = env["aid"]
    r = await getattr(env["collab"], method)(f"/api/apps/{aid}{suffix}", **(kwargs or {}))
    assert r.status_code == 403, (method, suffix, r.text)
    assert "仅应用所有者" in r.json()["detail"]
    r = await getattr(env["founder"], method)(f"/api/apps/{aid}{suffix}", **(kwargs or {}))
    assert r.status_code == 404, (method, suffix, r.text)


async def _drain_dev_task(app, aid: int) -> None:
    """等后台替身跑完再下一步：_spawn 的同应用互斥会按「还在跑」409，done 回调经
    call_soon 排队——让 loop 转一圈，句柄才真正出表。"""
    task = app.state.dev_tasks.get(aid)
    if task is not None:
        await task
    await asyncio.sleep(0)


async def test_collaborator_can_run_and_observe_dev(env):
    """S7/S9：被共享者能起停/重启 dev、读状态/地址/预览日志、发布历史、
    迁移清单/记账与指标；summary 显式并集把共享应用算进来。"""
    await _share(env)
    collab, app, aid = env["collab"], env["app"], env["aid"]

    assert (await collab.get(f"/api/apps/{aid}/urls")).status_code == 200
    st = await collab.get(f"/api/apps/{aid}/dev/status")
    assert st.status_code == 200 and "status_dev" in st.json()
    lg = await collab.get(f"/api/apps/{aid}/logs/dev")
    assert lg.status_code == 200 and "lines" in lg.json()
    # 分段可见性由服务端权威给出（前端不自己猜 role）：被共享者只有 dev 一路
    assert lg.json()["envs"] == ["dev", "prod"]

    for action in ("start", "stop", "restart"):
        r = await collab.post(f"/api/apps/{aid}/dev/{action}")
        assert r.status_code == 202, (action, r.text)
        await _drain_dev_task(app, aid)

    assert (await collab.get(f"/api/apps/{aid}/records")).json() == []
    assert (await collab.get(f"/api/apps/{aid}/sqlchange/files")).json() == []
    assert (await collab.get(f"/api/apps/{aid}/sqlchange/records")).json() == []
    assert (await collab.get(f"/api/apps/{aid}/metrics/current")).status_code == 200
    assert (await collab.get(f"/api/apps/{aid}/metrics/history",
                             params={"window": "1h"})).status_code == 200
    summary = (await collab.get("/api/apps/metrics/summary")).json()
    assert [it["app_id"] for it in summary["items"]] == [aid]


async def test_collaborator_can_manage_prod_and_rebuild_apk(env):
    """S11：被共享者可启停/重启 prod、看 prod 状态；移动弹框只读可见、APK 可重打，
    而图标覆盖与小程序写入口仍 403（UI 由 AppsView/MobileModal 测试钉住）。"""
    await _share(env)
    mob_root = env["root"] / "mob"
    mob_root.mkdir()
    mob_aid = await _plant(env["owner"], env["owner_id"], mob_root, slug="sharemob",
                           stack="vue3-springboot-mobile", scale="large")
    r = await env["owner"].post(f"/api/apps/{mob_aid}/share",
                                json={"user_id": env["collab_id"]})
    assert r.status_code == 201, r.text
    collab, app, aid = env["collab"], env["app"], env["aid"]

    for action in ("start", "stop", "restart"):
        r = await collab.post(f"/api/apps/{aid}/prod/{action}")
        assert r.status_code == 202, (action, r.text)
        await _drain_dev_task(app, aid)
    st = await collab.get(f"/api/apps/{aid}/prod/status")
    assert st.status_code == 200 and "status_prod" in st.json()

    mob = await collab.get(f"/api/apps/{mob_aid}/mobile")
    assert mob.status_code == 200, mob.text
    assert mob.json()["h5_url"] and "apk" in mob.json()
    icon = await collab.get(f"/api/apps/{mob_aid}/mobile/icon")
    assert icon.status_code == 200 and icon.headers["content-type"].startswith("image/svg")
    # 预览码只读接口放行（尚未生成 → 404，而不是权限 403）
    assert (await collab.get(f"/api/apps/{mob_aid}/mobile/miniprogram/preview")
            ).status_code == 404
    # 停炉时重打被业务闸门挡住（409），说明权限闸已放行
    r = await collab.post(f"/api/apps/{mob_aid}/mobile/apk/rebuild")
    assert r.status_code == 409, r.text
    async with app.state.session_factory() as s:
        await s.execute(text("UPDATE app_project SET status_prod='running' WHERE id=:i"),
                        {"i": mob_aid})
        await s.commit()
    r = await collab.post(f"/api/apps/{mob_aid}/mobile/apk/rebuild")
    assert r.status_code == 202 and r.json()["ok"] is True, r.text


async def test_collaborator_can_edit_files_but_not_open_folder(env, monkeypatch):
    """S9（文件部分）+ 票 004：树/单层/读/下载放行；保存与源码回滚开放；
    打开工程目录仍 403；deploy/ 围栏不因共享放宽。

    `GET /workspaces` 带 role，是整页工作台刷新后仍能判角色的来源（规格 §5.3）。
    """
    import app.api.files as files_api

    await _share(env)
    root = env["root"]
    (root / "app.json").write_text('{"schema": "zc-app/1"}', encoding="utf-8")
    (root / "README.md").write_text("hello", encoding="utf-8")
    (root / "deploy").mkdir()
    (root / "deploy" / ".env").write_text("SECRET=1", encoding="utf-8")
    sf = env["app"].state.session_factory
    async with sf() as s:
        wid = (await s.execute(text(
            "SELECT workspace_id FROM app_project WHERE id=:i"),
            {"i": env["aid"]})).scalar()
    collab, owner, founder = env["collab"], env["owner"], env["founder"]

    # 列表带角色：自有 → owner，被共享 → collaborator
    assert [(w["id"], w["role"]) for w in (await owner.get("/api/workspaces")).json()] == [
        (wid, "owner")]
    assert [(w["id"], w["role"]) for w in (await collab.get("/api/workspaces")).json()] == [
        (wid, "collaborator")]

    # 读面放行；deploy/ 照旧隐藏、读禁
    tree = (await collab.get(f"/api/fs/tree?workspace_id={wid}")).json()
    names = [n["name"] for n in tree]
    assert "README.md" in names and "deploy" not in names
    ls = (await collab.get("/api/fs/ls", params={"workspace_id": wid, "path": ""})).json()
    assert "README.md" in [e["name"] for e in ls["entries"]]
    read = await collab.get("/api/files/read",
                            params={"workspace_id": wid, "path": "README.md"})
    assert read.status_code == 200 and read.json()["content"] == "hello"
    dl = await collab.get("/api/fs/download",
                          params={"workspace_id": wid, "path": "README.md"})
    assert dl.status_code == 200 and dl.text == "hello"
    assert (await collab.get("/api/files/read",
                             params={"workspace_id": wid, "path": "deploy/.env"})
            ).status_code == 403

    # 写面开放（票 004）：被共享者可保存；系统资源管理器仍仅所有者
    launched = []
    monkeypatch.setattr(files_api, "open_in_file_manager", lambda p: launched.append(p))
    r = await collab.put("/api/files/save",
                         json={"workspace_id": wid, "path": "README.md", "content": "collab edit"})
    assert r.status_code == 200, r.text
    assert (root / "README.md").read_text(encoding="utf-8") == "collab edit"
    r = await collab.post("/api/fs/open-folder", json={"workspace_id": wid})
    assert r.status_code == 403 and launched == []
    # deploy/ 保护不因开放保存而放宽
    assert (await collab.put("/api/files/save", json={
        "workspace_id": wid, "path": "app.json", "content": "{}"})).status_code == 403

    # 所有者行为不变；创始人没有文件域 bypass，与不可见同口径 404
    assert (await owner.put("/api/files/save", json={
        "workspace_id": wid, "path": "README.md", "content": "owner edit"})).status_code == 200
    assert (await founder.get("/api/fs/ls",
                              params={"workspace_id": wid, "path": ""})).status_code == 404


async def test_collaborator_db_can_write_and_audit_actor(env):
    """S10 + 票 005（ADR-0102）：审计/表/结构/数据与写/DDL/批量均放行；
    写操作照常落审计且 actor_user_id = 当前账号。"""
    from types import SimpleNamespace

    from sqlalchemy.ext.asyncio import create_async_engine

    from app.deploy import provision
    from app.services import db_admin_service as dbsvc

    await _share(env)
    sf = env["app"].state.session_factory
    cred = await provision.provision_env(sf, "shareapp", "dev")
    eng = create_async_engine(
        dbsvc.target_engine_url(SimpleNamespace(app=env["app"]), cred))
    try:
        async with eng.begin() as conn:
            await conn.exec_driver_sql(
                "CREATE TABLE IF NOT EXISTS widgets (id int primary key, name text)")
            await conn.exec_driver_sql(
                "INSERT INTO widgets VALUES (1, 'alpha') ON CONFLICT (id) DO NOTHING")
        aid, collab, owner = env["aid"], env["collab"], env["owner"]

        # 读面：审计、表清单、结构、数据
        tables = await collab.get(f"/api/apps/{aid}/db/dev/tables")
        assert tables.status_code == 200, tables.text
        assert "widgets" in [t["name"] for t in tables.json()["tables"]]
        assert (await collab.get(
            f"/api/apps/{aid}/db/dev/tables/widgets/schema")).status_code == 200
        data = await collab.get(f"/api/apps/{aid}/db/dev/tables/widgets/data")
        assert data.status_code == 200 and data.json()["rows"][0]["name"] == "alpha"
        assert (await collab.get(f"/api/apps/{aid}/db/audit")).status_code == 200

        # 写面全开：INSERT / UPDATE / 混合批次 / DDL 都成功
        r = await collab.post(f"/api/apps/{aid}/db/dev/sql",
                              json={"sql": "INSERT INTO widgets VALUES (2, 'b')"})
        assert r.status_code == 200, r.text
        r = await collab.post(f"/api/apps/{aid}/db/dev/sql",
                              json={"sql": "UPDATE widgets SET name='x' WHERE id=2"})
        assert r.status_code == 200, r.text
        r = await collab.post(f"/api/apps/{aid}/db/dev/sql/batch",
                              json={"statements": ["SELECT 1", "DELETE FROM widgets WHERE id=1"]})
        assert r.status_code == 200, r.text
        assert [x["status"] for x in r.json()["results"]] == ["ok", "ok"]
        r = await collab.post(f"/api/apps/{aid}/db/dev/sql",
                              json={"sql": "CREATE TABLE tmp_c (id int)"})
        assert r.status_code == 200, r.text
        r = await collab.post(f"/api/apps/{aid}/db/dev/sql",
                              json={"sql": "DROP TABLE tmp_c"})
        assert r.status_code == 200, r.text

        # 审计留痕操作者是当前账号（非应用所有者）
        async with sf() as s:
            actor_id = (await s.execute(text(
                "SELECT actor_user_id FROM db_operation_log WHERE app_id=:a "
                "ORDER BY id DESC LIMIT 1"), {"a": aid})).scalar()
        assert actor_id == env["collab_id"]

        # 数据真实变更：只剩 row 2（name 被 UPDATE 成 x）
        data = await owner.get(f"/api/apps/{aid}/db/dev/tables/widgets/data")
        assert [row["name"] for row in data.json()["rows"]] == ["x"]

        # 所有者写路径完全不变
        r = await owner.post(f"/api/apps/{aid}/db/dev/sql",
                             json={"sql": "INSERT INTO widgets VALUES (3, 'gamma')"})
        assert r.status_code == 200 and r.json()["affected"] == 1
    finally:
        await eng.dispose()
        await provision.drop_env(sf, "shareapp", "dev")


async def test_collaborator_can_manage_sqlchange_and_reset_dev(env):
    """票 005：sqlchange apply / scaffold-backfill / dev reset 放行（不再 403）。"""
    await _share(env)
    collab, app, aid = env["collab"], env["app"], env["aid"]
    for suffix in ("sqlchange/apply", "dev/reset"):
        r = await collab.post(f"/api/apps/{aid}/{suffix}")
        assert r.status_code == 202, (suffix, r.text)
        await _drain_dev_task(app, aid)
    r = await collab.post(f"/api/apps/{aid}/sqlchange/scaffold-backfill")
    assert r.status_code not in (401, 403, 404), r.text


async def test_collaborator_reads_chat_history_but_cannot_write(env):
    """S8（历史半边）+ 票 001：会话列表/详情/消息/变更/附件读取放行；
    对所有者会话仍 watch 只读（改名/切模型/删会话/上传 403）；自己的独立会话 full 可写；
    陌生人仍 404。

    会话与消息直插（写链不在本票靶内）：这里只验「能读」和「写着被拒」，
    所有者的写行为保持原样。"""
    await _share(env)
    owner, collab, founder, aid = env["owner"], env["collab"], env["founder"], env["aid"]
    sf = env["app"].state.session_factory
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    async with sf() as s:
        wid = (await s.execute(text(
            "SELECT workspace_id FROM app_project WHERE id=:i"), {"i": aid})).scalar()
        sid = (await s.execute(text(
            "INSERT INTO chat_session (workspace_id, title) VALUES (:w, '所有者的会话') "
            "RETURNING id"), {"w": wid})).scalar()
        await s.execute(text(
            "INSERT INTO message (session_id, seq, role, content) VALUES (:s, 1, 'user', '你好')"),
            {"s": sid})
        cid = (await s.execute(text(
            "INSERT INTO file_change (session_id, path, action, diff) "
            "VALUES (:s, 'a.py', 'edit', '题面') RETURNING id"), {"s": sid})).scalar()
        await s.commit()

    # 附件由所有者正常上传（顺带证明上传链本身没被共享改动）
    r = await owner.post(f"/api/sessions/{sid}/attachments", params={"filename": "p.png"},
                         content=png, headers={"content-type": "image/png"})
    assert r.status_code == 201, r.text
    att_id = r.json()["id"]

    # 读面：列表/详情/消息/变更/附件
    sessions = (await collab.get("/api/sessions", params={"workspace_id": wid})).json()
    assert [x["id"] for x in sessions] == [sid]
    detail = await collab.get(f"/api/sessions/{sid}")
    assert detail.status_code == 200 and detail.json()["title"] == "所有者的会话"
    msgs = (await collab.get(f"/api/sessions/{sid}/messages")).json()
    assert [m["content"] for m in msgs] == ["你好"]
    assert (await collab.get(f"/api/sessions/{sid}/file-changes")).json()[0]["path"] == "a.py"
    assert (await collab.get(
        f"/api/sessions/{sid}/file-changes/{cid}")).status_code == 200
    att = await collab.get(f"/api/attachments/{att_id}")
    assert att.status_code == 200 and att.content == png

    # 写面：对所有者会话仍 403（被共享者看得见但 watch 只读，ADR-0102）
    r = await collab.patch(f"/api/sessions/{sid}", json={"title": "改名"})
    assert r.status_code == 403 and "共享旁观为只读" in r.json()["detail"]
    r = await collab.patch(f"/api/sessions/{sid}/model", json={"model_config_id": None})
    assert r.status_code == 403
    r = await collab.delete(f"/api/sessions/{sid}")
    assert r.status_code == 403
    r = await collab.post(f"/api/sessions/{sid}/attachments", params={"filename": "x.png"},
                          content=png, headers={"content-type": "image/png"})
    assert r.status_code == 403 and "共享旁观为只读" in r.json()["detail"]
    # 自己的独立会话 full 可写（票 001）
    r = await collab.post("/api/sessions", json={"workspace_id": wid})
    assert r.status_code == 200, r.text
    own_sid = r.json()["id"]
    assert r.json()["access"] == "full"
    r = await collab.post(f"/api/sessions/{own_sid}/attachments", params={"filename": "own.png"},
                          content=png, headers={"content-type": "image/png"})
    assert r.status_code == 201, r.text
    assert (await collab.patch(f"/api/sessions/{own_sid}", json={"title": "自有改名"})).status_code == 200
    async with sf() as s:
        still = (await s.execute(text(
            "SELECT title FROM chat_session WHERE id=:i"), {"i": sid})).scalar()
    assert still == "所有者的会话"
    assert (await owner.patch(f"/api/sessions/{sid}", json={"title": "所有者改名"})
            ).status_code == 200

    # 陌生人（创始人）仍 404：会话可见性没有被共享放大
    assert (await founder.get("/api/sessions", params={"workspace_id": wid})).status_code == 404
    assert (await founder.get(f"/api/sessions/{sid}/messages")).status_code == 404
    assert (await founder.get(f"/api/attachments/{att_id}")).status_code == 404


async def test_metrics_and_db_audit_open_to_collaborator(env):
    """观测面（003）与 DB 读面（006）：被共享者看指标与审计 200；
    创始人既有 bypass（200）不动（规格 §2.5）。"""
    await _share(env)
    aid = env["aid"]
    for suffix, kwargs in (("/metrics/current", None),
                           ("/metrics/history", {"params": {"window": "1h"}})):
        r = await env["collab"].get(f"/api/apps/{aid}{suffix}", **(kwargs or {}))
        assert r.status_code == 200, (suffix, r.text)
        r = await env["founder"].get(f"/api/apps/{aid}{suffix}", **(kwargs or {}))
        assert r.status_code == 200, (suffix, r.text)
    r = await env["collab"].get(f"/api/apps/{aid}/db/audit")
    assert r.status_code == 200, r.text
    assert (await env["founder"].get(f"/api/apps/{aid}/db/audit")).status_code == 200


async def test_founder_bypass_not_widened_to_sharing(env):
    """创始人只有指标/DB 的既有 bypass：共享列表为空、详情 404、不能共享或撤销。"""
    await _share(env)
    founder, aid = env["founder"], env["aid"]
    assert (await founder.get("/api/apps/shared")).json() == []
    assert (await founder.get(f"/api/apps/{aid}")).status_code == 404
    assert (await founder.get(f"/api/apps/{aid}/share")).status_code == 404
    r = await founder.delete(f"/api/apps/{aid}/share/{env['collab_id']}")
    assert r.status_code == 404


async def test_users_list_shape_and_guard(env, anon_client):
    """D7：全量昵称列表只暴露 id/nickname/is_founder，按昵称排序；未登录 401。"""
    r = await env["collab"].get("/api/users")
    assert r.status_code == 200, r.text
    users = r.json()
    assert [u["nickname"] for u in users] == ["share-collab", "share-founder", "share-owner"]
    assert all(set(u) == {"id", "nickname", "is_founder"} for u in users)
    assert [u["nickname"] for u in users if u["is_founder"]] == ["share-founder"]
    assert (await anon_client.get("/api/users")).status_code == 401


async def test_shared_list_owner_nickname_missing_when_app_deleted(env):
    """S20 的本票半程：删应用后共享关系随外键级联消失（重新插入不可能再命中）。"""
    await _share(env)
    sf = env["app"].state.session_factory
    async with sf() as s:
        await s.execute(text("DELETE FROM app_project WHERE id=:i"), {"i": env["aid"]})
        await s.commit()
    assert (await env["collab"].get("/api/apps/shared")).json() == []
    async with sf() as s:
        n = (await s.execute(text("SELECT count(*) FROM app_share"))).scalar()
    assert n == 0


# ---------- 发布直通（ADR-0102，取代 ADR-0050 审批链） ----------

async def test_publish_direct_for_collaborator_and_approval_routes_gone(env):
    """票 006：被共享者直接发布（202）+ 审批链路由全下线（404）+ 列表无审批字段。"""
    await _share(env)
    collab, owner, aid = env["collab"], env["owner"], env["aid"]
    # 审批链路由已下线（POST/DELETE 未命中 API 由 SPA mount 回 405；GET 会 404）——都不是可用端点
    assert (await collab.post(f"/api/apps/{aid}/publish-requests")).status_code in (404, 405)
    assert (await owner.post(f"/api/apps/{aid}/publish-requests/1/approve")).status_code in (404, 405)
    assert (await owner.post(f"/api/apps/{aid}/publish-requests/1/reject",
                             json={"reason": "x"})).status_code in (404, 405)
    assert (await collab.delete(f"/api/apps/{aid}/publish-requests/1")).status_code in (404, 405)
    assert "pending_publish" not in (await owner.get("/api/apps")).json()[0]
    shared0 = (await collab.get("/api/apps/shared")).json()[0]
    assert "publish_request" not in shared0 and "pending_publish" not in shared0
    r = await collab.post(f"/api/apps/{aid}/publish", json={"force": False})
    assert r.status_code == 202, r.text
    await _drain_dev_task(env["app"], aid)
    r = await collab.post(f"/api/apps/{aid}/rollback",
                          json={"version": "b20260920123456"})
    assert r.status_code == 202, r.text
    await _drain_dev_task(env["app"], aid)


async def test_publish_chat_active_gate_applies_to_collaborator(env):
    """发布闸门同源：被共享者发布撞上活跃会话仍 409 chat_active，带 force 才放行。"""
    await _share(env)
    sf = env["app"].state.session_factory
    async with sf() as s:
        wid = (await s.execute(text(
            "SELECT workspace_id FROM app_project WHERE id=:i"), {"i": env["aid"]})).scalar()
        sid = (await s.execute(text(
            "INSERT INTO chat_session (workspace_id, title) VALUES (:w, '活会话') "
            "RETURNING id"), {"w": wid})).scalar()
        await s.commit()
    hub = env["app"].state.hub
    hub.running.add(sid)
    try:
        r = await env["collab"].post(f"/api/apps/{env['aid']}/publish", json={"force": False})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "chat_active"
        r = await env["collab"].post(f"/api/apps/{env['aid']}/publish", json={"force": True})
        assert r.status_code == 202, r.text
        await _drain_dev_task(env["app"], env["aid"])
    finally:
        hub.running.discard(sid)


# ---------- 撤销 / 退出收口（Ticket 010，S2/S13/S14） ----------

async def test_revoke_and_leave_lifecycle(env):
    """撤销/退出只回收访问权：会话与应用端点 404；重新共享恢复原有会话可见性；
    连接断开与运行中取消见 tests/test_ws.py（test_ws_revoke_*）。"""
    from httpx import AsyncClient, ASGITransport

    owner, collab, aid, app = env["owner"], env["collab"], env["aid"], env["app"]
    sf = app.state.session_factory
    other = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    try:
        from tests.conftest import mint_invite
        r = await other.post("/api/auth/register",
                             json={"nickname": "share-collab-2", "password": "pw2",
                                   "invite_code": (await mint_invite(app))[0]})
        assert r.status_code == 200, r.text
        other_id = (await other.get("/api/auth/me")).json()["id"]

        await _share(env)
        r = await owner.post(f"/api/apps/{aid}/share", json={"user_id": other_id})
        assert r.status_code == 201, r.text

        async with sf() as s:
            wid = (await s.execute(text(
                "SELECT workspace_id FROM app_project WHERE id=:i"), {"i": aid})).scalar()
            sid = (await s.execute(text(
                "INSERT INTO chat_session (workspace_id, title) VALUES (:w, '原有会话') "
                "RETURNING id"), {"w": wid})).scalar()
            await s.commit()
        assert (await collab.get(f"/api/sessions/{sid}/messages")).status_code == 200

        # 撤销 A：访问权立即失效：共享卡消失，应用/工作区/会话端点一律 404
        r = await owner.delete(f"/api/apps/{aid}/share/{env['collab_id']}")
        assert r.status_code == 200
        assert (await collab.get("/api/apps/shared")).json() == []
        assert (await collab.get(f"/api/apps/{aid}")).status_code == 404
        assert (await collab.get(f"/api/apps/{aid}/dev/status")).status_code == 404
        assert (await collab.get(f"/api/sessions/{sid}/messages")).status_code == 404

        # 重新共享：恢复原有会话可见性
        await _share(env)
        assert [x["id"] for x in (await collab.get("/api/apps/shared")).json()] == [aid]
        assert (await collab.get(f"/api/sessions/{sid}/messages")).status_code == 200

        # B 主动退出：访问权同刻失效
        r = await other.post(f"/api/apps/{aid}/share/leave")
        assert r.status_code == 200
        assert (await other.get("/api/apps/shared")).json() == []
    finally:
        await other.aclose()
