# tests/test_import_external_create.py
"""外部直连的导入创建（票 010-B / ADR-0083、ADR-0084）。

这条切片要钉的不是「能建出来」，而是**建的过程里平台没有碰过任何库**：
ADR-0083 的核心论点是「永不 DROP 外部实例」应该由**权限事实**保证而不是由 `if` 保证——
直连模式下平台拿到的就是目标库账号，压根没有建库删库的入口。所以这里最重要的两条是
「不调 `provision_env`」和「失败回滚时不调 `drop_env`」，两条都用变异测试的形状写：
把分派去掉，测试必须红。

另两条红线：`dev == prod` 在**任何副作用之前**被拒；口令不进 `app.json`。
"""
import io
import json
import zipfile

import pytest
from sqlalchemy import text

from app.deploy import externaldb, provision
from app.importer import probe as probe_mod
from app.services import app_service

APP_TXT = "from fastapi import FastAPI\napp = FastAPI()\n"


def good_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in {"app/main.py": APP_TXT,
                           "app/requirements.txt": "fastapi==0.115.0\n",
                           "app/Dockerfile": "FROM python:3.12-slim\nEXPOSE 8000\n",
                           "app/index.html": "<h1>x</h1>"}.items():
            zi = zipfile.ZipInfo(name)
            zi.external_attr = 0o644 << 16
            z.writestr(zi, data)
    buf.seek(0)
    return buf.read()


SERVICES = [{"name": "web", "context": "app", "expose": True, "build": "dockerfile",
             "container_port": 8000, "dev_mode": "build", "health": ["/"], "env": {}}]

DEV_CONN = {"host": "127.0.0.1", "port": 5433, "database": "cust_dev", "user": "cust_ro",
            "engine": "postgres", "container_host": "host.docker.internal"}
PROD_CONN = {"host": "127.0.0.1", "port": 5433, "database": "cust_prod", "user": "cust_rw",
             "engine": "postgres", "container_host": "host.docker.internal"}


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROCODE_IMPORT_STAGING", str(tmp_path / "staging"))
    probe_mod._PROBES.clear()
    yield
    probe_mod._PROBES.clear()


@pytest.fixture
def apps_root(tmp_path, monkeypatch):
    root = tmp_path / "apps"
    monkeypatch.setattr(app_service, "resolve_apps_root", lambda cfg: root)
    return root


async def probe_id(client):
    r = await client.post("/api/apps/import/probe",
                          files={"file": ("ext.zip", good_zip(), "application/zip")})
    assert r.status_code == 200, r.text
    return r.json()["probe_id"]


async def row_count(client):
    async with client.app.state.session_factory() as s:
        return (await s.execute(text("SELECT count(*) FROM app_project"))).scalar()


async def cred_keys(client, slug):
    async with client.app.state.session_factory() as s:
        rows = (await s.execute(text(
            "SELECT key FROM app_config WHERE key LIKE :p"),
            {"p": f"dbcred.{slug}.%"})).scalars().all()
    return sorted(rows)


def external_body(pid, *, dbs=None, passwords=None, slug="extimp", db_mode="external", **over):
    return {"probe_id": pid, "name": "外部直连", "slug": slug, "db_mode": db_mode,
            "services": SERVICES, "infra": [],
            "dbs": dbs if dbs is not None else {"dev": DEV_CONN, "prod": PROD_CONN},
            "db_passwords": passwords or {"dev": "pw-dev", "prod": "pw-prod"}, **over}


# ---- 平台不建库：分派的两半都要钉住 ----

async def test_external_import_never_provisions_a_database(client, apps_root, monkeypatch):
    async def never(*a, **kw):
        raise AssertionError("外部直连不该调 provision_env——平台没有建库这件事")
    monkeypatch.setattr(provision, "provision_env", never)
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=external_body(pid))
    assert r.status_code == 201, r.text
    try:
        assert (apps_root / "extimp" / "app.json").is_file()
    finally:
        await client.delete(f"/api/apps/{r.json()['id']}")


