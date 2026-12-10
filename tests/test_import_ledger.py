# tests/test_import_ledger.py
"""外部直连的迁移执行与平台台账（票 010-C / ADR-0083 决策 4）。

要钉住三件事，每件都有对应的坏结局：

1. **记账落在平台库**：给客户库执行 SQL 的那条命令里**不能出现任何建表或写入**——不是
   「跑了也不写」，而是根本没有写台账的能力。往客户 schema 里塞一张平台表是静默改结构。
2. **篡改检测在碰客户库之前**：平台侧比 md5，命中就拒绝起容器。今天 run.sh 是「边跑边查
   history」，等于先动了几十个库才发现某个文件被改过。
3. **存量路径一字不动**：五栈与托管档仍走应用库的 sqlchange_history；`run_sqlchange` 这个
   名字仍然是唯一入口（存量测试桩在它上面，绕过它等于同时废掉那些桩）。
"""
import hashlib
import re
from pathlib import Path

import pytest
from sqlalchemy import text

from app.deploy import engine, externaldb, sqlrun
from app.deploy.manifest import IMPORTED_STACK, SCHEMA_V2
from app.importer import probe as probe_mod
from app.services import app_service

GOOD = "CREATE TABLE IF NOT EXISTS t1 (id INT);\n"
OTHER = "CREATE TABLE IF NOT EXISTS t2 (id INT);\n"

DEV_CONN = {"host": "10.0.0.5", "port": 5433, "database": "cust_dev", "user": "cust_ro",
            "engine": "postgres", "container_host": "host.docker.internal",
            "container_port": 5433}
PROD_CONN = {"host": "10.0.0.9", "port": 5433, "database": "cust_prod", "user": "cust_rw",
             "engine": "postgres", "container_host": "192.168.65.254", "container_port": 5433}


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROCODE_IMPORT_STAGING", str(tmp_path / "staging"))
    monkeypatch.setattr(app_service, "resolve_apps_root", lambda cfg: tmp_path / "apps")
    probe_mod._PROBES.clear()
    yield
    probe_mod._PROBES.clear()


def md5(text_: str) -> str:
    return hashlib.md5(text_.encode("utf-8")).hexdigest()


def write_sql(root: Path, files: dict[str, str]) -> Path:
    d = Path(root) / "sqlchange"
    for name, body in files.items():
        p = d / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8", newline="")
    return d


def row(fname, *, success=True, checksum="abc"):
    return {"filename": fname, "success": success, "checksum": checksum}


async def _ret(value):
    return value


class DockerSpy:
    """像真 `_docker` 那样**逐行回调**，返回值只是截尾后的日志。

    记账读的是回调流而不是返回值（`_docker` 把日志截到末尾 200 行，靠前的标记行会丢），
    所以替身必须模拟这条契约——否则桩本身就把被测行为糊过去了。
    """

    def __init__(self, code=0, log="OK V20261210_01_a.sql\nALL DONE\n"):
        self.calls = []
        self.code, self.log = code, log

    async def __call__(self, *args, cwd=None, on_line=None, timeout=600):
        self.calls.append([str(a) for a in args])
        if on_line:
            for line in self.log.splitlines():
                await on_line(line)
        return self.code, self.log


async def _noop():
    return None


async def _stub_runner(monkeypatch, spy):
    monkeypatch.setattr(sqlrun, "_docker", spy)
    monkeypatch.setattr(sqlrun, "ensure_zcnet", _noop)
    monkeypatch.setattr(sqlrun, "build_if_missing", _noop)


async def _make_app(sf, tmp_path, slug):
    def materialize(rp, mapping):
        (rp / "sqlchange").mkdir(parents=True, exist_ok=True)

    return await app_service.create_app_project(
        sf, name="台账", slug=slug, scale=IMPORTED_STACK, stack=IMPORTED_STACK,
        origin="import:zip", materialize=materialize,
        manifest={"schema": SCHEMA_V2, "name": "台账", "slug": slug, "stack": IMPORTED_STACK,
                  "db_mode": externaldb.DB_MODE_EXTERNAL,
                  "services": [{"name": "web", "context": "app", "expose": True,
                                "dev_mode": "build", "container_port": 8000, "health": ["/"],
                                "env": {}}],
                  "infra": [], "dbs": {"dev": DEV_CONN, "prod": PROD_CONN}},
        db_passwords={"dev": "p1", "prod": "p2"})


def app_dir_of(tmp_path, slug) -> Path:
    return tmp_path / "apps" / slug


# ==================== 纯函数：待跑清单 ====================

def test_no_ledger_means_every_file_is_pending(tmp_path):
    d = write_sql(tmp_path, {"V20261210_01_a.sql": GOOD, "V20261210_02_b.sql": OTHER})
    files = sqlrun.segment_files(d, "dev")
    plan = sqlrun.plan_pending(d, files, [])
    assert plan["pending"] == files and plan["tampered"] == []


