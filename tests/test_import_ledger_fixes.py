# tests/test_import_ledger_fixes.py
"""010-C 审查轮的回归钉（严重项的形状，不是措辞）。

1. **记账不能读截尾后的日志**：`_docker` 只回传末尾 200 行，一次执行几十个文件
   （导入包自带的历史迁移）时靠前的 `OK` 行会被切掉 —— 那些文件不进台账，
   下次执行就**重放进客户现网库**。`run.sh` 边跑边写 history 没有这个问题，
   所以这条是新协议自己引入的。判据必须锚在「全量输出」上。
2. **missing 不能是不可达的分支**：`files` 来自目录 glob，台账记过而盘上被删的文件
   根本不在 `files` 里，所以「遍历 files 找 missing」永远返回空 —— 上一轮的测试是手搓
   一个不存在的文件名才绿的，属于生产不可达的假绿。
"""
import hashlib
import json
from pathlib import Path

import pytest
from sqlalchemy import text

from app.deploy import externaldb, sqlrun
from app.services import app_service
from app.importer import probe as probe_mod

GOOD = "CREATE TABLE IF NOT EXISTS t%d (id INT);\n"


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROCODE_IMPORT_STAGING", str(tmp_path / "staging"))
    monkeypatch.setattr(app_service, "resolve_apps_root", lambda cfg: tmp_path / "apps")
    probe_mod._PROBES.clear()
    yield
    probe_mod._PROBES.clear()


def md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


async def _ret(v):
    return v


class BigOutputSpy:
    """容器输出 N 个文件、每文件 6 行回显，而 `_docker` 只把末尾 200 行还给调用方。"""

    def __init__(self, count, tail_lines=200):
        self.count, self.tail = count, tail_lines
        self.emitted = 0
        self.calls = []          # 「有没有起容器」是这些用例的判据之一，必须记下来

    async def __call__(self, *args, cwd=None, on_line=None, timeout=600):
        self.calls.append([str(a) for a in args])
        env = next((a.split("PENDING=")[1].split() for a in args if a.startswith("PENDING=")), [])
        all_lines = []
        for rel in env:
            all_lines += [f"NOTICE line for {rel}"] * 5 + [f"OK {rel}"]
        all_lines.append("ALL DONE")
        self.emitted = len(all_lines)
        if on_line:
            for line in all_lines:
                got = on_line(line)
                if got is not None:
                    await got
        return 0, "\n".join(all_lines[-self.tail:])


async def _make_app(sf, tmp_path, slug, files):
    def materialize(rp, mapping):
        d = rp / "sqlchange"
        d.mkdir(parents=True, exist_ok=True)
        for name in files:
            (d / name).write_text(GOOD % 1, encoding="utf-8", newline="")

    return await app_service.create_app_project(
        sf, name="截尾", slug=slug, scale="imported", stack="imported", origin="import:zip",
        materialize=materialize,
        manifest={"schema": "zc-app/2", "name": "截尾", "slug": slug, "stack": "imported",
                  "db_mode": externaldb.DB_MODE_EXTERNAL,
                  "services": [{"name": "web", "context": "app", "expose": True,
                                "dev_mode": "build", "container_port": 8000, "health": ["/"]}],
                  "infra": [],
                  "dbs": {"dev": {"host": "10.0.0.5", "port": 5433, "database": "big_dev",
                                  "user": "u", "engine": "postgres",
                                  "container_host": "host.docker.internal"},
                          "prod": {"host": "10.0.0.9", "port": 5433, "database": "big_prod",
                                   "user": "u", "engine": "postgres",
                                   "container_host": "host.docker.internal"}}},
        db_passwords={"dev": "p", "prod": "p"})


