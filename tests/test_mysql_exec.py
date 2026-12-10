# tests/test_mysql_exec.py
"""MySQL 执行器的纯函数层（票 011 / ADR-0087）。

为什么需要 `information_schema` 判断层，而不是「把 SQL 写成幂等的」：
MySQL 8 没有 `ADD COLUMN IF NOT EXISTS` 也没有 `CREATE INDEX IF NOT EXISTS`
（MariaDB 才有），而且 **DDL 隐式提交**——一个文件跑到一半失败，前半的结构已经落库、
台账却记的是失败，重试时那句 `CREATE TABLE` 会撞「table already exists」而永远卡死。
所以执行器必须逐句判断存在性，让重试可达。

分段语义与 `frontend/src/utils/sqlSplit.js` 那份状态机对齐（同一套「只有普通代码态的分号
才算结束」的规则），另加 MySQL 特有的 `#` 行注释与 `DELIMITER` 块。
"""
import hashlib

import pytest

from app.deploy import externaldb, mysqlrun
from app.deploy.manifest import IMPORTED_STACK, SCHEMA_V2
from app.services import app_service


def md5(s):
    return hashlib.md5(s.encode("utf-8")).hexdigest()


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(app_service, "resolve_apps_root", lambda cfg: tmp_path / "apps")


async def _make_app(sf, tmp_path, slug, files):
    def materialize(rp, mapping):
        (rp / "sqlchange").mkdir(parents=True, exist_ok=True)

    return await app_service.create_app_project(
        sf, name="mysql", slug=slug, scale=IMPORTED_STACK, stack=IMPORTED_STACK,
        origin="import:zip", materialize=materialize,
        manifest={"schema": SCHEMA_V2, "name": "mysql", "slug": slug,
                  "stack": IMPORTED_STACK, "db_mode": externaldb.DB_MODE_EXTERNAL,
                  "services": [{"name": "web", "context": "app", "expose": True,
                                "dev_mode": "build", "container_port": 8000,
                                "health": ["/"]}],
                  "infra": [],
                  "dbs": {"dev": {"host": "h", "port": 3306, "database": "d",
                                  "user": "u", "engine": "mysql",
                                  "container_host": "c"},
                          "prod": {"host": "h", "port": 3306, "database": "p",
                                   "user": "u", "engine": "mysql",
                                   "container_host": "c"}}},
        db_passwords={"dev": "x", "prod": "x"})

# ==================== 分段 ====================

def test_plain_statements_split_on_semicolons():
    got = [s["sql"] for s in mysqlrun.split_mysql_statements(
        "CREATE TABLE a (id int);\nINSERT INTO a VALUES (1);\n")]
    assert got == ["CREATE TABLE a (id int)", "INSERT INTO a VALUES (1)"]


def test_semicolon_inside_a_string_is_not_a_boundary():
    got = [s["sql"] for s in mysqlrun.split_mysql_statements("INSERT INTO a VALUES ('x;y');")]
    assert got == ["INSERT INTO a VALUES ('x;y')"]


def test_semicolon_inside_backticks_and_double_quotes_is_not_a_boundary():
    got = [s["sql"] for s in mysqlrun.split_mysql_statements(
        'CREATE TABLE `we;ird` (id int);\nALTER TABLE t ADD COLUMN "c;d" int;\n')]
    assert len(got) == 2 and "we;ird" in got[0]


@pytest.mark.parametrize("comment", ["-- 注释里有 ; 分号\nSELECT 1;",
                                     "# 井号注释里有 ; 分号\nSELECT 1;",
                                     "/* 块注释里有 ; 分号 */\nSELECT 1;"])
def test_semicolons_inside_comments_are_not_boundaries(comment):
    """要钉的是「注释里的分号不切句」，不是「注释被剥掉」。

    注释保留在语句文本里，与 `sqlSplit.js` 同规则：它不改变可执行性，
    却让行号与后端报错对得上原文（剥掉之后报的行号指向错位的地方）。
    """
    got = [s["sql"] for s in mysqlrun.split_mysql_statements(comment)]
    assert len(got) == 1, got
    assert got[0].endswith("SELECT 1"), got
    assert got[0].startswith(("--", "#", "/*")), got


