# app/services/db_admin_service.py
"""应用 DB 操作台服务层（设计 docs/superpowers/specs/2026-09-28-app-db-admin-design.md）。

连接策略：按请求以 dbcred.{slug}.{env} 凭据、基于运行时平台引擎 URL 派生目标库连接，用完 dispose。
不能用 app_config.database_url()——测试里它读环境变量返回默认库，而非 create_app 注入的测试 URL；
app.state.engine.url 才是当前进程真实连接的实例/端口。安全：标识符 quote_ident 转义 + 值参数绑定。
"""
import re
import time

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.deploy import externaldb
from app.deploy.errors import DeployError

ENV_WHITELIST = ("dev", "prod")
_DDL_KEYWORDS = {"create", "alter", "drop", "truncate", "comment"}
# 粗剥注释用：只判「还剩不剩内容」，不理解字符串字面量（完整的状态机在 sqlSplit，Ticket 004）。
_LINE_COMMENT_RE = re.compile(r"--[^\n]*")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)


def validate_env(env: str) -> None:
    if env not in ENV_WHITELIST:
        raise DeployError(f"非法环境: {env}（仅 {'/'.join(ENV_WHITELIST)}）", status=400)


def _dialect_of(conn) -> str:
    """连接的方言名；替身/未暴露 dialect 的连接按平台默认的 postgresql 处理。"""
    return getattr(getattr(conn, "dialect", None), "name", "") or "postgresql"


def quote_ident(name: str, dialect: str = "postgresql") -> str:
    """按方言包裹标识符并转义内部引号（PG 双引号、MySQL 反引号），防标识符注入。"""
    if dialect == "mysql":
        return "`" + name.replace("`", "``") + "`"
    return '"' + name.replace('"', '""') + '"'


def classify_op(sql: str) -> str:
    stripped = sql.lstrip().lower()
    head = stripped.split(None, 1)[0] if stripped.strip() else ""
    if head in _DDL_KEYWORDS:
        return "ddl"
    if head in ("insert", "update", "delete"):
        return head
    if head == "select":
        # SELECT ... INTO 会建表写入；含函数调用式写（setval/pg_sleep 等）不当纯读处理。
        if re.search(r"\binto\b", stripped):
            return "other"
        return "select"
    return "other"


def has_executable_content(sql: str) -> bool:
    """去掉空白与注释后还剩内容，才算一条真要送给数据库的语句。"""
    if not sql:
        return False
    return bool(_BLOCK_COMMENT_RE.sub(" ", _LINE_COMMENT_RE.sub(" ", sql)).strip())


def target_engine_url(request, cred: dict) -> str:
    """以当前平台引擎 URL 为底座派生目标库连接。

    没有 `host` 的凭据（平台自建的五个栈与托管档导入应用）仍沿用同实例的 host/port——
    那条假设对它们是**对的**。外部直连的登记带 host（ADR-0084），派生规则收在
    `externaldb.cred_engine_url`，与 Agent 侧共用一份。
    """
    return externaldb.cred_engine_url(request.app.state.engine.url, cred)


async def log_operation(sf, *, app_id: int, actor_user_id, env: str, op_type: str,
                        sql_text, target_table, status: str, affected=None,
                        error=None, duration_ms=None, source: str = "console",
                        session_id=None) -> None:
    """向平台库 db_operation_log 写一条审计（成功/失败均调）。

    source 区分写入方：console=人工操作台，agent=聊天页数据库工具（此时 session_id 记会话）。"""
    async with sf() as s:
        await s.execute(text(
            "INSERT INTO db_operation_log (app_id, actor_user_id, env, op_type, sql_text, "
            "target_table, status, affected, error, duration_ms, source, session_id) "
            "VALUES (:a, :u, :e, :o, :q, :t, :st, :af, :er, :d, :src, :sid)"),
            {"a": app_id, "u": actor_user_id, "e": env, "o": op_type, "q": sql_text,
             "t": target_table, "st": status, "af": affected, "er": error, "d": duration_ms,
             "src": source, "sid": session_id})
        await s.commit()