async def test_every_ok_line_is_ledged_even_when_docker_truncates_the_log(
        client, tmp_path, monkeypatch):
    """60 个文件 × 6 行 = 360 行输出，只有末尾 200 行回到调用方。

    少记一个文件，下次就是往客户库里重放一次 —— 这类 bug 在小包上看不见，只在大包上炸。
    """
    sf = client.app.state.session_factory
    names = [f"V20261210_{i:02d}_x.sql" for i in range(1, 61)]
    app = await _make_app(sf, tmp_path, "biglog", [])          # 创建时包里没有历史文件
    d = tmp_path / "apps" / "biglog" / "sqlchange"
    d.mkdir(parents=True, exist_ok=True)
    for i, n in enumerate(names, start=1):                     # 之后追加 = 真的待执行
        (d / n).write_text(GOOD % i, encoding="utf-8", newline="")
    spy = BigOutputSpy(len(names))
    monkeypatch.setattr(sqlrun, "_docker", spy)
    monkeypatch.setattr(sqlrun, "ensure_zcnet", lambda: _ret(None))
    monkeypatch.setattr(sqlrun, "build_if_missing", lambda: _ret(None))

    root = tmp_path / "apps" / "biglog"
    pl = sqlrun.PlatformLedger(sf=sf, app_id=app["id"], host="h", port=5433)
    res = await sqlrun.run_external_sqlchange(pl, app_dir=root, env="dev",
                                             cred={"db": "big_dev", "user": "u", "password": "p"})
    assert res["ok"] is True, res["log"]
    assert spy.emitted > 200, spy.emitted          # 确实触发了截尾

    rows = await sqlrun.read_ledger(sf, app_id=app["id"], env="dev")
    assert len(rows) == 60, f"只记了 {len(rows)} 条，丢掉的文件下次会被重放"
    assert {r["filename"] for r in rows} == set(names)


async def test_missing_is_detected_from_the_ledger_not_from_the_directory(client, tmp_path,
                                                                         monkeypatch):
    """已记账的文件被人从盘上删掉：必须响，而不是当成「没有待跑」报绿。"""
    sf = client.app.state.session_factory
    app = await _make_app(sf, tmp_path, "gone", ["V20261210_01_a.sql"])
    d = tmp_path / "apps" / "gone" / "sqlchange"
    await sqlrun.record_ledger(sf, app_id=app["id"], env="dev",
                              results=[{"filename": "V20261210_01_a.sql", "success": True,
                                        "checksum": md5(GOOD % 1)}])
    (d / "V20261210_01_a.sql").unlink()            # 记账之后被删

    spy = BigOutputSpy(0)
    monkeypatch.setattr(sqlrun, "_docker", spy)
    monkeypatch.setattr(sqlrun, "ensure_zcnet", lambda: _ret(None))
    monkeypatch.setattr(sqlrun, "build_if_missing", lambda: _ret(None))
    pl = sqlrun.PlatformLedger(sf=sf, app_id=app["id"], host="h", port=5433)
    res = await sqlrun.run_external_sqlchange(pl, app_dir=tmp_path / "apps" / "gone", env="dev",
                                             cred={"db": "x", "user": "u", "password": "p"})
    assert res["ok"] is False and res["code"] == 2, res
    assert "MISSING" in res["log"], res


def test_plan_pending_reports_ledger_rows_that_vanished_from_disk(tmp_path):
    """纯函数层：missing 由「台账有、目录无」的差集算出来，不靠调用方传 files。"""
    d = tmp_path / "sqlchange"
    d.mkdir(parents=True)
    (d / "V20261210_02_b.sql").write_text(GOOD % 2, encoding="utf-8", newline="")
    plan = sqlrun.plan_pending(d, ["V20261210_02_b.sql"],
                              [{"filename": "V20261210_01_gone.sql", "success": True,
                                "checksum": "zz"}])
    assert plan["missing"] == ["V20261210_01_gone.sql"], plan


def test_never_applied_row_that_vanished_is_not_reported(tmp_path):
    """反向半边：从没成功执行过的文件被删掉，不算 missing——它本来就不该被执行。"""
    d = tmp_path / "sqlchange"
    d.mkdir(parents=True)
    plan = sqlrun.plan_pending(d, [], [{"filename": "V20260101_01_x.sql", "success": False,
                                       "checksum": "z"}])
    assert plan["missing"] == [] and plan["pending"] == []