def test_pure_comment_file_yields_nothing_executable():
    assert mysqlrun.split_mysql_statements("-- 只有注释\n# 还是注释\n") == []


def test_delimiter_block_stays_one_statement():
    """存储过程体里有分号；没有 DELIMITER 感知就会被切碎，每片都是语法错误。"""
    src = ("DELIMITER ;;\n"
           "CREATE PROCEDURE p() BEGIN INSERT INTO a VALUES (1); INSERT INTO a VALUES (2); END;;\n"
           "DELIMITER ;\n"
           "SELECT 1;\n")
    got = [s["sql"] for s in mysqlrun.split_mysql_statements(src)]
    assert len(got) == 2, got
    assert got[0].startswith("CREATE PROCEDURE") and got[0].count(";") == 2, got[0]
    assert got[1] == "SELECT 1"


def test_unclosed_quote_sends_the_rest_as_one_statement():
    """与 JS 那份同规则：不抛、不瞎猜切点，把剩下的整段交出去让后端报错。"""
    got = [s["sql"] for s in mysqlrun.split_mysql_statements(
        "SELECT 1;\nINSERT INTO a VALUES ('没闭合;")]
    assert len(got) == 2 and got[1].startswith("INSERT INTO a VALUES ('没闭合;")


def test_start_line_is_reported_for_each_statement():
    """第二条从它**文本**的开始行算起——前导注释留在 sql 里，行号也就指着注释那一行。"""
    got = mysqlrun.split_mysql_statements("SELECT 1;\n\n-- c\nSELECT 2;\n")
    assert [s["startLine"] for s in got] == [1, 3]


# ==================== 存在性判断（幂等的真正来源）====================

def guard(sql):
    return mysqlrun.parse_guard(sql)


def test_create_table_guard():
    g = guard("CREATE TABLE note (id int)")
    assert g == {"kind": "table", "table": "note"}


def test_create_table_if_not_exists_needs_no_guard():
    """作者已经写了 IF NOT EXISTS，多查一次信息模式只是浪费。"""
    assert guard("CREATE TABLE IF NOT EXISTS note (id int)") is None


def test_add_column_guard():
    g = guard("ALTER TABLE `dbo`.`note` ADD COLUMN body text")
    assert g == {"kind": "column", "table": "dbo.note", "column": "body"}


def test_create_index_guard():
    g = guard("CREATE INDEX note_body_idx ON note (body)")
    assert g == {"kind": "index", "table": "note", "index": "note_body_idx"}


def test_drop_statements_are_never_guarded():
    """删就是删：给 DROP 加存在性判断会把「删不掉」这种真问题变成静默跳过。"""
    assert guard("DROP TABLE note") is None
    assert guard("ALTER TABLE note DROP COLUMN body") is None


def test_dml_is_never_guarded():
    """INSERT/UPDATE 的幂等是文件作者的责任，台账保证「每文件一次」已经够了。"""
    assert guard("INSERT INTO note VALUES (1)") is None
    assert guard("UPDATE note SET body = 'x'") is None


def test_guard_queries_carry_the_database_so_two_same_name_db_are_not_confused():
    q = mysqlrun.guard_query(guard("CREATE TABLE note (id int)"), schema="orders_dev")
    assert "information_schema.tables" in q["sql"]
    assert q["params"]["schema"] == "orders_dev"


# ==================== 计划：把「跑不跑」和「存在性事实」分开 ====================

def test_plan_skips_what_already_exists():
    stmts = ["CREATE TABLE note (id int)", "ALTER TABLE note ADD COLUMN body text",
             "INSERT INTO note VALUES (1)"]
    exists = {("table", "note"): True, ("column", "note", "body"): False}
    plan = mysqlrun.plan_statements(stmts, exists, schema="orders_dev")
    assert [(p["sql"], p["action"]) for p in plan] == [
        (stmts[0], "skip"), (stmts[1], "run"), (stmts[2], "run")]
    assert plan[0]["reason"] == "exists"


