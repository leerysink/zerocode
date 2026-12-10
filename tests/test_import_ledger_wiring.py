# tests/test_import_ledger_wiring.py
"""台账分派的接线（票 010-C）：读取侧与 `start_dev` 那条支路真的走对了没有。

判据函数自己有没有被测过是次要的——**调用点忘了传**才是这类分派最常见的死法，
而且死得很安静：面板显示「全都待执行」，Agent 报 pending=全部，迁移照样绿。
010-B 的审查就是被这一类漏项抓过一次（第三个迁移入口）。

`prod.publish` 那条分派不在这里测：它要穿透七步发布，替身成本高于收益；
它由 `.scratch/import_external_e2e.py` 的真栈发布来证（同一次运行里断言台账落在平台库）。
"""
import hashlib
import json
from pathlib import Path

import pytest

from app.deploy import engine, externaldb, sqlrun
from app.deploy.manifest import IMPORTED_STACK, SCHEMA_V2
from app.importer import probe as probe_mod
from app.services import app_service

GOOD = "CREATE TABLE IF NOT EXISTS t1 (id INT);\n"

DEV_CONN = {"host": "127.0.0.1", "port": 5433, "database": "wire_dev", "user": "cust_ro",
            "engine": "postgres", "container_host": "host.docker.internal",
            "container_port": 5433}
PROD_CONN = {"host": "127.0.0.1", "port": 5433, "database": "wire_prod", "user": "cust_rw",
             "engine": "postgres", "container_host": "host.docker.internal",
             "container_port": 5433}


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROCODE_IMPORT_STAGING", str(tmp_path / "staging"))
    root = tmp_path / "apps"
    monkeypatch.setattr(app_service, "resolve_apps_root", lambda cfg: root)
    probe_mod._PROBES.clear()
    yield
    probe_mod._PROBES.clear()


@pytest.fixture
def apps_root(tmp_path):
    return tmp_path / "apps"


def md5(text_: str) -> str:
    return hashlib.md5(text_.encode("utf-8")).hexdigest()


async def _probe_id(client, apps_root):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in {"app/Dockerfile": "FROM python:3.12-slim\nEXPOSE 8000\n",
                           "app/index.html": "<h1>w</h1>"}.items():
            zi = zipfile.ZipInfo(name)
            zi.external_attr = 0o644 << 16
            z.writestr(zi, data)
    buf.seek(0)
    r = await client.post("/api/apps/import/probe",
                          files={"file": ("w.zip", buf.read(), "application/zip")})
    assert r.status_code == 200, r.text
    return r.json()["probe_id"]


async def _create(client, apps_root, slug):
    pid = await _probe_id(client, apps_root)
    r = await client.post("/api/apps/import", json={
        "probe_id": pid, "name": "接线", "slug": slug, "db_mode": "external",
        "services": [{"name": "web", "context": "app", "expose": True, "build": "dockerfile",
                      "container_port": 8000, "dev_mode": "build", "health": ["/"], "env": {}}],
        "infra": [], "dbs": {"dev": DEV_CONN, "prod": PROD_CONN},
        "db_passwords": {"dev": "p1", "prod": "p2"}})
    assert r.status_code == 201, r.text
    return r.json(), apps_root / slug


def _write_sql(root: Path, files: dict[str, str]):
    d = root / "sqlchange"
    for name, body in files.items():
        p = d / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8", newline="")


async def _ret(v):
    return v


# ---- 读取侧 ----

async def test_records_endpoint_reads_platform_ledger(client, apps_root):
    sf = client.app.state.session_factory
    app, root = await _create(client, apps_root, "wire1")
    await sqlrun.record_ledger(sf, app_id=app["id"], env="dev",
                              results=[{"filename": "V20261210_01_a.sql", "success": True,
                                        "checksum": "c1", "duration_ms": 7}])
    try:
        got = await client.get(f"/api/apps/{app['id']}/sqlchange/records?env=dev")
        assert got.status_code == 200, got.text
        rows = got.json()
        assert [r["filename"] for r in rows] == ["V20261210_01_a.sql"], rows
        assert rows[0]["duration_ms"] == 7 and rows[0]["applied_at"], rows[0]
    finally:
        await client.delete(f"/api/apps/{app['id']}")


async def test_records_endpoint_never_asks_the_customer_database(client, apps_root, monkeypatch):
    """台账读取一旦漏了分派，症状是「查不到记录」而不是报错——所以这条要钉住没被调用。"""
    sf = client.app.state.session_factory
    app, root = await _create(client, apps_root, "wire2")
    await sqlrun.record_ledger(sf, app_id=app["id"], env="prod",
                              results=[{"filename": "V20261210_01_a.sql", "success": True,
                                        "checksum": "c1"}])
    calls = []

    async def no_app_db(url, sql):
        calls.append(sql)
        return []
    monkeypatch.setattr(sqlrun, "history_rows", no_app_db)
    try:
        got = await client.get(f"/api/apps/{app['id']}/sqlchange/records?env=prod")
        assert [r["filename"] for r in got.json()] == ["V20261210_01_a.sql"], got.text
        assert calls == [], f"外部应用的台账还是去查了目标库: {calls}"
    finally:
        await client.delete(f"/api/apps/{app['id']}")


