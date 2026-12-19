# tests/test_import_components_create.py
"""外部组件创建链路（票 002）：POST /api/apps/import 带 comps → 清单归一 + 口令不进清单。"""
import io
import json
import zipfile

import pytest
from sqlalchemy import text

from app.deploy import components, provision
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

COMP_DEV = {"engine": "rabbitmq", "host": "10.0.0.5", "port": 5672, "user": "app", "vhost": "/dev"}
COMP_PROD = {"engine": "rabbitmq", "host": "10.0.1.5", "port": 5672, "user": "app", "vhost": "/prod"}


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
            "SELECT key FROM app_config WHERE key LIKE :p ORDER BY key"),
            {"p": f"%cred.{slug}.%"})).scalars().all()
    return list(rows)


def comp_body(pid, *, comps="default", comp_passwords="default", slug="extcomp", **over):
    return {"probe_id": pid, "name": "外部组件", "slug": slug, "db_mode": "external",
            "services": SERVICES, "infra": [],
            "dbs": {"dev": DEV_CONN, "prod": PROD_CONN},
            "db_passwords": {"dev": "pw-dev", "prod": "pw-prod"},
            "comps": ({"mq": {"dev": dict(COMP_DEV), "prod": dict(COMP_PROD)}}
                      if comps == "default" else comps),
            "comp_passwords": ({"mq": {"dev": "mq-dev-pw", "prod": "mq-prod-pw"}}
                               if comp_passwords == "default" else comp_passwords),
            **over}


# ---- 正向：清单干净、口令进凭据库 ----

async def test_import_with_component_stores_clean_comps_and_registers_credentials(
        client, apps_root):
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=comp_body(pid))
    assert r.status_code == 201, r.text
    app = r.json()
    try:
        raw = (apps_root / "extcomp" / "app.json").read_text(encoding="utf-8")
        meta = json.loads(raw)
        assert meta["comps"]["mq"]["dev"]["engine"] == "rabbitmq"
        assert meta["comps"]["mq"]["dev"]["host"] == "10.0.0.5"
        assert meta["comps"]["mq"]["prod"]["vhost"] == "/prod"
        # 口令绝不进 app.json（工作区里 AI 读得到）
        assert "mq-dev-pw" not in raw and "mq-prod-pw" not in raw
        assert "password" not in raw.lower()
        cred = await provision.read_cred(client.app.state.session_factory, "extcomp", "dev", "mq")
        assert cred["password"] == "mq-dev-pw"
        assert cred["host"] == "10.0.0.5" and cred["vhost"] == "/dev"
        assert cred["engine"] == "rabbitmq"
        prod_cred = await provision.read_cred(
            client.app.state.session_factory, "extcomp", "prod", "mq")
        assert prod_cred["password"] == "mq-prod-pw"
    finally:
        await client.delete(f"/api/apps/{app['id']}")


async def test_custom_engine_creates_end_to_end_with_credentials_and_env_lines(
        client, apps_root):
    """清单外引擎（ollama）：创建→凭据 kind=组件名→deploy/.env 口令行（spec US-11）。"""
    comp = {"engine": "ollama", "host": "10.0.0.11", "port": 11434, "user": "app",
            "container_host": "host.docker.internal"}
    comps = {"cache": {"dev": dict(comp), "prod": {**comp, "host": "10.0.1.11"}}}
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=comp_body(
        pid, comps=comps,
        comp_passwords={"cache": {"dev": "custom-dev-pw", "prod": "custom-prod-pw"}},
        slug="extcustom"))
    assert r.status_code == 201, r.text
    app = r.json()
    try:
        sf = client.app.state.session_factory
        cred = await provision.read_cred(sf, "extcustom", "dev", "cache")
        assert cred["password"] == "custom-dev-pw" and cred["engine"] == "ollama"
        # 红线按字面 key 断言（不拿 is_cred_key 当期望值——判据既当实现又当断言会一起变）
        keys = await cred_keys(client, "extcustom")
        assert "cachecred.extcustom.dev" in keys and "cachecred.extcustom.prod" in keys
        env_text = (apps_root / "extcustom" / "deploy" / ".env").read_text(encoding="utf-8")
        assert "ZC_COMP_CACHE_DEV_PASSWORD=custom-dev-pw" in env_text
        assert "ZC_COMP_CACHE_PROD_PASSWORD=custom-prod-pw" in env_text
    finally:
        await client.delete(f"/api/apps/{app['id']}")


