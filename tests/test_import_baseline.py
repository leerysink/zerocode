# tests/test_import_baseline.py
"""初始化 SQL 落成数据轨基线（票 006a）。

要钉住的四件事：
1. 基线文件名必须过发布侧的命名闸——否则导入应用第一次发布红在「文件名不规范」上，
   那是我们自己造的灯。
2. 基线在 dev 上**跑一次**（记账后跳过），不是每次重启重放。
3. 初始化 SQL 跑坏时创建必须整体回滚，不留「已创建但预览必红」的应用。
4. 暂存树里的路径选择不能越界。
"""
import io
import json
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import text

from app.deploy import baseline, sqlrun
from app.deploy.errors import DeployError
from app.deploy.prod import scan_sqlchange
from app.importer import probe as probe_mod
from app.services import app_service

PG_INIT = ("CREATE TABLE IF NOT EXISTS note (id serial PRIMARY KEY, body text);\n"
           "INSERT INTO note (body) VALUES ('第一条');\n")
BAD_INIT = "CREATE TABLE broken (id int);\nSELECT 1 FROM 不存在的东西;\n"


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            zi = zipfile.ZipInfo(name)
            zi.external_attr = 0o644 << 16
            z.writestr(zi, data)
    buf.seek(0)
    return buf.read()


def zipped(init_sql=None):
    files = {"app/Dockerfile": "FROM python:3.12-slim\nEXPOSE 8000\n",
             "app/index.html": "<h1>x</h1>"}
    if init_sql is not None:
        files["db/init.sql"] = init_sql
    return make_zip(files)


SERVICES = [{"name": "web", "context": "app", "expose": True, "build": "dockerfile",
             "container_port": 8000, "dev_mode": "build", "health": ["/"], "env": {}}]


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


async def probe_id(client, init_sql=PG_INIT):
    r = await client.post("/api/apps/import/probe",
                          files={"file": ("d.zip", zipped(init_sql), "application/zip")})
    assert r.status_code == 200, r.text
    return r.json()["probe_id"]


# ---- 纯函数 ----

def test_baseline_name_shape():
    assert baseline.baseline_name("20261209") == "V20261209_00_baseline.sql"


def test_baseline_name_rejects_a_bad_date():
    with pytest.raises(DeployError):
        baseline.baseline_name("2026-12-09")


def test_staged_name_passes_the_publish_naming_gate(tmp_path):
    """命名闸不认识它就是自己造的红灯：导入应用第一次发布必红。"""
    baseline.stage(tmp_path, PG_INIT, today="20261209")
    assert scan_sqlchange(tmp_path) == []


def test_stage_writes_verbatim_with_lf(tmp_path):
    name = baseline.stage(tmp_path, "CREATE TABLE a (i int);\r\n", today="20261209")
    got = (tmp_path / "sqlchange" / name).read_bytes()
    assert b"\r\n" not in got          # 与 deploy/ 产物同一条纪律：CRLF 会让 psql 读出怪东西
    assert got.endswith(b"\n")


def test_restaging_same_content_is_idempotent_but_different_content_refuses(tmp_path):
    baseline.stage(tmp_path, PG_INIT, today="20261209")
    assert baseline.stage(tmp_path, PG_INIT, today="20261209")
    with pytest.raises(DeployError) as ei:
        baseline.stage(tmp_path, "CREATE TABLE other (i int);", today="20261209")
    assert "内容不同" in str(ei.value)


def test_empty_sql_is_refused(tmp_path):
    with pytest.raises(DeployError):
        baseline.stage(tmp_path, "   \n-- 只有注释 \n", today="20261209")


def test_read_choice_stays_inside_the_tree(tmp_path):
    (tmp_path / "db").mkdir()
    (tmp_path / "db" / "init.sql").write_text(PG_INIT, encoding="utf-8")
    assert "note" in baseline.read_choice(tmp_path, "db/init.sql")
    with pytest.raises(DeployError):
        baseline.read_choice(tmp_path, "../outside.sql")
    with pytest.raises(DeployError):
        baseline.read_choice(tmp_path, "db/nope.sql")
    with pytest.raises(DeployError):
        baseline.read_choice(tmp_path, "notes.txt")


def test_read_choice_reports_a_non_utf8_file(tmp_path, ):
    (tmp_path / "db").mkdir()
    (tmp_path / "db" / "gbk.sql").write_bytes("CREATE TABLE 备注 (i int);".encode("gbk"))
    with pytest.raises(DeployError) as ei:
        baseline.read_choice(tmp_path, "db/gbk.sql")
    assert "UTF-8" in str(ei.value)