async def _cred_or_409(request, slug: str, env: str) -> dict:
    from app.deploy.provision import read_cred
    cred = await read_cred(request.app.state.session_factory, slug, env)
    if not cred:
        raise DeployError(f"库 {slug}_{env} 凭据缺失（未供给或已删除）", status=409)
    return cred


async def tables_of(conn) -> list[dict]:
    """当前 schema 下的基表与视图（connection 级核心；REST 与 Agent 工具共用）。"""
    schema = "DATABASE()" if _dialect_of(conn) == "mysql" else "'public'"
    rows = (await conn.execute(text(
        f"SELECT table_name AS name, table_type AS type FROM information_schema.tables "
        f"WHERE table_schema = {schema} ORDER BY table_name"))).mappings().all()
    return [dict(r) for r in rows]


async def list_tables(request, slug: str, env: str) -> list[dict]:
    """列 public schema（MySQL 为当前库）下基表与视图（information_schema 参数化，无注入面）。"""
    cred = await _cred_or_409(request, slug, env)
    eng = create_async_engine(target_engine_url(request, cred))
    try:
        async with eng.connect() as conn:
            await _apply_timeout(conn)
            return await tables_of(conn)
    finally:
        await eng.dispose()


async def _table_columns_pk(conn, table: str) -> dict | None:
    """在给定 conn 上读该表的列/主键（绑定参数查 information_schema）；表不存在返回 None。
    供 table_schema 与 table_data 复用，避免 table_data 为做存在性校验另起一个引擎。"""
    schema = "DATABASE()" if _dialect_of(conn) == "mysql" else "'public'"
    exists = (await conn.execute(text(
        f"SELECT 1 FROM information_schema.tables WHERE table_schema={schema} AND table_name=:t"),
        {"t": table})).first()
    if not exists:
        return None
    cols = (await conn.execute(text(
        f"SELECT column_name AS name, data_type AS type, is_nullable AS nullable, "
        f"column_default AS {quote_ident('default', _dialect_of(conn))} "
        f"FROM information_schema.columns "
        f"WHERE table_schema={schema} AND table_name=:t ORDER BY ordinal_position"),
        {"t": table})).mappings().all()
    pk = (await conn.execute(text(
        f"SELECT kcu.column_name AS c FROM information_schema.table_constraints tc "
        f"JOIN information_schema.key_column_usage kcu "
        f"  ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema "
        f"  AND tc.table_name = kcu.table_name "
        f"WHERE tc.constraint_type='PRIMARY KEY' AND tc.table_schema={schema} AND tc.table_name=:t "
        f"ORDER BY kcu.ordinal_position"), {"t": table})).scalars().all()
    return {
        "columns": [{"name": c["name"], "type": c["type"],
                     "nullable": c["nullable"] == "YES", "default": c["default"]}
                    for c in cols],
        "primary_key": list(pk),
    }


async def _mysql_indexes(conn, table: str) -> list[dict]:
    """MySQL 的索引读自 information_schema.statistics；渲染成与 PG indexdef 同形的文本。"""
    rows = (await conn.execute(text(
        "SELECT index_name AS name, column_name AS col, non_unique AS non_unique "
        "FROM information_schema.statistics "
        "WHERE table_schema = DATABASE() AND table_name = :t "
        "ORDER BY index_name, seq_in_index"), {"t": table})).mappings().all()
    grouped: dict[str, dict] = {}
    for r in rows:
        g = grouped.setdefault(str(r["name"]), {"unique": not int(r["non_unique"] or 0), "cols": []})
        g["cols"].append(r["col"])
    out = []
    for name in sorted(grouped):
        g = grouped[name]
        cols = ", ".join(quote_ident(str(c), "mysql") for c in g["cols"])
        prefix = "UNIQUE INDEX" if g["unique"] else "INDEX"
        out.append({"name": name, "definition": f"{prefix} {quote_ident(name, 'mysql')} ({cols})"})
    return out