async def test_external_import_creates_empty_data_track_dirs(client, apps_root):
    """外部直连也必须有空的 schema/ 与 sqlchange/。

    ADR-0085 之后外部直连同样过迁移闸门，而闸门对缺目录是 fail-closed（退出码 2）；
    空目录才是一条不跑、退 0。缺了这两个目录，dev 预览连起都起不来——这条就是
    hdmx1 现场（2026-12-11）踩到的坑，别再让创建流程漏掉。
    """
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=external_body(pid))
    assert r.status_code == 201, r.text
    try:
        root = apps_root / "extimp"
        assert (root / "sqlchange").is_dir()
        assert not list((root / "sqlchange").iterdir())
        assert (root / "schema").is_dir()
        assert not list((root / "schema").iterdir())
    finally:
        await client.delete(f"/api/apps/{r.json()['id']}")


async def test_platform_mode_import_still_provisions(client, apps_root, monkeypatch):
    """反向半边：把 external 分派整块删掉也能让上一条变绿——所以这条必须存在。"""
    seen = []
    real = provision.provision_env

    async def spy(sf, slug, env):
        seen.append(env)
        return await real(sf, slug, env)
    monkeypatch.setattr(provision, "provision_env", spy)
    pid = await probe_id(client)
    r = await client.post("/api/apps/import",
                          json=external_body(pid, db_mode=None, dbs={}, passwords={},
                                             slug="plathimp"))
    assert r.status_code == 201, r.text
    assert seen == ["dev"], seen
    await client.delete(f"/api/apps/{r.json()['id']}")


async def test_rollback_never_drops_the_customer_database(client, apps_root, monkeypatch):
    """创建中途失败：删的是平台的登记，**不是客户的库**。这是 never-drop 的红线形状。"""
    calls = []

    async def spy_drop(sf, slug, env):
        calls.append((slug, env))
    monkeypatch.setattr(provision, "drop_env", spy_drop)

    from app.deploy import compose
    real = compose.ensure_deploy_files

    def boom(root, meta, creds, **kw):
        raise RuntimeError("渲染炸了")
    monkeypatch.setattr(compose, "ensure_deploy_files", boom)
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=external_body(pid, slug="extbad"))
    assert r.status_code >= 400, r.text
    monkeypatch.setattr(compose, "ensure_deploy_files", real)
    assert calls == [], f"外部实例上发生了 drop_env: {calls}"
    assert await cred_keys(client, "extbad") == []       # 登记要跟着回收
    assert not (apps_root / "extbad").exists()


# ---- 凭据走既有链，且带上地址 ----

async def test_creds_are_registered_with_the_target_address(client, apps_root, monkeypatch):
    """`db_query` 与操作台读的就是这份；没有 host/port 它们会连到平台实例上去。"""
    async def no_network(*a, **kw):
        return {"ok": True, "reason": None, "layer": "handshake", "message": "", "fix": None}
    monkeypatch.setattr(externaldb, "probe_all", no_network)
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=external_body(pid, slug="extcred"))
    assert r.status_code == 201, r.text
    app = r.json()
    try:
        cred = await provision.read_cred(client.app.state.session_factory, "extcred", "dev")
        assert cred["db"] == "cust_dev" and cred["user"] == "cust_ro"
        assert cred["password"] == "pw-dev"
        assert (cred["host"], cred["port"]) == ("127.0.0.1", 5433)
    finally:
        await client.delete(f"/api/apps/{app['id']}")


async def test_password_is_not_written_into_app_json(client, apps_root, monkeypatch):
    async def no_network(*a, **kw):
        return {"ok": True, "reason": None, "layer": "handshake", "message": "", "fix": None}
    monkeypatch.setattr(externaldb, "probe_all", no_network)
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=external_body(pid, slug="extsecre"))
    assert r.status_code == 201, r.text
    try:
        raw = (apps_root / "extsecre" / "app.json").read_text(encoding="utf-8")
        assert "pw-dev" not in raw and "pw-prod" not in raw
        meta = json.loads(raw)
        assert meta["db_mode"] == "external"
        assert meta["dbs"]["dev"]["database"] == "cust_dev"
    finally:
        await client.delete(f"/api/apps/{r.json()['id']}")


# ---- 同库即拒，且发生在任何副作用之前 ----

