# tests/test_import_components_api.py
"""应用页外部组件区的后端接缝（票 005）：读/写清单 + 口令只写不读 + 校验先于副作用。"""
import io
import json
import zipfile

import pytest

from app.deploy import provision
from app.importer import probe as probe_mod
from app.services import app_service

APP_TXT = "from fastapi import FastAPI\napp = FastAPI()\n"


def good_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in {"app/main.py": APP_TXT,
                           "app/requirements.txt": "fastapi==0.115.0\n",
                           "app/Dockerfile": "FROM python:3.12-slim\nEXPOSE 8000\n"}.items():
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

COMP_DEV = {"engine": "rabbitmq", "host": "10.0.0.5", "port": 5672, "user": "app",
            "vhost": "/dev", "container_host": "mq-dev.internal"}
COMP_PROD = {"engine": "rabbitmq", "host": "10.0.1.5", "port": 5672, "user": "app",
             "vhost": "/prod", "container_host": "mq-prod.internal"}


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


async def make_app(client, slug="compapi", *, comps="default", comp_passwords="default"):
    pid = await probe_id(client)
    body = {"probe_id": pid, "name": "外部组件", "slug": slug, "db_mode": "external",
            "services": SERVICES, "infra": [],
            "dbs": {"dev": DEV_CONN, "prod": PROD_CONN},
            "db_passwords": {"dev": "pw-dev", "prod": "pw-prod"},
            "comps": ({"mq": {"dev": dict(COMP_DEV), "prod": dict(COMP_PROD)}}
                      if comps == "default" else comps),
            "comp_passwords": ({"mq": {"dev": "mq-dev-pw", "prod": "mq-prod-pw"}}
                               if comp_passwords == "default" else comp_passwords)}
    r = await client.post("/api/apps/import", json=body)
    assert r.status_code == 201, r.text
    return r.json()


# ---- 读：组件与「口令是否已登记」，永不回显口令 ----

async def test_get_components_reports_registration_flags_without_echoing_passwords(
        client, apps_root):
    app = await make_app(client)
    try:
        r = await client.get(f"/api/apps/{app['id']}/components")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["comps"]["mq"]["dev"]["host"] == "10.0.0.5"
        assert body["credentials"]["mq"] == {"dev": True, "prod": True}
        assert "mq-dev-pw" not in r.text and "mq-prod-pw" not in r.text
        assert body["warnings"] == []
    finally:
        await client.delete(f"/api/apps/{app['id']}")


async def test_get_components_without_comps_is_empty(client, apps_root):
    app = await make_app(client, slug="nocomp", comps={}, comp_passwords={})
    try:
        r = await client.get(f"/api/apps/{app['id']}/components")
        assert r.status_code == 200, r.text
        assert r.json()["comps"] == {} and r.json()["credentials"] == {}
    finally:
        await client.delete(f"/api/apps/{app['id']}")


# ---- 写：改清单 + 轮换口令（缺省不改）+ 回收删掉的组件 ----

async def test_put_components_updates_manifest_and_keeps_unspecified_passwords(
        client, apps_root):
    app = await make_app(client, slug="compput")
    try:
        new_dev = {**COMP_DEV, "host": "10.0.0.55"}
        r = await client.put(f"/api/apps/{app['id']}/components", json={
            "comps": {"mq": {"dev": new_dev, "prod": dict(COMP_PROD)}},
            "comp_passwords": {"mq": {"dev": "rotated-dev-pw"}},   # prod 缺省不改
        })
        assert r.status_code == 200, r.text
        assert "rotated-dev-pw" not in r.text and "mq-prod-pw" not in r.text
        meta = json.loads((apps_root / "compput" / "app.json").read_text(encoding="utf-8"))
        assert meta["comps"]["mq"]["dev"]["host"] == "10.0.0.55"
        sf = client.app.state.session_factory
        assert (await provision.read_cred(sf, "compput", "dev", "mq"))["password"] == "rotated-dev-pw"
        assert (await provision.read_cred(sf, "compput", "prod", "mq"))["password"] == "mq-prod-pw"
    finally:
        await client.delete(f"/api/apps/{app['id']}")


async def test_put_components_accepts_custom_engine_end_to_end(client, apps_root):
    """清单外引擎（ollama）：创建→登记凭据→回读全链（spec US-1 / ADR-0092）。"""
    comp = {"engine": "ollama", "host": "10.0.0.11", "port": 11434, "user": "app",
            "container_host": "host.docker.internal"}
    app = await make_app(
        client, slug="customeng",
        comps={"cache": {"dev": dict(comp),
                         "prod": {**comp, "host": "10.0.1.11"}}},
        comp_passwords={"cache": {"dev": "custom-dev-pw", "prod": "custom-prod-pw"}})
    try:
        r = await client.get(f"/api/apps/{app['id']}/components")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["comps"]["cache"]["dev"]["engine"] == "ollama"
        assert body["credentials"]["cache"] == {"dev": True, "prod": True}
        assert "custom-dev-pw" not in r.text
        meta = json.loads((apps_root / "customeng" / "app.json").read_text(encoding="utf-8"))
        assert meta["comps"]["cache"]["dev"]["engine"] == "ollama"
        assert "password" not in json.dumps(meta["comps"])
    finally:
        await client.delete(f"/api/apps/{app['id']}")