async def schema_of(conn, table: str) -> dict:
    """单表列/主键/索引（connection 级核心；REST 与 Agent 工具共用）。表不存在 → DeployError(404)。"""
    base = await _table_columns_pk(conn, table)
    if base is None:
        raise DeployError(f"表不存在: {table}", status=404)
    if _dialect_of(conn) == "mysql":
        return {**base, "indexes": await _mysql_indexes(conn, table)}
    idx = (await conn.execute(text(
        "SELECT indexname AS name, indexdef AS definition FROM pg_indexes "
        "WHERE schemaname='public' AND tablename=:t ORDER BY indexname"),
        {"t": table})).mappings().all()
    return {**base, "indexes": [dict(i) for i in idx]}


async def table_schema(request, slug: str, env: str, table: str) -> dict:
    """读列/主键/索引。table 作绑定参数查 information_schema；不存在 → DeployError(404)。"""
    cred = await _cred_or_409(request, slug, env)
    eng = create_async_engine(target_engine_url(request, cred))
    try:
        async with eng.connect() as conn:
            await _apply_timeout(conn)
            return await schema_of(conn, table)
    finally:
        await eng.dispose()


MAX_PAGE_SIZE = 500


async def table_data(request, slug: str, env: str, table: str, *, page: int = 1,
                     size: int = 50, sort: str | None = None, dirn: str = "asc") -> dict:
    """分页取数。单请求一个引擎/一条连接内完成存在性校验 + 排序列白名单 + 取数。
    排序列必须是该表实际列（白名单），方向 asc|desc，其余 400；标识符 quote_ident 转义。"""
    cred = await _cred_or_409(request, slug, env)
    if dirn not in ("asc", "desc"):
        raise DeployError(f"非法排序方向: {dirn}", status=400)
    if not (1 <= size <= MAX_PAGE_SIZE):
        raise DeployError(f"size 需在 1..{MAX_PAGE_SIZE}", status=400)
    if page < 1:
        raise DeployError("page 需 >= 1", status=400)
    eng = create_async_engine(target_engine_url(request, cred))
    try:
        async with eng.connect() as conn:
            await _apply_timeout(conn)
            dialect = _dialect_of(conn)
            base = await _table_columns_pk(conn, table)  # 顺带做表存在性 404
            if base is None:
                raise DeployError(f"表不存在: {table}", status=404)
            valid_cols = {c["name"] for c in base["columns"]}
            order_sql = ""
            if sort:
                if sort not in valid_cols:
                    raise DeployError(f"非法排序列: {sort}", status=400)
                order_sql = f" ORDER BY {quote_ident(sort, dialect)} {dirn.upper()}"
            tbl = quote_ident(table, dialect)
            total = (await conn.execute(text(f"SELECT count(*) FROM {tbl}"))).scalar()
            offset = (page - 1) * size
            rows = (await conn.execute(text(
                f"SELECT * FROM {tbl}{order_sql} LIMIT :lim OFFSET :off"),
                {"lim": size, "off": offset})).mappings().all()
        cols = [c["name"] for c in base["columns"]]
        return {"columns": cols, "rows": [dict(r) for r in rows],
                "total": int(total), "truncated": total > offset + len(rows)}
    finally:
        await eng.dispose()


SELECT_ROW_CAP = 5000
STATEMENT_TIMEOUT = "15s"


def _timeout_ms() -> int:
    """把 STATEMENT_TIMEOUT（如 "15s" / "500ms" / "2"）换成 MySQL 要的毫秒整数。"""
    raw = str(STATEMENT_TIMEOUT).strip().lower()
    try:
        if raw.endswith("ms"):
            return max(int(float(raw[:-2])), 1)
        if raw.endswith("s"):
            return max(int(float(raw[:-1]) * 1000), 1)
        return max(int(float(raw) * 1000), 1)
    except ValueError:
        return 15000