async def test_component_name_with_hyphen_creates_and_registers_credential(client, apps_root):
    comps = {"my-mq": {"dev": dict(COMP_DEV), "prod": dict(COMP_PROD)}}
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=comp_body(
        pid, comps=comps, comp_passwords={"my-mq": {"dev": "a-pw", "prod": "b-pw"}}, slug="exthyp"))
    assert r.status_code == 201, r.text
    app = r.json()
    try:
        cred = await provision.read_cred(
            client.app.state.session_factory, "exthyp", "dev", "my-mq")
        assert cred["password"] == "a-pw"
        r2 = await client.get(f"/api/apps/{app['id']}/components")
        assert r2.status_code == 200 and r2.json()["credentials"]["my-mq"]["dev"] is True
    finally:
        await client.delete(f"/api/apps/{app['id']}")


# ---- 反向：判据不成立在副作用之前被拒 ----

async def test_password_like_key_in_component_is_refused_without_side_effects(client, apps_root):
    bad = {"mq": {"dev": {**COMP_DEV, "amqp_url": "amqp://app:TOPSECRET@10.0.0.5/dev"},
                  "prod": dict(COMP_PROD)}}
    before = await row_count(client)
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=comp_body(pid, comps=bad, slug="extbad"))
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert "amqp_url" in detail and "TOPSECRET" not in detail, detail
    assert await row_count(client) == before
    assert not (apps_root / "extbad").exists()
    assert await cred_keys(client, "extbad") == []


async def test_same_instance_same_vhost_is_refused_before_side_effects(client, apps_root):
    same = {"mq": {"dev": dict(COMP_DEV), "prod": {**COMP_DEV}}}
    before = await row_count(client)
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=comp_body(pid, comps=same, slug="extsame"))
    assert r.status_code == 400, r.text
    assert "vhost" in r.json()["detail"]
    assert await row_count(client) == before
    assert not (apps_root / "extsame").exists()


async def test_unknown_component_engine_shape_is_refused_before_side_effects(client, apps_root):
    """自定义引擎放行后（ADR-0092），拒绝面收敛为形状非法。"""
    bad = {"mq": {"dev": {**COMP_DEV, "engine": "My Engine!"},
                  "prod": {**COMP_PROD, "engine": "My Engine!"}}}
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=comp_body(pid, comps=bad, slug="extunk"))
    assert r.status_code == 400, r.text
    assert "引擎标识" in r.json()["detail"]


# ---- 回滚与删除：只回收凭据登记 ----

async def test_rollback_cleans_component_credentials(client, apps_root, monkeypatch):
    from app.deploy import compose

    def boom(root, meta, creds, **kw):
        raise RuntimeError("渲染炸了")
    monkeypatch.setattr(compose, "ensure_deploy_files", boom)
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=comp_body(pid, slug="extboom"))
    assert r.status_code >= 400, r.text
    assert await cred_keys(client, "extboom") == []
    assert not (apps_root / "extboom").exists()


async def test_rollback_cleans_custom_engine_credentials(client, apps_root, monkeypatch):
    from app.deploy import compose

    comp = {"engine": "ollama", "host": "10.0.0.11", "port": 11434, "user": "app",
            "container_host": "host.docker.internal"}
    comps = {"cache": {"dev": dict(comp), "prod": {**comp, "host": "10.0.1.11"}}}

    def boom(root, meta, creds, **kw):
        raise RuntimeError("渲染炸了")
    monkeypatch.setattr(compose, "ensure_deploy_files", boom)
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=comp_body(
        pid, comps=comps,
        comp_passwords={"cache": {"dev": "x", "prod": "y"}}, slug="extboom2"))
    assert r.status_code >= 400, r.text
    assert await cred_keys(client, "extboom2") == []
    assert not (apps_root / "extboom2").exists()


async def test_deleting_app_forgets_component_credentials(client, apps_root):
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json=comp_body(pid, slug="extdel"))
    assert r.status_code == 201, r.text
    app = r.json()
    assert "mqcred.extdel.dev" in await cred_keys(client, "extdel")
    await client.delete(f"/api/apps/{app['id']}")
    assert await cred_keys(client, "extdel") == []