async def test_put_components_dropping_a_component_forgets_its_credentials(client, apps_root):
    app = await make_app(client, slug="compdrop")
    try:
        r = await client.put(f"/api/apps/{app['id']}/components",
                             json={"comps": {}, "comp_passwords": {}})
        assert r.status_code == 200, r.text
        meta = json.loads((apps_root / "compdrop" / "app.json").read_text(encoding="utf-8"))
        assert meta["comps"] == {}
        sf = client.app.state.session_factory
        assert await provision.read_cred(sf, "compdrop", "dev", "mq") is None
        assert await provision.read_cred(sf, "compdrop", "prod", "mq") is None
    finally:
        await client.delete(f"/api/apps/{app['id']}")


# ---- 校验先于副作用 ----

async def test_put_components_rejects_bad_input_without_touching_disk_or_db(client, apps_root):
    app = await make_app(client, slug="compbad")
    try:
        before = (apps_root / "compbad" / "app.json").read_text(encoding="utf-8")
        bad = {"mq": {"dev": {**COMP_DEV, "amqp_url": "amqp://u:TOPSECRET@h/v"},
                      "prod": dict(COMP_PROD)}}
        r = await client.put(f"/api/apps/{app['id']}/components",
                             json={"comps": bad, "comp_passwords": {"mq": {"dev": "x"}}})
        assert r.status_code == 400, r.text
        assert "amqp_url" in r.json()["detail"] and "TOPSECRET" not in r.json()["detail"]
        assert (apps_root / "compbad" / "app.json").read_text(encoding="utf-8") == before
        sf = client.app.state.session_factory
        assert (await provision.read_cred(sf, "compbad", "dev", "mq"))["password"] == "mq-dev-pw"
    finally:
        await client.delete(f"/api/apps/{app['id']}")


async def test_put_components_refuses_a_non_imported_stack(tmp_path):
    from app.deploy.errors import DeployError
    with pytest.raises(DeployError) as ei:
        await app_service.update_components(
            None, {"id": 1, "slug": "x", "stack": "vue3-fastapi"}, tmp_path, {}, {})
    assert ei.value.status == 400


async def test_components_endpoints_are_owner_only(client, apps_root):
    app = await make_app(client, slug="compown")
    try:
        # 另一个账号看不到（与「应用不存在」同一 404——存在性本身就要藏）
        from httpx import AsyncClient, ASGITransport
        from tests.conftest import mint_invite_with
        code = (await mint_invite_with(client.app.state.session_factory, 1))[0]
        async with AsyncClient(transport=ASGITransport(app=client.app), base_url="http://t") as other:
            rr = await other.post("/api/auth/register",
                                  json={"nickname": "bob2", "password": "pw-bob2", "invite_code": code})
            assert rr.status_code == 200, rr.text
            r = await other.put(f"/api/apps/{app['id']}/components",
                                json={"comps": {}, "comp_passwords": {}})
            assert r.status_code == 404, r.text
    finally:
        await client.delete(f"/api/apps/{app['id']}")


async def test_put_components_rolls_back_on_midway_failure(client, apps_root, monkeypatch):
    """落盘不是事务：第二笔凭据写挂时必须回到原状（清单原文 + 旧口令），不留半套状态。"""
    app = await make_app(client, slug="compfail")
    try:
        before = (apps_root / "compfail" / "app.json").read_text(encoding="utf-8")
        real = provision.register_cred
        calls = {"n": 0}

        async def flaky(*a, **kw):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("db 抖了")
            return await real(*a, **kw)

        monkeypatch.setattr(provision, "register_cred", flaky)
        new_dev = {**COMP_DEV, "host": "10.0.0.55"}
        with pytest.raises(Exception):
            await client.put(f"/api/apps/{app['id']}/components", json={
                "comps": {"mq": {"dev": new_dev, "prod": dict(COMP_PROD)}},
                "comp_passwords": {"mq": {"dev": "new-pw"}},
            })
        monkeypatch.setattr(provision, "register_cred", real)
        assert (apps_root / "compfail" / "app.json").read_text(encoding="utf-8") == before
        sf = client.app.state.session_factory
        dev_cred = await provision.read_cred(sf, "compfail", "dev", "mq")
        prod_cred = await provision.read_cred(sf, "compfail", "prod", "mq")
        assert dev_cred["password"] == "mq-dev-pw" and dev_cred["host"] == "10.0.0.5"
        assert prod_cred["password"] == "mq-prod-pw"
    finally:
        await client.delete(f"/api/apps/{app['id']}")