def test_applied_file_with_same_checksum_is_skipped(tmp_path):
    d = write_sql(tmp_path, {"V20261210_01_a.sql": GOOD})
    plan = sqlrun.plan_pending(d, ["V20261210_01_a.sql"],
                              [row("V20261210_01_a.sql", checksum=md5(GOOD))])
    assert plan["pending"] == [] and plan["skipped"] == ["V20261210_01_a.sql"]


def test_applied_file_that_changed_is_tampered_not_pending(tmp_path):
    """已记账的文件被改动 = 篡改。它必须**不进** pending，否则下一步就是拿改动后的正文重放。"""
    d = write_sql(tmp_path, {"V20261210_01_a.sql": OTHER})
    plan = sqlrun.plan_pending(d, ["V20261210_01_a.sql"],
                              [row("V20261210_01_a.sql", checksum=md5(GOOD))])
    assert plan["tampered"] == ["V20261210_01_a.sql"] and plan["pending"] == []


def test_failed_file_is_pending_again(tmp_path):
    """success=false 代表「试过但没成」：与 run.sh 同语义，下次重试。"""
    d = write_sql(tmp_path, {"V20261210_01_a.sql": GOOD})
    plan = sqlrun.plan_pending(d, ["V20261210_01_a.sql"],
                              [row("V20261210_01_a.sql", success=False, checksum=md5(GOOD))])
    assert plan["pending"] == ["V20261210_01_a.sql"]


def test_ledger_is_per_environment_segment(tmp_path):
    """两段允许同名文件（ADR-0040）：prod 的台账不能顶掉 dev 的待跑判定。"""
    d = write_sql(tmp_path, {"dev/V20261210_01_x.sql": GOOD, "prod/V20261210_01_x.sql": OTHER})
    files = sqlrun.segment_files(d, "dev")
    assert files == ["dev/V20261210_01_x.sql"]
    plan = sqlrun.plan_pending(d, files, [row("prod/V20261210_01_x.sql", checksum=md5(OTHER))])
    assert plan["pending"] == ["dev/V20261210_01_x.sql"]


def test_recorded_file_missing_on_disk_is_reported(tmp_path):
    d = write_sql(tmp_path, {"V20261210_01_a.sql": GOOD})
    plan = sqlrun.plan_pending(d, ["V20261210_01_gone.sql"], [])
    assert plan["pending"] == [] and plan["missing"] == ["V20261210_01_gone.sql"]


# ==================== 纯函数：容器输出怎么读 ====================

def test_run_log_is_parsed_into_rows():
    log = ("OK V20261210_01_a.sql\nOK dev/V20261210_02_b.sql\n"
           "FAIL dev/V20261210_03_c.sql\npsql: ERROR:  syntax error")
    out = sqlrun.parse_migrate_log(log)
    assert [(r["filename"], r["success"]) for r in out] == [
        ("V20261210_01_a.sql", True), ("dev/V20261210_02_b.sql", True),
        ("dev/V20261210_03_c.sql", False)]


def test_only_line_initial_oks_count_as_results():
    """行首锚定：回显正文里一句 `echo 'OK notreal.sql'` 不该被当成记账依据。"""
    out = sqlrun.parse_migrate_log("some noise OK notreal.sql\nOK V20261210_09_x.sql\n")
    assert [r["filename"] for r in out] == ["V20261210_09_x.sql"]


# ==================== 命令形状 ====================

def test_external_command_carries_no_ledger_writes():
    cmd = " ".join(sqlrun.EXTERNAL_MIGRATE_CMD).lower()
    assert "create table" not in cmd
    assert "sqlchange_history" not in cmd
    assert "insert" not in cmd
    assert "--single-transaction" in cmd and "on_error_stop=1" in cmd


def test_external_command_stops_at_the_first_failure():
    cmd = " ".join(sqlrun.EXTERNAL_MIGRATE_CMD)
    assert re.search(r"rc=2[^\n]*break|break[^\n]*rc=2", cmd), cmd


# ==================== 执行（容器桩住，钉参数与记账）====================