async def test_same_target_is_refused_before_any_side_effect(client, apps_root):
    same = {**PROD_CONN, "database": "cust_dev"}
    before = await row_count(client)
    pid = await probe_id(client)
    r = await client.post("/api/apps/import",
                          json=external_body(pid, dbs={"dev": DEV_CONN, "prod": same},
                                             slug="extsame"))
    assert r.status_code == 400, r.text
    assert "同一个库" in r.json()["detail"]
    assert await row_count(client) == before
    assert not (apps_root / "extsame").exists()
    assert await cred_keys(client, "extsame") == []


async def test_missing_connection_is_refused(client, apps_root):
    before = await row_count(client)
    pid = await probe_id(client)
    r = await client.post("/api/apps/import",
                          json=external_body(pid, dbs={"dev": DEV_CONN}, slug="exthalf"))
    assert r.status_code == 400, r.text
    assert "prod" in r.json()["detail"]
    assert await row_count(client) == before
    assert not (apps_root / "exthalf").exists()


# ---- 删除路径：外部库永不被 drop（规格红线 1）----

async def test_deleting_an_external_app_never_drops_a_database(client, apps_root, monkeypatch):
    """删除应用只删平台侧产物：那个库从来不是我们建的，也就永远不由我们删。

    与上面那条回滚用例合成红线的两半——**创建失败**与**用户主动删除**都不许走到 `drop_env`。
    """
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=external_body(pid, slug="extdel"))
    assert r.status_code == 201, r.text
    app_id = r.json()["id"]

    calls = []

    async def spy_drop(sf, slug, env):
        calls.append((slug, env))
    monkeypatch.setattr(provision, "drop_env", spy_drop)
    gone = await client.delete(f"/api/apps/{app_id}")
    assert gone.status_code in (200, 204), gone.text
    assert calls == [], f"删除路径上发生了 drop_env: {calls}"
    assert await cred_keys(client, "extdel") == []      # 登记随应用一起回收
    # 「什么还留着」那句话要说真话：留下的库是客户自己的名字，不是 `<slug>_dev`
    kept = gone.json()["kept"]
    assert kept["databases"] == ["cust_dev", "cust_prod"], kept
    assert kept["db_mode"] == "external", kept


# ---- 预检端点：向导在提交之前就要看到结果 ----

async def test_probe_connections_reports_both_sides(client, monkeypatch):
    seen = {}

    async def fake(conns, passwords, **kw):
        seen["conns"] = sorted(conns)
        seen["pw"] = dict(passwords)
        return {"ok": False, "reason": "auth", "layer": "handshake", "engine": "postgres",
                "message": "dev 侧的库预检没通过（口令不对）", "failed_envs": ["dev"],
                "failed_side": "host", "fix": "重填口令", "host": {}, "container": {}}
    monkeypatch.setattr(externaldb, "probe_all", fake)
    r = await client.post("/api/apps/import/probe-connections",
                          json={"dbs": {"dev": DEV_CONN, "prod": PROD_CONN},
                                "db_passwords": {"dev": "a", "prod": "b"}})
    assert r.status_code == 200, r.text
    assert r.json()["reason"] == "auth"
    assert seen["conns"] == ["dev", "prod"] and seen["pw"] == {"dev": "a", "prod": "b"}


async def test_probe_connections_refuses_a_bad_registration_without_any_network_call(
        client, monkeypatch):
    """同库这种判据不成立时，一次探测都不许发——它不是「探完再告诉你不行」。"""
    called = []

    async def boom(*a, **kw):
        called.append(1)
        return {}
    monkeypatch.setattr(externaldb, "probe_all", boom)
    same = {**PROD_CONN, "host": DEV_CONN["host"], "port": DEV_CONN["port"],
            "database": DEV_CONN["database"]}
    r = await client.post("/api/apps/import/probe-connections",
                          json={"dbs": {"dev": DEV_CONN, "prod": same},
                                "db_passwords": {"dev": "a", "prod": "b"}})
    assert r.status_code == 400, r.text
    assert "同一个库" in r.json()["detail"]
    assert called == []


