# tests/test_import_create.py
"""导入创建（票 003）：确认清单 → 铺工程 + 建分库 + 写 zc-app/2 与 deploy/。

接缝是 `POST /api/apps/import`。这条链上最值得钉的三件事：
清单判不过时**零副作用**（端口未占、目录未建、库未供给），落盘的 app.json 是 **zc-app/2**
（否则契约注入与后续渲染都按存量栈的形状去读，读到的是空气），以及**双轨目录是空的而不是缺的**
（`run_sqlchange` 对缺目录是 fail-closed 判失败，缺目录会让导入应用第一次预览红在迁移闸门上）。
"""
import io
import json
import zipfile
from dataclasses import replace

import pytest
import yaml
from sqlalchemy import text

from app.importer import probe as probe_mod
from app.services import app_service

VITE_PKG = json.dumps({"name": "ui", "scripts": {"dev": "vite"},
                       "dependencies": {"vue": "^3.5.0", "vite": "^8.0.0"}})
FASTAPI_REQ = "fastapi==0.115.0\nuvicorn[standard]==0.30.0\n"


def good_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in {"frontend/package.json": VITE_PKG, "frontend/index.html": "<html>",
                           "frontend/src/main.js": "x", "backend/requirements.txt": FASTAPI_REQ,
                           "backend/app/main.py": "from fastapi import FastAPI",
                           "app.json": '{"name":"项目自己的清单"}'}.items():
            zi = zipfile.ZipInfo(name)
            zi.external_attr = 0o644 << 16
            z.writestr(zi, data)
    buf.seek(0)
    return buf.read()