async def test_files_endpoint_marks_applied_from_the_platform_ledger(client, apps_root,
                                                                    monkeypatch):
    sf = client.app.state.session_factory
    app, root = await _create(client, apps_root, "wire3")
    _write_sql(root, {"V20261210_01_a.sql": GOOD, "V20261210_02_b.sql": GOOD})
    await sqlrun.record_ledger(sf, app_id=app["id"], env="dev",
                              results=[{"filename": "V20261210_01_a.sql", "success": True,
                                        "checksum": md5(GOOD)}])

    def explode(*a, **kw):
        raise AssertionError("外部应用的待办清单不该连客户的库")
    import app.store.anchor as anchor
    monkeypatch.setattr(anchor, "app_db_url", explode)
    try:
        got = await client.get(f"/api/apps/{app['id']}/sqlchange/files")
        assert got.status_code == 200, got.text
        by = {x["filename"]: x for x in got.json()}
        assert by["V20261210_01_a.sql"] == {"filename": "V20261210_01_a.sql", "applied": True,
                                            "success": True}, by
        assert by["V20261210_02_b.sql"]["applied"] is False, by
    finally:
        await client.delete(f"/api/apps/{app['id']}")


# ---- 执行侧：start_dev 的分派 ----

async def test_start_dev_routes_external_to_the_platform_ledger_entry(client, apps_root,
                                                                     monkeypatch):
    sf = client.app.state.session_factory
    app, root = await _create(client, apps_root, "wire4")
    _write_sql(root, {"V20261210_01_a.sql": GOOD})
    tried, seen = [], {}

    async def legacy(*a, **kw):
        tried.append("run_sqlchange")
        return {"ok": True, "code": 0, "log": ""}

    async def external(pl, *, app_dir, env, cred, on_log=None):
        tried.append("run_external_sqlchange")
        seen.update(app_id=pl.app_id, host=pl.host, port=pl.port, env=env)
        return {"ok": True, "code": 0, "log": "OK V20261210_01_a.sql"}

    async def noop(*a, **kw):
        return None
    monkeypatch.setattr(engine, "run_sqlchange", legacy)
    monkeypatch.setattr(engine, "run_external_sqlchange", external)
    monkeypatch.setattr(engine, "preflight_docker", noop)
    monkeypatch.setattr(engine, "_app_root", lambda sf_, app_: _ret(root))
    monkeypatch.setattr(engine, "read_cred", lambda sf_, slug, env: _ret(
        {"db": "wire_dev", "user": "cust_ro", "password": "p", "host": "127.0.0.1", "port": 5433}))
    monkeypatch.setattr(engine, "manifest_problems", lambda app_, root_: [])
    monkeypatch.setattr(engine.compose_mod, "ensure_deploy_files", lambda *a, **kw: None)
    monkeypatch.setattr(engine, "docker", lambda *a, **kw: _ret((0, "")))
    monkeypatch.setattr(engine, "wait_health", lambda *a, **kw: _ret((True, "")))
    monkeypatch.setattr(engine, "wait_tcp_health", lambda *a, **kw: _ret((True, "")))

    await engine.start_dev(sf, {"id": app["id"], "slug": "wire4", "stack": IMPORTED_STACK,
                                "dev_port": app["dev_port"], "prod_port": app["prod_port"]},
                           notify=None)
    assert tried == ["run_external_sqlchange"], tried
    assert seen["host"] == DEV_CONN["container_host"] and seen["env"] == "dev", seen
    assert seen["app_id"] == app["id"], seen


async def test_start_dev_still_uses_the_legacy_entry_for_managed_apps(client, apps_root,
                                                                     monkeypatch):
    """反向半边：托管档与五栈仍走 `run_sqlchange`（那 13 个文件的桩依赖这个名字）。"""
    sf = client.app.state.session_factory
    pid = await _probe_id(client, apps_root)
    r = await client.post("/api/apps/import", json={
        "probe_id": pid, "name": "托管", "slug": "wire5", "db_mode": None,
        "services": [{"name": "web", "context": "app", "expose": True, "build": "dockerfile",
                      "container_port": 8000, "dev_mode": "build", "health": ["/"], "env": {}}],
        "infra": []})
    assert r.status_code == 201, r.text
    app = r.json()
    root = apps_root / "wire5"
    _write_sql(root, {"V20261210_01_a.sql": GOOD})
    tried = []

    async def legacy(app_dir, env, cred, on_log=None):
        tried.append("run_sqlchange")
        return {"ok": True, "code": 0, "log": "ALL DONE"}

    async def external(*a, **kw):
        tried.append("run_external_sqlchange")
        return {"ok": True, "code": 0, "log": ""}

    async def noop(*a, **kw):
        return None
    monkeypatch.setattr(engine, "run_sqlchange", legacy)
    monkeypatch.setattr(engine, "run_external_sqlchange", external)
    monkeypatch.setattr(engine, "preflight_docker", noop)
    monkeypatch.setattr(engine, "_app_root", lambda sf_, app_: _ret(root))
    monkeypatch.setattr(engine, "manifest_problems", lambda app_, root_: [])
    monkeypatch.setattr(engine.compose_mod, "ensure_deploy_files", lambda *a, **kw: None)
    monkeypatch.setattr(engine, "docker", lambda *a, **kw: _ret((0, "")))
    monkeypatch.setattr(engine, "wait_health", lambda *a, **kw: _ret((True, "")))
    monkeypatch.setattr(engine, "wait_tcp_health", lambda *a, **kw: _ret((True, "")))
    try:
        await engine.start_dev(sf, {"id": app["id"], "slug": "wire5", "stack": IMPORTED_STACK,
                                    "dev_port": app["dev_port"], "prod_port": app["prod_port"]},
                               notify=None)
        assert tried[:1] == ["run_sqlchange"], tried
    finally:
        await client.delete(f"/api/apps/{app['id']}")