async def _apply_timeout(conn) -> None:
    """SELECT 的库侧超时护栏：PG 走 statement_timeout 文本，MySQL 走毫秒整数（只作用于 SELECT）。"""
    if _dialect_of(conn) == "mysql":
        await conn.exec_driver_sql(f"SET SESSION max_execution_time = {_timeout_ms()}")
    else:
        await conn.exec_driver_sql(f"SET statement_timeout = '{STATEMENT_TIMEOUT}'")


async def execute_one(conn, sql: str) -> dict:
    """在**已打开的连接**上执行一条 SQL 并返回结果字典（不建连、不 dispose、不记审计）。

    有返回列 → rows（截断 SELECT_ROW_CAP）；否则 → affected。
    SELECT 类：外层包 `SELECT * FROM (<sql>) LIMIT cap+1` 在库侧即截断（不把整表 fetchall 进内存、防 OOM），
    并加 statement_timeout 护栏；写/DDL 不加超时（用户承担）。
    子查询包裹要求内层是合法 SELECT 源（重复输出列名等极端情形可能报错，属管控台可接受限制）。
    包裹时内层前后各补一个换行：否则以 `--` 行注释收尾的 SELECT 会把右括号和 LIMIT 一起注释掉。
    关键：SQLAlchemy 2.0 默认「commit as you go」，写完必须显式 conn.commit()，否则
    连接关闭即回滚——写/DDL 不落库却返回成功、审计误记 success。异常原样上抛给调用方。

    单条 execute_sql 与批量 execute_batch **共用本函数**：护栏（超时/行数上限/提交时机）只此一份，
    两条路径不各写一套，避免行为漂移。"""
    op = classify_op(sql)
    if op == "select":
        await _apply_timeout(conn)
        inner = sql.strip().rstrip(";")
        # 换行不可省：内层以 `--` 收尾时，同一行上的 `) AS _zc_cap LIMIT n` 会被注释吃掉。
        capped = f"SELECT * FROM (\n{inner}\n) AS _zc_cap LIMIT {SELECT_ROW_CAP + 1}"
        result = await conn.exec_driver_sql(capped)
    else:
        result = await conn.exec_driver_sql(sql)
    if result.returns_rows:
        cols = list(result.keys())
        fetched = result.fetchall()  # select 至多 cap+1 行；写/RETURNING 一般小量
        truncated = len(fetched) > SELECT_ROW_CAP
        rows = [dict(zip(cols, r)) for r in fetched[:SELECT_ROW_CAP]]
        await conn.commit()  # SELECT 提交无害；带副作用的 SELECT（如 INTO）需此提交才落库
        return {"kind": "rows", "columns": cols, "rows": rows, "truncated": truncated}
    affected = int(result.rowcount or 0)
    await conn.commit()  # 写/DDL 必须显式提交
    return {"kind": "affected", "affected": max(affected, 0)}


async def execute_sql(request, slug: str, env: str, sql: str) -> dict:
    """直连执行一条 SQL：建连/销毁与结果体分开，结果体一律走 execute_one（护栏单一来源）。
    异常原样上抛给 API 层记审计。"""
    cred = await _cred_or_409(request, slug, env)
    eng = create_async_engine(target_engine_url(request, cred))
    try:
        async with eng.connect() as conn:
            return await execute_one(conn, sql)
    finally:
        await eng.dispose()