@pytest.fixture(autouse=True)
def _isolate_staging(tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROCODE_IMPORT_STAGING", str(tmp_path / "staging"))
    probe_mod._PROBES.clear()
    yield
    probe_mod._PROBES.clear()


@pytest.fixture
def apps_root(tmp_path, monkeypatch):
    """把工程根挪进 tmp：默认值是仓库根的 apps/，测试跑在那里会留下孤儿目录与孤儿库。"""
    root = tmp_path / "apps"
    monkeypatch.setattr(app_service, "resolve_apps_root", lambda cfg: root)
    return root


async def probe_draft(client):
    r = await client.post("/api/apps/import/probe",
                          files={"file": ("demo.zip", good_zip(), "application/zip")})
    assert r.status_code == 200, r.text
    return r.json()


def payload(probe_id, draft, **over):
    body = {"probe_id": probe_id, "name": "订单中心", "slug": "orderimp",
            "services": draft["services"], "infra": draft["infra"]}
    return {**body, **over}


@pytest.fixture
async def created(client, apps_root):
    draft = await probe_draft(client)
    r = await client.post("/api/apps/import", json=payload(draft["probe_id"], draft))
    assert r.status_code == 201, r.text
    app = r.json()
    yield {"app": app, "root": apps_root / app["slug"], "draft": draft}
    await client.delete(f"/api/apps/{app['id']}")          # 顺带回收分库与角色


# ---- 成功形态 ----

async def test_row_carries_the_imported_identity(created, client):
    app = created["app"]
    assert app["stack"] == "imported"
    # origin/scale 不在 get_app 的返回列里（那份投影面向卡片），这里按库内事实断言；
    # 把它们放进列表响应是 UI 角标的事，本票不顺手扩投影。
    async with client.app.state.session_factory() as s:
        row = (await s.execute(
            text("SELECT origin, scale FROM app_project WHERE id = :i"),
            {"i": app["id"]})).first()
    assert row[0] == "import:zip"
    assert row[1] == "imported"


async def test_app_json_is_zc_app_v2_with_the_confirmed_manifest(created):
    meta = json.loads((created["root"] / "app.json").read_text(encoding="utf-8"))
    assert meta["schema"] == "zc-app/2"
    assert {s["name"] for s in meta["services"]} == {"frontend", "backend"}
    assert meta["stack"] == "imported"
    # 端口与库名来自平台同一次分配，不是清单里带的
    assert meta["ports"] == {"prod": created["app"]["prod_port"], "dev": created["app"]["dev_port"]}
    assert meta["database"]["dev"]["name"] == created["app"]["slug"] + "_dev"


async def test_project_files_are_copied_and_platform_reserved_names_survive(created):
    root = created["root"]
    assert (root / "backend" / "requirements.txt").is_file()
    assert (root / "frontend" / "package.json").is_file()
    # 包里那份 app.json 被跳过了：现在存在的是平台写的 zc-app/2，不是项目的 Electron 清单
    assert json.loads((root / "app.json").read_text(encoding="utf-8"))["schema"] == "zc-app/2"


async def test_dual_track_dirs_exist_and_are_empty(created):
    """空目录（不是缺目录）：缺了会被迁移闸门的 fail-closed 判成失败。"""
    root = created["root"]
    assert (root / "schema").is_dir() and list((root / "schema").iterdir()) == []
    assert (root / "sqlchange").is_dir() and list((root / "sqlchange").iterdir()) == []


async def test_deploy_files_are_rendered_from_the_manifest(created):
    d = created["root"] / "deploy"
    dev = yaml.safe_load((d / "dev-compose.yml").read_text(encoding="utf-8"))
    prod = yaml.safe_load((d / "prod-compose.yml").read_text(encoding="utf-8"))
    assert dev["name"] == f"zc-{created['app']['slug']}-dev"
    assert [n for n, s in dev["services"].items() if s.get("ports")] == ["frontend"]
    assert dev["services"]["frontend"]["ports"] == [f"{created['app']['dev_port']}:5173"]
    assert prod["services"]["backend"]["image"].startswith(f"zc-{created['app']['slug']}-backend:")
    assert "migrate" in dev["services"]                 # 平台托管档有迁移闸门


async def test_dev_db_is_provisioned_and_cred_registered(created, client):
    sf = client.app.state.session_factory
    async with sf() as s:
        row = (await s.execute(text("SELECT value FROM app_config WHERE key = :k"),
                               {"k": f"dbcred.{created['app']['slug']}.dev"})).first()
    assert row and row[0]["db"] == created["app"]["slug"] + "_dev" and row[0]["password"]


async def test_listed_like_a_normal_app_with_urls(created, client):
    r = await client.get("/api/apps")
    row = next(a for a in r.json()["items"] if a["id"] == created["app"]["id"]) \
        if isinstance(r.json(), dict) else next(a for a in r.json() if a["id"] == created["app"]["id"])
    assert row["preview_url"] and row["prod_url"]


# ---- 失败形态：零副作用 ----

async def test_manifest_problems_reject_without_touching_anything(client, apps_root):
    draft = await probe_draft(client)
    broken = payload(draft["probe_id"], draft,
                     services=[{**s, "expose": False} for s in draft["services"]])
    sf = client.app.state.session_factory
    async with sf() as s:
        before = (await s.execute(text("SELECT count(*) FROM app_project"))).scalar()
    r = await client.post("/api/apps/import", json=broken)
    assert r.status_code == 400, r.text
    assert "入口服务" in r.json()["detail"]
    async with sf() as s:
        assert (await s.execute(text("SELECT count(*) FROM app_project"))).scalar() == before
    assert not apps_root.exists() or list(apps_root.iterdir()) == []


async def test_unknown_probe_is_rejected(client, apps_root):
    r = await client.post("/api/apps/import",
                          json={"probe_id": "nope", "name": "n", "slug": "s1",
                                "services": [{"name": "a", "context": "a", "expose": True,
                                             "dev_mode": "build"}]})
    assert r.status_code == 400 and "重新上传" in r.json()["detail"]
    assert not apps_root.exists() or list(apps_root.iterdir()) == []


async def test_external_mode_needs_a_registration_and_leaves_nothing_behind(client, apps_root):
    """票 010-B 之后外部直连已经开放，但它**必须带连接登记**——这条从「未开放」改成了「缺登记」。

    原用例（票 003）断言的是 `db_mode='external'` 直接 400「尚未开放」；那条分支已随
    ADR-0083 消失。保留的是它真正要钉的那件事：**被拒时零副作用**（一个目录都不许落盘）。
    """
    draft = await probe_draft(client)
    r = await client.post("/api/apps/import",
                          json=payload(draft["probe_id"], draft, db_mode="external"))
    assert r.status_code == 400, r.text
    assert "登记" in r.json()["detail"], r.json()["detail"]
    assert not apps_root.exists() or list(apps_root.iterdir()) == []


async def test_written_manifest_passes_full_validation(created):
    """创建后落盘的清单必须过**完整**校验（含端口）：require_ports 那道口子不是长期豁免。"""
    from app.deploy.manifest import load_manifest, validate
    m = load_manifest(created["root"])
    assert validate(m) == []
    assert validate(m, require_ports=False) == []
    # 反向半边：把端口抹掉后完整校验必须报，否则那个开关等于没判
    assert any("端口" in p for p in validate(replace(m, ports={})))


async def test_bad_slug_rejected_before_allocating_a_port(client, apps_root):
    """slug 非法要在端口分配之前拒——端口段是全局共享的稀缺资源，先占再拒等于白吃一格。"""
    draft = await probe_draft(client)
    r = await client.post("/api/apps/import", json=payload(draft["probe_id"], draft, slug="Bad"))
    assert r.status_code == 400
    assert not apps_root.exists() or list(apps_root.iterdir()) == []


async def test_probe_is_reusable_after_a_rejected_create(client, apps_root):
    """草稿判不过时探针必须还在：否则用户改一个字段就得重传上百 MB 的包。"""
    draft = await probe_draft(client)
    broken = payload(draft["probe_id"], draft,
                     services=[{**s, "expose": False} for s in draft["services"]])
    await client.post("/api/apps/import", json=broken)
    ok = payload(draft["probe_id"], draft)
    r = await client.post("/api/apps/import", json=ok)
    assert r.status_code == 201, r.text
    await client.delete(f"/api/apps/{r.json()['id']}")


async def test_anon_cannot_import(anon_client):
    r = await anon_client.post("/api/apps/import",
                               json={"probe_id": "x", "name": "n", "slug": "s"})
    assert r.status_code == 401