def test_plan_unguarded_statements_always_run():
    plan = mysqlrun.plan_statements(["DROP TABLE gone"], {}, schema="s")
    assert plan[0]["action"] == "run"


def test_plan_keeps_statement_order():
    """顺序就是语义：建表在插数据之前，乱序会把一个正确的文件变成失败的文件。"""
    stmts = ["CREATE TABLE a (id int)", "INSERT INTO a VALUES (1)", "CREATE INDEX i ON a (id)"]
    plan = mysqlrun.plan_statements(stmts, {}, schema="s")
    assert [p["sql"] for p in plan] == stmts


def test_empty_script_plans_to_nothing():
    assert mysqlrun.plan_statements([], {}, schema="s") == []


# ==================== 文件级执行（注入连接，测语义而非驱动）====================

class FakeDb:
    """一台「已经存在某些结构」的 MySQL：query 回答 information_schema，execute 记账。"""

    def __init__(self, existing):
        self.existing = set(existing)
        self.executed = []

    async def query(self, sql, params):
        if "information_schema.tables" in sql:
            return 1 if ("table", params["table"]) in self.existing else 0
        if "information_schema.columns" in sql:
            return 1 if ("column", params["table"], params["column"]) in self.existing else 0
        if "information_schema.statistics" in sql:
            return 1 if ("index", params["table"], params["index"]) in self.existing else 0
        raise AssertionError(f"不该查这个: {sql}")

    async def execute(self, sql):
        self.executed.append(sql)


async def test_partial_failure_becomes_retriable():
    """这张票的全部理由：DDL 隐式提交，失败的文件重试时不能撞自己的前半段。"""
    db = FakeDb({("table", "note")})             # 上次已经建好表，卡在别的语句上
    script = ("CREATE TABLE note (id int);\n"
              "INSERT INTO note VALUES (1);\n")
    got = await mysqlrun.run_file({"db": "d"}, script, query=db.query, execute=db.execute)
    assert got["ok"] is True, got
    assert got["skipped"] == 1 and got["applied"] == 1
    assert db.executed == ["INSERT INTO note VALUES (1)"]      # 没有再建一次表


async def test_failure_stops_and_reports_the_reason():
    """MySQL 没有文件级事务，一句失败就停在句上——原因必须带出去，否则面板只有一个退出码。"""
    async def boom(sql):
        raise RuntimeError("Unknown column 'x'")
    got = await mysqlrun.run_file({"db": "d"}, "SELECT 1; SELECT 2;", query=FakeDb(set()).query,
                                  execute=boom)
    assert got["ok"] is False
    assert "Unknown column" in got["failed"], got
    assert got["applied"] == 0


async def test_notes_are_reported_per_statement():
    seen = []
    async def note(x):
        seen.append(x)
    await mysqlrun.run_file({"db": "d"}, "CREATE TABLE note (id int);",
                            query=FakeDb({("table", "note")}).query,
                            execute=FakeDb(set()).execute, on_note=note)
    assert seen == [("skip", "CREATE TABLE note (id int)")], seen


async def test_no_transaction_wrapper_is_claimed():
    """MySQL 的 DDL 隐式提交：不许在日志或返回里假装「单事务」。"""
    got = await mysqlrun.run_file({"db": "d"}, "CREATE TABLE a (i int);",
                                  query=FakeDb(set()).query, execute=FakeDb(set()).execute)
    joined = got["log"].lower()
    assert "transaction" not in joined and "rollback" not in joined


# ==================== 与数据轨编排的接线 ====================

async def test_migrate_engine_url_uses_the_host_view():
    """平台进程直连，用的是**宿主视角**；容器视角那一栏留给 PG 的迁移容器。"""
    url = mysqlrun.engine_url({"host": "10.0.0.7", "port": 3307, "db": "app",
                               "user": "u", "password": "p",
                               "container_host": "host.docker.internal"})
    assert "10.0.0.7:3307/app" in url and url.startswith("mysql+aiomysql://"), url
    assert "host.docker.internal" not in url