async def test_probe_connections_is_read_only(client, monkeypatch):
    """预检不许留下任何平台侧产物：它是「探一下」，不是「建一半」。"""
    async def ok(conns, passwords, **kw):
        return {"ok": True, "reason": None, "layer": "handshake", "engine": "postgres",
                "message": "", "failed_envs": [], "failed_side": None, "fix": None,
                "host": {}, "container": {}}
    monkeypatch.setattr(externaldb, "probe_all", ok)
    before = await row_count(client)
    r = await client.post("/api/apps/import/probe-connections",
                          json={"dbs": {"dev": DEV_CONN, "prod": PROD_CONN},
                                "db_passwords": {"dev": "a", "prod": "b"}})
    assert r.status_code == 200, r.text
    assert await row_count(client) == before


# ---- 迁移入口：外部应用不能从平台侧被迁移（第三个入口，最容易漏的那个）----

async def test_sqlchange_apply_routes_an_external_app_to_the_platform_ledger(
        client, apps_root, monkeypatch):
    """面板上那个「执行迁移」是第三个入口，它必须和 start_dev / publish 走同一条分派。

    010-B 时这里是「直接拒」（迁移还没接线，跑起来会把台账写进客户的库）；
    010-C 接上线之后改成「接受，但走平台台账」。断言的是**没被悄悄送回存量那条路**——
    那条会把记账写进客户的库，正是 ADR-0083 决策 4 禁止的事。
    """
    async def no_network(*a, **kw):
        return {"ok": True, "reason": None, "layer": "handshake", "message": "", "fix": None}
    monkeypatch.setattr(externaldb, "probe_all", no_network)
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=external_body(pid, slug="extapply"))
    assert r.status_code == 201, r.text
    app = r.json()
    from app.api import apps as apps_api
    from app.deploy import sqlrun
    tried, done = [], []

    async def legacy(*a, **kw):
        tried.append("run_sqlchange")
        return {"ok": True, "code": 0, "log": ""}

    async def external(pl, *, app_dir, env, cred, on_log=None):
        tried.append("run_external_sqlchange")
        done.append({"app_id": pl.app_id, "host": pl.host, "port": pl.port, "env": env})
        return {"ok": True, "code": 0, "log": "OK V20261210_01_a.sql"}
    monkeypatch.setattr(sqlrun, "run_sqlchange", legacy)
    monkeypatch.setattr(sqlrun, "run_external_sqlchange", external)

    class Hub:
        def publish(self, app_id, payload):
            done.append(payload)

    try:
        await apps_api._run_sqlchange(client.app.state.session_factory, app, Hub())
        assert tried == ["run_external_sqlchange"], tried
        assert done[0]["host"] == DEV_CONN["container_host"], done[0]   # 容器视角那个地址
        assert done[0]["env"] == "dev" and done[0]["app_id"] == app["id"]
        assert any(isinstance(x, dict) and x.get("type") == "migrate_result" and x.get("ok")
                   for x in done), done                                  # 收口事件照发
    finally:
        await client.delete(f"/api/apps/{app['id']}")


async def test_password_shaped_key_in_the_registration_is_refused(client, apps_root):
    """换键名（`PASSWORD`）或塞整条 URL 都不许把口令带进工作区。"""
    before = await row_count(client)
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=external_body(
        pid, slug="extsneak",
        dbs={"dev": {**DEV_CONN, "PASSWORD": "sneak"}, "prod": PROD_CONN}))
    assert r.status_code == 400, r.text
    assert "口令" in r.json()["detail"]
    assert "sneak" not in r.json()["detail"]        # 报错文案也不回显
    assert await row_count(client) == before


# ---- 平台不提供「重建 dev 库」：那条链会 drop ----

async def test_dev_reset_refuses_an_external_app(client, apps_root, monkeypatch):
    async def no_network(*a, **kw):
        return {"ok": True, "reason": None, "layer": "handshake", "message": "", "fix": None}
    monkeypatch.setattr(externaldb, "probe_all", no_network)
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=external_body(pid, slug="extreset"))
    assert r.status_code == 201, r.text
    app_id = r.json()["id"]
    try:
        got = await client.post(f"/api/apps/{app_id}/dev/reset")
        assert got.status_code in (400, 409), got.text
        assert "不建库" in got.json()["detail"] or "重建" in got.json()["detail"]
    finally:
        await client.delete(f"/api/apps/{app_id}")