async def test_failure_rows_carry_error_and_duration(client, tmp_path, monkeypatch):
    """面板上的失败行不能是空白：run.sh 会写 'execution failed'，平台这条也得写。"""
    sf = client.app.state.session_factory
    app = await _make_app(sf, tmp_path, "errrow", [])
    d = tmp_path / "apps" / "errrow" / "sqlchange"
    d.mkdir(parents=True, exist_ok=True)
    (d / "V20261210_01_a.sql").write_text(GOOD % 1, encoding="utf-8", newline="")

    async def fail(*args, cwd=None, on_line=None, timeout=600):
        if on_line:
            for line in ["FAIL V20261210_01_a.sql", "psql: ERROR:  syntax error"]:
                got = on_line(line)
                if got is not None:
                    await got
        return 2, "FAIL V20261210_01_a.sql"
    monkeypatch.setattr(sqlrun, "_docker", fail)
    monkeypatch.setattr(sqlrun, "ensure_zcnet", lambda: _ret(None))
    monkeypatch.setattr(sqlrun, "build_if_missing", lambda: _ret(None))
    pl = sqlrun.PlatformLedger(sf=sf, app_id=app["id"], host="h", port=5433)
    await sqlrun.run_external_sqlchange(pl, app_dir=tmp_path / "apps" / "errrow", env="dev",
                                       cred={"db": "x", "user": "u", "password": "p"})
    rows = await sqlrun.read_ledger(sf, app_id=app["id"], env="dev")
    assert rows and rows[0]["success"] is False
    assert rows[0]["error"], rows[0]                    # 原因不能空着
    assert isinstance(rows[0]["duration_ms"], int), rows[0]


# ==================== 导入包自带的 sqlchange/ 不得重放进现网库 ====================

async def test_shipped_migrations_are_seeded_as_applied_on_external_create(client, tmp_path,
                                                                          monkeypatch):
    """客户的库里本来就有那些表；照「新文件=待执行」跑一次就是历史重放。

    非幂等的 INSERT 翻倍，而且没有任何一步会报错——这是本票最像「成功了所以没事」的失败。
    """
    from app.deploy import manifest as manifest_mod
    sf = client.app.state.session_factory
    names = ["V20260101_01_init.sql", "dev/D20260102_01_seed.sql"]

    def materialize(rp, mapping):
        d = rp / "sqlchange" / "dev"
        d.mkdir(parents=True)
        (rp / "sqlchange" / "V20260101_01_init.sql").write_text(GOOD % 1, encoding="utf-8",
                                                               newline="")
        (d / "D20260102_01_seed.sql").write_text(GOOD % 2, encoding="utf-8", newline="")

    app = await app_service.create_app_project(
        sf, name="重放", slug="replay", scale="imported", stack="imported",
        origin="import:zip", materialize=materialize,
        manifest={"schema": "zc-app/2", "name": "重放", "slug": "replay", "stack": "imported",
                  "db_mode": externaldb.DB_MODE_EXTERNAL,
                  "services": [{"name": "web", "context": "app", "expose": True,
                                "dev_mode": "build", "container_port": 8000, "health": ["/"]}],
                  "infra": [],
                  "dbs": {"dev": {"host": "10.0.0.5", "port": 5433, "database": "rp_dev",
                                  "user": "u", "engine": "postgres",
                                  "container_host": "host.docker.internal"},
                          "prod": {"host": "10.0.0.9", "port": 5433, "database": "rp_prod",
                                   "user": "u", "engine": "postgres",
                                   "container_host": "host.docker.internal"}}},
        db_passwords={"dev": "p", "prod": "p"})
    try:
        root = tmp_path / "apps" / "replay"
        m = manifest_mod.load_manifest(root)
        rows = await sqlrun.read_ledger(sf, app_id=app["id"], env="dev")
        assert {r["filename"] for r in rows} == set(names), rows
        assert all(r["success"] and "import-shipped" in (r["error"] or "") for r in rows), rows
        # 关键的一条：种子之后**没有待跑文件**，第一次预览不会打进客户的库
        d = root / "sqlchange"
        plan = sqlrun.plan_pending(d, sqlrun.segment_files(d, "dev"), rows)
        assert plan["pending"] == [], plan
        assert plan["skipped"] == names, plan
        # 两个环境各记一份，prod 也不能漏（否则发布时同样会重放）
        prod_rows = await sqlrun.read_ledger(sf, app_id=app["id"], env="prod")
        assert {r["filename"] for r in prod_rows} == set(names), prod_rows
    finally:
        async with sf() as s:
            await s.execute(text("DELETE FROM app_project WHERE id = :i"), {"i": app["id"]})
            await s.commit()
    # 删应用 → 台账随 FK CASCADE 回收（直接删行，测的是约束本身，不是删除端点的鉴权）
    assert await sqlrun.read_ledger(sf, app_id=app["id"], env="dev") == []
    assert await sqlrun.read_ledger(sf, app_id=app["id"], env="prod") == []