async def run_batch_on(conn, statements: list[str]) -> list[dict]:
    """在**已打开的连接**上按序执行多条 SQL，逐条返回结果（不建连、不记审计）。

    遇错即停：某条抛异常 → 该条 {status:'error', error:str(e)}，其后所有可执行条
    {status:'skipped'} 并立即 break。**不回滚**已成功的条目——每条在 execute_one 内已各自提交，
    整体回滚反而会把用户已经看到的成功结果抹掉（ADR 0007）。

    两条不进结果集的语句：
    - 空白/纯注释段不送 PG：PG 对空语句报错会让一个杂散空段误停整批；也不占结果位。
    - index 始终是**原数组下标**，调用方据此显示"第 N 条"，不靠数组长度猜。

    REST 批量端点与 Agent 的 db_write 共用本函数：串行语义只此一份（规格 2026-10-30 §2）。"""
    results = []
    for index, sql in enumerate(statements):
        if not has_executable_content(sql):
            continue
        t0 = time.monotonic()
        item = {"index": index, "op": classify_op(sql), "sql": sql}
        try:
            outcome = await execute_one(conn, sql)
        except Exception as e:
            item.update(status="error", error=str(e),
                        duration_ms=int((time.monotonic() - t0) * 1000))
            results.append(item)
            for j in range(index + 1, len(statements)):
                if has_executable_content(statements[j]):
                    results.append({"index": j, "op": classify_op(statements[j]),
                                    "sql": statements[j], "status": "skipped"})
            break
        item.update(status="ok", duration_ms=int((time.monotonic() - t0) * 1000), **outcome)
        results.append(item)
    return results


async def audit_batch(sf, *, app_id: int, actor_user_id, env: str, results: list[dict],
                      source: str = "console", session_id=None) -> None:
    """把 run_batch_on 的逐条结果落成逐条审计——skipped 的不留痕（没执行的事
    记 success 或 error 都是凭空捏造一条执行记录）。"""
    for it in results:
        if it["status"] == "skipped":
            continue
        ok = it["status"] == "ok"
        await log_operation(
            sf, app_id=app_id, actor_user_id=actor_user_id, env=env,
            op_type=it["op"], sql_text=it["sql"], target_table=None,
            status="success" if ok else "error",
            affected=(it["affected"] if it["kind"] == "affected" else len(it["rows"])) if ok else None,
            error=None if ok else it["error"], duration_ms=it["duration_ms"],
            source=source, session_id=session_id)


async def execute_batch(request, slug: str, env: str, statements: list[str]) -> list[dict]:
    """同一引擎/同一连接内**按序**执行多条 SQL，逐条返回结果（不记审计）。

    只建一次连接：N 条语句重连 N 次既慢又会让"已成功的语句"落在不同会话里。
    审计留到调用方逐条写（audit_batch，保持 service 只管执行、上层只管归属/留痕的分工）。

    异常原样上抛（不缀号、不做行号定位），错误原文是用户唯一能拿去改 SQL 的东西。
    建连阶段的异常仍上抛给调用方——那时一条都没执行，没有可展示的逐条结果。"""
    cred = await _cred_or_409(request, slug, env)
    eng = create_async_engine(target_engine_url(request, cred))
    try:
        async with eng.connect() as conn:
            return await run_batch_on(conn, statements)
    finally:
        await eng.dispose()


async def list_audit(sf, app_id: int, *, env: str | None = None, op: str | None = None,
                     limit: int = 100) -> list[dict]:
    """读平台库 db_operation_log（归属校验在 API 层 _load_app 已做）。env/op 可选过滤，limit 上限 500。"""
    limit = min(max(int(limit), 1), 500)
    clauses, params = ["app_id = :a"], {"a": app_id, "lim": limit}
    if env:
        clauses.append("env = :e"); params["e"] = env
    if op:
        clauses.append("op_type = :o"); params["o"] = op
    async with sf() as s:
        rows = (await s.execute(text(
            "SELECT id, env, op_type, sql_text, target_table, status, affected, error, "
            "duration_ms, ts FROM db_operation_log WHERE " + " AND ".join(clauses) +
            " ORDER BY ts DESC LIMIT :lim"), params)).mappings().all()
    return [{**dict(r), "ts": r["ts"].isoformat()} for r in rows]
