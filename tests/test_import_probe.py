# tests/test_import_probe.py
"""导入探针编排与端点（票 002）。

最高接缝是 `POST /api/apps/import/probe`。它最值得钉住的是**零副作用**：探测阶段既不分配端口、
也不建应用行、更不碰 `apps/`，所以失败不需要回滚——这个保证来自执行顺序，测试要把「没有半截状态」
真的数一遍，而不是相信注释。
"""
import io
import time
import zipfile

import pytest
from sqlalchemy import text

from app.deploy.errors import DeployError
from app.importer import probe, zipguard

VITE_PKG = ('{"name":"ui","scripts":{"dev":"vite"},'
            '"dependencies":{"vue":"^3.5.0","vite":"^8.0.0"}}')
FASTAPI_REQ = "fastapi==0.115.0\nuvicorn[standard]==0.30.0\n"


def make_zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in entries.items():
            zi = zipfile.ZipInfo(name)
            zi.external_attr = 0o644 << 16
            z.writestr(zi, data)
    buf.seek(0)
    return buf.read()


def good_zip():
    return make_zip({"frontend/package.json": VITE_PKG, "frontend/index.html": "<html>",
                     "frontend/src/main.js": "console.log(1)",
                     "backend/requirements.txt": FASTAPI_REQ,
                     "backend/app/main.py": "from fastapi import FastAPI"})


@pytest.fixture(autouse=True)
def _isolate_staging(tmp_path, monkeypatch):
    """探针暂存必须挪出仓库，且登记表要清空——否则上一个用例的 token 会漏给下一个。"""
    monkeypatch.setenv("ZEROCODE_IMPORT_STAGING", str(tmp_path / "staging"))
    probe._PROBES.clear()
    yield
    probe._PROBES.clear()


# ---- 编排单元 ----

def test_probe_returns_draft_with_handle():
    got = probe.probe(io.BytesIO(good_zip()), filename="demo.zip")
    assert got["probe_id"]
    assert {s["name"] for s in got["services"]} == {"frontend", "backend"}
    assert got["files"] == 5
    assert got["notes"]


def test_probe_stages_the_extracted_tree():
    got = probe.probe(io.BytesIO(good_zip()))
    entry = probe.take(got["probe_id"])
    assert (entry["dir"] / "backend" / "requirements.txt").is_file()


def test_wrapped_zip_is_unwrapped_before_detection():
    """单层包裹（右键压缩 / GitHub 下载）要在探测前剥掉：否则根上没有任何 marker，
    草稿恒为空。暂存根也必须是剥后的工程根，创建时才能把工程铺对。"""
    buf = make_zip({"hdmx/frontend/package.json": VITE_PKG,
                    "hdmx/frontend/index.html": "<html>",
                    "hdmx/backend/requirements.txt": FASTAPI_REQ,
                    "hdmx/backend/app/main.py": "from fastapi import FastAPI"})
    got = probe.probe(io.BytesIO(buf), filename="hdmx.zip")
    assert {s["context"] for s in got["services"]} == {"frontend", "backend"}
    entry = probe.take(got["probe_id"])
    assert (entry["dir"] / "backend" / "requirements.txt").is_file()
    assert not (entry["dir"] / "hdmx").exists()


def test_probe_rejects_non_zip():
    with pytest.raises(DeployError) as ei:
        probe.probe(io.BytesIO(b"definitely not a zip"), filename="x.zip")
    assert "zip" in str(ei.value)


def test_probe_rejects_empty_upload():
    with pytest.raises(DeployError):
        probe.probe(io.BytesIO(b""))


def test_probe_enforces_upload_size(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "MAX_ZIP_BYTES", 64)
    with pytest.raises(DeployError) as ei:
        probe.probe(io.BytesIO(good_zip()))
    assert "MB" in str(ei.value)          # 文案要给出上限，否则用户不知道该压到多小


def test_upload_cap_stays_below_extract_cap():
    """上传闸和解压闸的序不能反过来：包放得进来却过不了解压，等于上限没放开。"""
    assert probe.MAX_ZIP_BYTES < zipguard.MAX_TOTAL_BYTES
    assert zipguard.fmt_cap(probe.MAX_ZIP_BYTES) == "1GB"   # 默认 1GB，防止被悄悄退回百 MB 级


def test_failed_probe_leaves_no_staging_dir(tmp_path):
    staging = tmp_path / "staging"
    with pytest.raises(DeployError):
        probe.probe(io.BytesIO(b"not a zip"))
    assert not staging.exists() or not list(staging.iterdir())


def test_take_is_not_consuming():
    """同一份探针要能被再次提交（草稿不合法时用户改完就重来，不该被迫重传大包）。"""
    got = probe.probe(io.BytesIO(good_zip()))
    assert probe.take(got["probe_id"]) is not None
    assert probe.take(got["probe_id"]) is not None


def test_take_unknown_token_is_none():
    assert probe.take("deadbeef") is None
    assert probe.take("") is None


def test_expired_probe_is_purged_with_its_dir():
    got = probe.probe(io.BytesIO(good_zip()))
    entry = probe.take(got["probe_id"])
    d = entry["dir"]
    probe._PROBES[got["probe_id"]]["at"] = time.time() - probe.PROBE_TTL_SECONDS - 1
    assert probe.take(got["probe_id"]) is None
    assert not d.exists()
    assert not entry["staging"].exists()


def test_drop_removes_dir():
    got = probe.probe(io.BytesIO(good_zip()))
    entry = probe.take(got["probe_id"])
    d, staging = entry["dir"], entry["staging"]
    probe.drop(got["probe_id"])
    assert not d.exists()
    assert not staging.exists()          # upload.zip 也在里面，必须一起收掉


# ---- 端点 ----

async def test_probe_endpoint_returns_draft(client):
    r = await client.post("/api/apps/import/probe",
                          files={"file": ("demo.zip", good_zip(), "application/zip")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["probe_id"]
    assert {s["name"] for s in body["services"]} == {"frontend", "backend"}


async def test_probe_endpoint_rejects_traversal_by_name(client):
    blob = make_zip({"../evil.txt": b"x", "backend/requirements.txt": FASTAPI_REQ})
    r = await client.post("/api/apps/import/probe",
                          files={"file": ("demo.zip", blob, "application/zip")})
    assert r.status_code == 400, r.text
    assert "../evil.txt" in r.json()["detail"]


async def test_probe_endpoint_rejects_non_zip(client):
    r = await client.post("/api/apps/import/probe",
                          files={"file": ("demo.zip", b"plain text", "application/zip")})
    assert r.status_code == 400, r.text


async def test_probe_endpoint_has_zero_side_effects(client):
    """探测失败不许留下应用行、端口占用或 apps/ 目录——这条是本票存在的方式。"""
    sf = client.app.state.session_factory
    async with sf() as s:
        before = (await s.execute(text("SELECT count(*) FROM app_project"))).scalar()
        ports = (await s.execute(text("SELECT count(*) FROM app_project WHERE prod_port IS NOT NULL"))).scalar()
    await client.post("/api/apps/import/probe",
                      files={"file": ("demo.zip", b"broken", "application/zip")})
    async with sf() as s:
        assert (await s.execute(text("SELECT count(*) FROM app_project"))).scalar() == before
        assert (await s.execute(
            text("SELECT count(*) FROM app_project WHERE prod_port IS NOT NULL"))).scalar() == ports


async def test_probe_endpoint_requires_login(anon_client):
    r = await anon_client.post("/api/apps/import/probe",
                               files={"file": ("demo.zip", good_zip(), "application/zip")})
    assert r.status_code == 401