async def test_managed_import_is_not_seeded(client, tmp_path):
    """反向半边：平台托管档的库是新建的空库，那些文件本来就该被执行——不许被抹成「已跑过」。"""
    sf = client.app.state.session_factory

    def materialize(rp, mapping):
        d = rp / "sqlchange"
        d.mkdir(parents=True)
        (d / "V20260101_01_init.sql").write_text(GOOD % 1, encoding="utf-8", newline="")

    app = await app_service.create_app_project(
        sf, name="托管", slug="noseed", scale="imported", stack="imported",
        origin="import:zip", materialize=materialize,
        manifest={"schema": "zc-app/2", "name": "托管", "slug": "noseed", "stack": "imported",
                  "db_mode": None,
                  "services": [{"name": "web", "context": "app", "expose": True,
                                "dev_mode": "build", "container_port": 8000, "health": ["/"]}],
                  "infra": [], "dbs": {}})
    try:
        assert await sqlrun.read_ledger(sf, app_id=app["id"], env="dev") == []
    finally:
        await client.delete(f"/api/apps/{app['id']}")


# ==================== 未交付引擎：在执行之前就说，而不是让 psql 报「连不上」 ====================

async def test_mysql_runs_in_process_and_never_starts_a_container(client, tmp_path, monkeypatch):
    """票 011 之后 MySQL 由平台进程 + 驱动执行（ADR-0087 决策 2）：
    既不该报「未交付」，也不该起那个跑 psql 的迁移容器。台账仍走同一份平台表。"""
    from app.deploy import mysqlrun
    sf = client.app.state.session_factory
    app = await _make_app(sf, tmp_path, "myeng", [])
    d = tmp_path / "apps" / "myeng" / "sqlchange"
    d.mkdir(parents=True, exist_ok=True)
    (d / "V20261210_01_a.sql").write_text(GOOD % 1, encoding="utf-8", newline="")
    spy = BigOutputSpy(1)
    monkeypatch.setattr(sqlrun, "_docker", spy)
    monkeypatch.setattr(sqlrun, "ensure_zcnet", lambda: _ret(None))
    monkeypatch.setattr(sqlrun, "build_if_missing", lambda: _ret(None))
    ran = []

    async def fake_run_file(cred, sql_text, **kw):
        ran.append(sql_text)
        return {"ok": True, "applied": 1, "skipped": 0, "failed": None, "log": "APPLIED x"}
    monkeypatch.setattr(mysqlrun, "run_file", fake_run_file)
    pl = sqlrun.PlatformLedger(sf=sf, app_id=app["id"], host="h", port=3306, engine="mysql")
    res = await sqlrun.run_external_sqlchange(pl, app_dir=tmp_path / "apps" / "myeng", env="dev",
                                             cred={"db": "x", "user": "u", "password": "p"})
    assert res["ok"] is True, res
    assert len(ran) == 1, ran
    assert spy.calls == [], "MySQL 不该起迁移容器（那条路是 psql）"
    rows = await sqlrun.read_ledger(sf, app_id=app["id"], env="dev")
    assert [r["filename"] for r in rows] == ["V20261210_01_a.sql"], rows
    assert rows[0]["success"] is True, rows[0]


async def test_still_undelivered_engine_refuses(client, tmp_path, monkeypatch):
    """反向半边：没接的引擎依旧明确拒绝，并且不动客户的库。"""
    sf = client.app.state.session_factory
    app = await _make_app(sf, tmp_path, "oeng", [])
    d = tmp_path / "apps" / "oeng" / "sqlchange"
    d.mkdir(parents=True, exist_ok=True)
    (d / "V20261210_01_a.sql").write_text(GOOD % 1, encoding="utf-8", newline="")
    spy = BigOutputSpy(1)
    monkeypatch.setattr(sqlrun, "_docker", spy)
    monkeypatch.setattr(sqlrun, "ensure_zcnet", lambda: _ret(None))
    monkeypatch.setattr(sqlrun, "build_if_missing", lambda: _ret(None))
    pl = sqlrun.PlatformLedger(sf=sf, app_id=app["id"], host="h", port=1521, engine="oracle")
    res = await sqlrun.run_external_sqlchange(pl, app_dir=tmp_path / "apps" / "oeng", env="dev",
                                             cred={"db": "x", "user": "u", "password": "p"})
    assert res["ok"] is False and res["code"] == 2, res
    assert "NOT SUPPORTED" in res["log"] and "oracle" in res["log"], res["log"]
    assert spy.calls == []


