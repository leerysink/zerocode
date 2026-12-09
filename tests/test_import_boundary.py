# tests/test_import_boundary.py
"""导入应用的能力边界（票 009 / ADR-0082）。

红线是「**判据在服务层**」：前端置灰只是呈现，把置灰去掉服务层仍必须拒。
上架商店尤其要紧——商店安装会在**别人的机器上**重放数据库基线，失败发生在
「别人已经装了这个应用」之后，损害的是商店的口碑而不是某个应用。
"""
import io
import json
import zipfile

import pytest
from sqlalchemy import text

from app.deploy import quota
from app.deploy.errors import DeployError
from app.importer import probe as probe_mod
from app.services import app_service
from app.store import release as release_svc

VITE_PKG = json.dumps({"name": "ui", "scripts": {"dev": "vite"},
                       "dependencies": {"vue": "^3.5.0", "vite": "^8.0.0"}})
SERVICES = [{"name": "web", "context": "app", "expose": True, "build": "dockerfile",
             "container_port": 8000, "dev_mode": "build", "health": ["/"], "env": {}}]


def zipped():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in {"app/Dockerfile": "FROM python:3.12-slim\nEXPOSE 8000\n",
                           "app/index.html": "<h1>x</h1>",
                           "frontend/package.json": VITE_PKG}.items():
            zi = zipfile.ZipInfo(name)
            zi.external_attr = 0o644 << 16
            z.writestr(zi, data)
    buf.seek(0)
    return buf.read()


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


async def import_one(client, slug):
    r = await client.post("/api/apps/import/probe",
                          files={"file": ("d.zip", zipped(), "application/zip")})
    assert r.status_code == 200, r.text
    pid = r.json()["probe_id"]
    r = await client.post("/api/apps/import", json={
        "probe_id": pid, "name": "边界应用", "slug": slug,
        "services": SERVICES, "infra": []})
    assert r.status_code == 201, r.text
    return r.json()


# ---- 商店：服务层硬拒 ----

async def test_store_release_is_refused_at_the_service_layer(client, apps_root):
    """不经过任何前端置灰，直接调服务——这条红了说明有人把闸门挪到了 UI。"""
    app = await import_one(client, "bndstore")
    sf = client.app.state.session_factory
    with pytest.raises(DeployError) as ei:
        await release_svc.create_release(sf, app_id=app["id"], title="T", summary="S",
                                         actor_id=app.get("owner_user_id") or 1,
                                         category=None)
    assert "导入" in str(ei.value)
    async with sf() as s:
        assert (await s.execute(text("SELECT count(*) FROM app_release"))).scalar() == 0


async def test_store_release_still_open_for_a_normal_stack(client, apps_root):
    """反向半边：闸门不许顺手扩到存量栈——它只针对导入应用。

    这里断言的是「报的不是导入那条」，因为存量栈会继续走后面的版本闸门。
    """
    r = await client.post("/api/apps", json={"name": "正常栈", "slug": "bndnormal",
                                             "scale": "small", "stack": "vue3-fastapi"})
    assert r.status_code == 201, r.text
    app = r.json()
    sf = client.app.state.session_factory
    try:
        with pytest.raises(DeployError) as ei:
            await release_svc.create_release(sf, app_id=app["id"], title="T", summary="S",
                                             actor_id=1, category=None)
        assert "导入" not in str(ei.value)
    finally:
        await client.delete(f"/api/apps/{app['id']}")


# ---- 移动端：已被 is_mobile 挡住，钉住别让它漂 ----

async def test_mobile_endpoints_refuse_imported_apps(client, apps_root):
    app = await import_one(client, "bndmobile")
    png = (b"\x89PNG\r\n\x1a\n" + b"0" * 40)
    r = await client.put(f"/api/apps/{app['id']}/mobile/icon",
                         files={"file": ("i.png", png, "image/png")})
    assert r.status_code == 400, r.text
    assert "移动端" in r.json()["detail"]


async def test_miniprogram_binding_refuses_imported_apps(client, apps_root):
    app = await import_one(client, "bndmp")
    r = await client.put(f"/api/apps/{app['id']}/mobile/miniprogram/credentials",
                         data={"appid": "wx1234567890abcdef"},
                         files={"file": ("key", b"fake-key", "application/octet-stream")})
    assert r.status_code == 400, r.text
    assert "移动端" in r.json()["detail"]


# ---- 配额与来源标记 ----

async def test_imported_app_counts_against_the_app_quota(client, apps_root):
    """导入应用就是一行 app_project，两把闸都该算它——不另开第三把。"""
    sf = client.app.state.session_factory
    uid = (await client.get("/api/auth/me")).json()["id"]
    async with sf() as s:
        before = await quota.count_apps(s, uid)
    app = await import_one(client, "bndquota")
    async with sf() as s:
        assert await quota.count_apps(s, uid) == before + 1
    await client.delete(f"/api/apps/{app['id']}")


async def test_list_and_detail_carry_the_origin_for_the_badge(client, apps_root):
    app = await import_one(client, "bndbadge")
    try:
        rows = (await client.get("/api/apps")).json()
        items = rows["items"] if isinstance(rows, dict) else rows
        row = next(a for a in items if a["id"] == app["id"])
        assert row["origin"] == "import:zip"
        assert row["stack"] == "imported"
        detail = (await client.get(f"/api/apps/{app['id']}")).json()
        assert detail["origin"] == "import:zip"
    finally:
        await client.delete(f"/api/apps/{app['id']}")


async def test_platform_stacks_have_no_origin_so_the_badge_stays_absent(client, apps_root):
    """反向半边：自建应用没有 origin，角标条件不能写成「有 stack 就亮」。"""
    r = await client.post("/api/apps", json={"name": "自建", "slug": "bndself",
                                             "scale": "small", "stack": "vue3-fastapi"})
    app = r.json()
    try:
        assert app.get("origin") is None
    finally:
        await client.delete(f"/api/apps/{app['id']}")