# ---- 创建链上的一次性执行 ----

async def test_baseline_creates_the_table_and_books_it(client, apps_root):
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json={
        "probe_id": pid, "name": "带基线", "slug": "blreuse",
        "services": SERVICES, "infra": [], "sql_file": "db/init.sql"})
    assert r.status_code == 201, r.text
    app = r.json()
    try:
        root = apps_root / app["slug"]
        staged = list((root / "sqlchange").glob("V*_00_baseline.sql"))
        assert staged, sorted(p.name for p in (root / "sqlchange").iterdir())

        from app.deploy.provision import read_cred
        cred = await read_cred(client.app.state.session_factory, app["slug"], "dev")
        # 表在、种子在：说明基线真的跑过，而不是只落了个文件
        from sqlalchemy.ext.asyncio import create_async_engine
        eng = create_async_engine(cred_url(cred, "blreuse"))
        try:
            async with eng.connect() as c:
                rows = (await c.execute(text("SELECT body FROM note"))).scalars().all()
                booked = (await c.execute(
                    text("SELECT filename FROM sqlchange_history WHERE success"))).scalars().all()
        finally:
            await eng.dispose()
        assert rows == ["第一条"]
        assert any(n.startswith("V") and n.endswith("_00_baseline.sql") for n in booked), booked
    finally:
        await client.delete(f"/api/apps/{app['id']}")


async def test_second_migration_skips_the_booked_baseline(client, apps_root):
    """跑一次、之后跳过：重放一份带 INSERT 的基线会让种子翻倍。"""
    pid = await probe_id(client)
    r = await client.post("/api/apps/import", json={
        "probe_id": pid, "name": "跳过验证", "slug": "blskip",
        "services": SERVICES, "infra": [], "sql_file": "db/init.sql"})
    assert r.status_code == 201, r.text
    app = r.json()
    try:
        from app.deploy.provision import read_cred
        root = apps_root / app["slug"]
        cred = await read_cred(client.app.state.session_factory, app["slug"], "dev")
        res = await sqlrun.run_sqlchange(root, "dev", cred)
        assert res["ok"], res["log"][-400:]
        assert any(line.startswith("SKIP V") for line in res["log"].splitlines()), res["log"]
    finally:
        await client.delete(f"/api/apps/{app['id']}")


async def test_broken_init_sql_rolls_the_whole_creation_back(client, apps_root):
    """初始化 SQL 跑坏必须在创建时就响并回滚，而不是留下一个预览必红的应用。"""
    pid = await probe_id(client, init_sql=BAD_INIT)
    sf = client.app.state.session_factory
    async with sf() as s:
        before = (await s.execute(text("SELECT count(*) FROM app_project"))).scalar()
    r = await client.post("/api/apps/import", json={
        "probe_id": pid, "name": "坏基线", "slug": "blbad",
        "services": SERVICES, "infra": [], "sql_file": "db/init.sql"})
    assert r.status_code == 400, r.text
    assert "初始化 SQL" in r.json()["detail"]
    async with sf() as s:
        assert (await s.execute(text("SELECT count(*) FROM app_project"))).scalar() == before
    assert not (apps_root / "blbad").exists()
    # 库也必须回收：回滚只留一条空库是最难发现的泄漏
    admin = "postgresql+asyncpg://zerocode:zerocode123@localhost:5433/postgres"
    from sqlalchemy.ext.asyncio import create_async_engine
    eng = create_async_engine(admin)
    try:
        async with eng.connect() as c:
            assert (await c.execute(text(
                "SELECT 1 FROM pg_database WHERE datname='blbad_dev'"))).first() is None
    finally:
        await eng.dispose()


async def test_no_sql_file_still_creates_with_empty_data_track(client, apps_root):
    """不选初始化 SQL 也要能建：空数据轨是合法态（表由后续 D 文件建）。"""
    pid = await probe_id(client, init_sql=None)
    r = await client.post("/api/apps/import", json={
        "probe_id": pid, "name": "空轨", "slug": "blnone",
        "services": SERVICES, "infra": []})
    assert r.status_code == 201, r.text
    app = r.json()
    try:
        assert (apps_root / app["slug"] / "sqlchange").is_dir()
        assert list((apps_root / app["slug"] / "sqlchange").iterdir()) == []
    finally:
        await client.delete(f"/api/apps/{app['id']}")


def cred_url(cred, slug):
    return (f"postgresql+asyncpg://{cred['user']}:{cred['password']}"
            f"@localhost:5433/{cred['db']}")