async def test_run_targets_the_container_view_and_records(client, tmp_path, monkeypatch):
    sf = client.app.state.session_factory
    app = await _make_app(sf, tmp_path, "extmig")
    d = write_sql(app_dir_of(tmp_path, "extmig"), {"V20261210_01_a.sql": GOOD})
    spy = DockerSpy()
    await _stub_runner(monkeypatch, spy)

    res = await sqlrun.run_external_sqlchange(
        sqlrun.PlatformLedger(sf=sf, app_id=app["id"], host="host.docker.internal", port=5433),
        app_dir=app_dir_of(tmp_path, "extmig"), env="dev",
        cred={"db": "cust_dev", "user": "cust_ro", "password": "p"})
    assert res["ok"] is True, res["log"]

    args = spy.calls[0]
    assert args[0] == "run" and "--rm" in args and "zcnet" in args
    assert args[args.index("--entrypoint") + 1] == "sh", args
    envs = [a for a in args if "=" in a and not a.startswith("-")]
    assert "TARGET_HOST=host.docker.internal" in envs, envs
    assert "TARGET_PORT=5433" in envs, envs
    assert "PENDING=V20261210_01_a.sql" in envs, envs
    assert "PGPASSWORD=p" in envs, envs

    rows = await sqlrun.read_ledger(sf, app_id=app["id"], env="dev")
    assert [r["filename"] for r in rows] == ["V20261210_01_a.sql"]
    assert rows[0]["success"] is True and rows[0]["checksum"] == md5(GOOD)


async def test_tampered_file_refuses_before_any_container_starts(client, tmp_path, monkeypatch):
    """红线：篡改必须在起容器之前判掉——否则客户库被写了一半才被拒。"""
    sf = client.app.state.session_factory
    app = await _make_app(sf, tmp_path, "exttamp")
    d = write_sql(app_dir_of(tmp_path, "exttamp"), {"V20261210_01_a.sql": OTHER})   # 已被改动
    await sqlrun.record_ledger(sf, app_id=app["id"], env="dev",
                              results=[{"filename": "V20261210_01_a.sql", "success": True,
                                        "checksum": md5(GOOD)}])
    spy = DockerSpy()
    await _stub_runner(monkeypatch, spy)

    res = await sqlrun.run_external_sqlchange(
        sqlrun.PlatformLedger(sf=sf, app_id=app["id"], host="h", port=5432),
        app_dir=app_dir_of(tmp_path, "exttamp"), env="dev",
        cred={"db": "cust_dev", "user": "u", "password": "p"})
    assert res["ok"] is False and res["code"] == 3, res
    # 判据锚在机器可读的那个标记上（与 run.sh 的 TAMPER 同词），不是某句中文的措辞
    assert res["log"].startswith("TAMPER"), res["log"]
    assert spy.calls == [], "篡改检测没能拦住容器"
    # 台账不许被这次拒绝改写
    rows = await sqlrun.read_ledger(sf, app_id=app["id"], env="dev")
    assert rows[0]["checksum"] == md5(GOOD)


async def test_failure_is_ledged_as_failed_not_erased(client, tmp_path, monkeypatch):
    """失败也要记账：它既是面板上的 failed，也是下次重试的依据。"""
    sf = client.app.state.session_factory
    app = await _make_app(sf, tmp_path, "extfail")
    write_sql(app_dir_of(tmp_path, "extfail"), {"V20261210_01_a.sql": GOOD})
    spy = DockerSpy(code=2, log="FAIL V20261210_01_a.sql\npsql: ERROR\n")
    await _stub_runner(monkeypatch, spy)
    res = await sqlrun.run_external_sqlchange(
        sqlrun.PlatformLedger(sf=sf, app_id=app["id"], host="h", port=5432),
        app_dir=app_dir_of(tmp_path, "extfail"), env="dev",
        cred={"db": "cust_dev", "user": "u", "password": "p"})
    assert res["ok"] is False
    rows = await sqlrun.read_ledger(sf, app_id=app["id"], env="dev")
    assert rows and rows[0]["success"] is False


async def test_second_run_skips_the_ledged_file(client, tmp_path, monkeypatch):
    """票面验收：同一个文件第二次执行被跳过（记账真的生效，而不是每次都重跑）。"""
    sf = client.app.state.session_factory
    app = await _make_app(sf, tmp_path, "exttwice")
    write_sql(app_dir_of(tmp_path, "exttwice"), {"V20261210_01_a.sql": GOOD})
    spy = DockerSpy()
    await _stub_runner(monkeypatch, spy)
    pl = sqlrun.PlatformLedger(sf=sf, app_id=app["id"], host="h", port=5432)
    await sqlrun.run_external_sqlchange(pl, app_dir=app_dir_of(tmp_path, "exttwice"),
                                       env="dev",
                                       cred={"db": "cust_dev", "user": "u", "password": "p"})
    assert len(spy.calls) == 1
    res = await sqlrun.run_external_sqlchange(pl, app_dir=app_dir_of(tmp_path, "exttwice"),
                                             env="dev",
                                             cred={"db": "cust_dev", "user": "u", "password": "p"})
    assert res["ok"] is True
    assert len(spy.calls) == 1, "已记账的文件第二次又起容器跑了"