# ==================== 发布与 Agent 的分派也要有测试（010-B 栽过的同一形状）====================

async def test_publish_migrate_routes_external_to_the_platform_ledger(client, tmp_path,
                                                                     monkeypatch):
    from app.deploy import prod
    sf = client.app.state.session_factory
    app = await _make_app(sf, tmp_path, "pubwire", ["V20261210_01_a.sql"])
    root = tmp_path / "apps" / "pubwire"
    from app.deploy import manifest as manifest_mod
    m = manifest_mod.load_manifest(root)
    tried, seen = [], {}

    async def legacy(app_dir, env, cred, on_log=None):
        tried.append("run_sqlchange")
        return {"ok": True, "code": 0, "log": ""}

    async def external(pl, *, app_dir, env, cred, on_log=None):
        tried.append("run_external_sqlchange")
        seen.update(env=env, host=pl.host, engine=pl.engine)
        return {"ok": True, "code": 0, "log": "OK V20261210_01_a.sql"}
    monkeypatch.setattr(prod, "run_sqlchange", legacy)
    monkeypatch.setattr(prod, "run_external_sqlchange", external)
    res = await prod.publish_migrate(sf, app["id"], {"slug": "pubwire", "stack": "imported"},
                                    root, {"db": "big_prod", "user": "u", "password": "p"}, None)
    assert tried == ["run_external_sqlchange"], tried
    assert seen["env"] == "prod" and seen["host"] == "host.docker.internal", seen
    assert res["ok"] is True
    assert m.db_mode == externaldb.DB_MODE_EXTERNAL      # 夹具本身没走样


async def test_publish_migrate_keeps_the_legacy_entry_for_managed_apps(client, tmp_path,
                                                                      monkeypatch):
    from app.deploy import prod
    sf = client.app.state.session_factory
    app = await _make_app(sf, tmp_path, "pubwire2", ["V20261210_01_a.sql"])
    root = tmp_path / "apps" / "pubwire2"
    # 把落盘清单改回平台托管档：分派读的就是这份文件（不是调用方给的开关）
    meta = json.loads((root / "app.json").read_text(encoding="utf-8"))
    meta["db_mode"] = None
    meta["dbs"] = {}
    (root / "app.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8",
                                   newline="")
    tried = []

    async def legacy(app_dir, env, cred, on_log=None):
        tried.append(("run_sqlchange", env))
        return {"ok": True, "code": 0, "log": "ALL DONE"}

    async def external(*a, **kw):
        tried.append("run_external_sqlchange")
        return {"ok": True, "code": 0, "log": ""}
    monkeypatch.setattr(prod, "run_sqlchange", legacy)
    monkeypatch.setattr(prod, "run_external_sqlchange", external)
    await prod.publish_migrate(sf, app["id"], {"slug": "pubwire2", "stack": "imported"},
                              root, {"db": "x_prod", "user": "u", "password": "p"}, None)
    assert tried == [("run_sqlchange", "prod")], tried


async def test_diag_status_reports_seeded_files_as_applied(client, tmp_path, monkeypatch):
    """Agent 的 sqlchange_status 分派（010-B 审查抓过「第三个入口」，这条不能只靠真栈）。"""
    import types
    from app.agent import diag_tools
    sf = client.app.state.session_factory
    app = await _make_app(sf, tmp_path, "diagw", ["V20261210_01_a.sql"])
    from app.deploy import engine as engine_mod
    monkeypatch.setattr(diag_tools, "_app_of", lambda ctx: _ret(app))
    monkeypatch.setattr(engine_mod, "_app_root",
                        lambda sf_, app_: _ret(tmp_path / "apps" / "diagw"))
    ctx = types.SimpleNamespace(session_factory=sf, app=app)
    got = await diag_tools._sqlchange_status(ctx)
    assert got["ok"] is True, got
    dev = got["envs"]["dev"]
    assert dev["ledger"] == "platform", dev
    assert dev["pending"] == [], dev            # 刚导入的文件是「已执行」，不是「全待执行」
    assert dev["credential"] is True, dev       # 不许报成「库没供给、状态不可知」