async def test_ledger_rows_shape_matches_the_pg_path():
    """两条引擎路要能共用同一份记账代码，否则平台侧会出现第二份台账语义。"""
    got = await mysqlrun.run_file({"db": "d"}, "SELECT 1;", query=FakeDb(set()).query,
                                  execute=FakeDb(set()).execute)
    assert {"ok", "applied", "skipped", "failed", "log"} <= set(got)


# ==================== 结构快照（非 PG 的取结构）====================

def test_structure_sql_selects_tables_columns_and_types():
    sql = mysqlrun.STRUCTURE_SQL
    assert "information_schema.tables" in sql and "information_schema.columns" in sql
    assert ":schema" in sql


def test_structure_rows_render_as_comparable_ddl():
    """渲染成与 pg_dump 同形状的 CREATE TABLE 文本，破坏性闸门的解析器才能共用一份。"""
    rows = [("note", "id", "int", "NO", "PRI"),
            ("note", "body", "text", "YES", ""),
            ("user", "id", "bigint", "NO", "PRI")]
    text = mysqlrun.render_structure(rows)
    assert text.count("CREATE TABLE") == 2
    assert "CREATE TABLE note" in text and "id int NOT NULL" in text
    assert "body text" in text and "NULL" not in text.split("body text")[0][-8:]
    # 表与列的顺序必须稳定，否则同一份库两次取结构会被当成「变更」
    assert text.index("note") < text.index("user")
    assert mysqlrun.render_structure(rows) == text


# ==================== 与文件级台账的接缝（真栈抓出来的一条）====================

async def test_mysql_path_honours_the_file_level_ledger(client, tmp_path, monkeypatch):
    """已记账的文件**整文件跳过**，不因语句级判断而重跑。

    真栈验收抓到过这个：MySQL 那条路原来遍历目录里所有文件，把语句级的存在性判断当成
    了文件级记账的替代——于是同一个文件里的裸 `INSERT` 每次执行都再跑一遍（1062/1136）。
    语句判断解决的是「部分失败后能重试」，「每文件一次」仍归台账管（ADR-0083 决策 7）。
    """
    from app.deploy import sqlrun as _sqlrun
    sf = client.app.state.session_factory
    app = await _make_app(sf, tmp_path, "mysqlonce", [])
    d = tmp_path / "apps" / "mysqlonce" / "sqlchange"
    d.mkdir(parents=True, exist_ok=True)
    (d / "V20260101_01_a.sql").write_text("INSERT INTO note VALUES (1);", encoding="utf-8",
                                         newline="")
    (d / "V20260102_01_b.sql").write_text("INSERT INTO note VALUES (2);", encoding="utf-8",
                                         newline="")
    # 第一个文件已经记过账
    await _sqlrun.record_ledger(sf, app_id=app["id"], env="dev", results=[
        {"filename": "V20260101_01_a.sql", "success": True,
         "checksum": md5("INSERT INTO note VALUES (1);")}])
    ran = []

    async def fake_run_file(cred, text_, **kw):
        ran.append(text_)
        return {"ok": True, "applied": 1, "skipped": 0, "failed": None, "log": "APPLIED x"}
    from app.deploy import mysqlrun as _m
    monkeypatch.setattr(_m, "run_file", fake_run_file)
    pl = _sqlrun.PlatformLedger(sf=sf, app_id=app["id"], host="h", port=3306, engine="mysql")
    got = await _sqlrun.run_external_sqlchange(pl, app_dir=tmp_path / "apps" / "mysqlonce",
                                              env="dev", cred={"db": "d", "user": "u",
                                                               "password": "p"})
    assert got["ok"] is True, got
    assert ran == ["INSERT INTO note VALUES (2);"], ran      # 只有未记账的那个跑了