async def test_managed_path_still_uses_the_container_ledger(tmp_path, monkeypatch):
    """反向半边：不给 platform_ledger 时，`run_sqlchange` 的行为一字不变（存量测试的桩仍有效）。"""
    d = write_sql(tmp_path, {"V20261210_01_a.sql": GOOD})
    spy = DockerSpy(log="OK V20261210_01_a.sql\n")
    await _stub_runner(monkeypatch, spy)
    res = await sqlrun.run_sqlchange(tmp_path, "dev",
                                    {"db": "order_dev", "user": "u", "password": "p"})
    assert res["ok"] is True
    joined = " ".join(spy.calls[0])
    assert "PENDING" not in joined and "--entrypoint" not in spy.calls[0]
    assert "TARGET_DB=order_dev" in joined


# ==================== 读取侧分派 ====================

async def test_ledger_state_dispatches(client, tmp_path, monkeypatch):
    sf = client.app.state.session_factory
    app = await _make_app(sf, tmp_path, "ledg4")
    await sqlrun.record_ledger(sf, app_id=app["id"], env="dev",
                              results=[{"filename": "V20261210_01_a.sql", "success": True,
                                        "checksum": "s1"}])
    seen = {}

    async def fake_history(url, sql):
        seen["sql"] = sql
        return [{"filename": "from_app_db.sql", "success": True}]
    monkeypatch.setattr(sqlrun, "history_rows", fake_history)

    ext = await sqlrun.ledger_state(sf, app_id=app["id"], env="dev", external=True,
                                   cred={"db": "x", "user": "u", "password": "p"})
    assert [r["filename"] for r in ext] == ["V20261210_01_a.sql"]
    assert seen == {}                                   # 一次都不碰客户的库

    managed = await sqlrun.ledger_state(sf, app_id=app["id"], env="dev", external=False,
                                       cred={"db": "order_dev", "user": "u", "password": "p"})
    assert [r["filename"] for r in managed] == ["from_app_db.sql"]
    assert "sqlchange_history" in seen["sql"]


async def test_ledger_upserts_one_row_per_target(client, tmp_path):
    sf = client.app.state.session_factory
    app = await _make_app(sf, tmp_path, "ledg1")
    await sqlrun.record_ledger(sf, app_id=app["id"], env="dev",
                              results=[{"filename": "V20261210_01_a.sql", "success": True,
                                        "checksum": "s1", "duration_ms": 10}])
    await sqlrun.record_ledger(sf, app_id=app["id"], env="dev",
                              results=[{"filename": "V20261210_01_a.sql", "success": False,
                                        "checksum": "s2", "error": "boom"}])
    rows = await sqlrun.read_ledger(sf, app_id=app["id"], env="dev")
    assert len(rows) == 1, rows
    assert rows[0]["success"] is False and rows[0]["checksum"] == "s2" and rows[0]["error"] == "boom"


async def test_ledger_is_scoped_by_app_and_env(client, tmp_path):
    sf = client.app.state.session_factory
    a = await _make_app(sf, tmp_path, "ledg2")
    b = await _make_app(sf, tmp_path, "ledg3")
    await sqlrun.record_ledger(sf, app_id=a["id"], env="dev",
                              results=[{"filename": "V20261210_01_a.sql", "success": True,
                                        "checksum": "s1"}])
    await sqlrun.record_ledger(sf, app_id=a["id"], env="prod",
                              results=[{"filename": "V20261210_01_a.sql", "success": False,
                                        "checksum": "s1"}])
    assert (await sqlrun.read_ledger(sf, app_id=a["id"], env="dev"))[0]["success"] is True
    assert (await sqlrun.read_ledger(sf, app_id=a["id"], env="prod"))[0]["success"] is False
    assert await sqlrun.read_ledger(sf, app_id=b["id"], env="dev") == []
    async with sf() as s:                              # FK CASCADE：删应用即清台账
        await s.execute(text("DELETE FROM app_project WHERE id = :i"), {"i": a["id"]})
        await s.commit()
    assert await sqlrun.read_ledger(sf, app_id=a["id"], env="dev") == []


# ==================== 容器视角地址（迁移走应用容器那条路）====================

def test_container_target_comes_from_the_registration():
    m = externaldb.conn_from_raw(DEV_CONN, "dev")
    assert (m["container_host"], m["container_port"]) == ("host.docker.internal", 5433)


def test_migrate_context_is_none_for_managed_apps():
    m = manifest_of(db_mode=None)
    assert externaldb.migrate_context(None, app_id=1, env="dev", manifest=m) is None


def manifest_of(**over):
    from app.deploy.manifest import manifest_from_v2
    return manifest_from_v2({"schema": SCHEMA_V2, "name": "n", "slug": "s",
                             "stack": IMPORTED_STACK, "ports": {"prod": 1, "dev": 2},
                             "services": [{"name": "web", "context": "app", "expose": True,
                                           "dev_mode": "build", "container_port": 8000,
                                           "health": ["/"]}],
                             "infra": [], **over})
