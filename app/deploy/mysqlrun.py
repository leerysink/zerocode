# app/deploy/mysqlrun.py
"""MySQL 的幂等执行器（票 011 / ADR-0087）。

**为什么必须逐句判断存在性**：MySQL 8 没有 `ADD COLUMN IF NOT EXISTS`，也没有
`CREATE INDEX IF NOT EXISTS`（那是 MariaDB 的），而它的 **DDL 隐式提交**——一个文件跑到一半
失败时，前半的结构变更已经落库、台账记的却是失败。若执行器只是把整个文件原样再送一遍，
重试就会撞 `Table 'x' already exists` 而**永远卡在这个文件上**。
`information_schema` 判断层的作用不是「让 SQL 幂等」，而是**让重试可达**：
已存在的结构跳过，没做完的接着做。

执行位置与 PostgreSQL 那条不同，这是刻意的：PG 走一次性容器里的 `psql`（复用镜像、
不动 v1 compose 文本），MySQL 走**平台进程 + 驱动**（ADR-0087 决策 2）。因此连的是
登记里的**宿主视角**地址，不是容器视角那一栏。

分段的状态机与 `frontend/src/utils/sqlSplit.js` 同规则（只有站在普通代码态的分号才算
语句结束），另加 MySQL 特有的 `#` 行注释与 `DELIMITER` 块。两份实现跨语言无法复用，
所以语义靠同名测试用例对齐——改一边必须同步另一边，否则控制台里能跑的文件到迁移里会被切坏。
"""
from __future__ import annotations

import re

DELIMITER_RE = re.compile(r"^\s*DELIMITER\s+(\S+)\s*$", re.I)
_WS = " \t\r\n"


class UnsupportedScript(RuntimeError):
    """脚本里有平台**无法安全切分**的构造。

    策略是拒绝而不是猜：这类构造一旦被当注释丢掉，台账会记 success，而客户的库里根本没有
    那个对象——静默丢结构比一次红着的失败坏得多（ADR-0087）。
    """


def _skip_quoted(text: str, i: int, quote: str) -> int:
    """返回引号结束后的下标；没闭合返回 -1。

    `''` / `""` 与**反斜杠转义**都要认——后者是 mysqldump 的默认输出（`'a\\'b'`）。
    只认 doubled quote 的话，含撇号的数据行会把闭合引号吃掉、把后面几条语句并成一条。
    反引号标识符没有反斜杠转义这回事，所以只对两种引号生效。
    """
    escaped = quote in ("'", '"')
    j = i + 1
    while j < len(text):
        if escaped and text[j] == "\\":
            j += 2
            continue
        if text[j] == quote:
            if j + 1 < len(text) and text[j + 1] == quote:
                j += 2
                continue
            return j + 1
        j += 1
    return -1


def _skip_line_comment(text: str, i: int) -> int:
    nl = text.find("\n", i)
    return len(text) if nl == -1 else nl        # 换行交回主循环计数，行号才不漏


def _skip_block_comment(text: str, i: int) -> int:
    """MySQL 的 `/* */` 不嵌套（与 PG 不同），找第一个 `*/` 即为终点；未闭合返回 -1。

    返回 -1 而不是 `len(text)` 是有意的：未闭合块注释必须整段交出去让后端报错。
    当成「注释到文末」丢掉，`/* oops\\nSELECT 1;` 就成了「没有可执行内容」，
    然后台账记 success——那是静默丢结构。
    """
    end = text.find("*/", i + 2)
    return -1 if end == -1 else end + 2


def _region_end(text: str, i: int) -> int:
    """i 处若是引号/注释起点，返回其结束后的下标；否则返回 i；未闭合返回 -1。"""
    ch = text[i]
    if ch in ("'", '"', "`"):
        return _skip_quoted(text, i, ch)
    if ch == "#":
        return _skip_line_comment(text, i)
    if ch == "-" and i + 1 < len(text) and text[i + 1] == "-":
        # MySQL 的规则是 `--` 后必须跟空白或行尾才算注释。无条件当注释会吞掉
        # `SET @x = 1--2` 的行尾分号，这条语句因此与下一条并成一条（审查实测）。
        nxt = text[i + 2] if i + 2 < len(text) else "\n"
        if nxt in " \t\r\n":
            return _skip_line_comment(text, i)
        return i
    if ch == "/" and i + 1 < len(text) and text[i + 1] == "*":
        after = text[i + 2] if i + 2 < len(text) else ""
        if after == "!":
            # `/*!50041 ... */` 是 mysqldump 的**可执行注释**：MySQL 会执行里面的内容。
            # 当注释丢掉就是触发器 / 存储过程 / SET 静默失踪，台账却记 success。
            raise UnsupportedScript(
                "检测到 mysqldump 的可执行注释 /*!...*/：平台执行器不解释它，"
                "整段会被当成注释丢掉。请在导入前把它展开成普通 SQL")
        if after == "+":
            return i            # 优化器 hint 是语句的一部分：按代码走，原样保留
        return _skip_block_comment(text, i)
    return i


def _has_code(text: str) -> bool:
    """段里除了注释与空白还剩别的吗？纯注释段不产出可执行项。"""
    i = 0
    while i < len(text):
        ch = text[i]
        if ch in _WS:
            i += 1
            continue
        end = _region_end(text, i)
        if end == -1:
            return True                 # 注释/引号没闭合：整段照送，让后端报错
        if end > i:
            i = end
            continue
        return True                     # 普通代码字符
    return False


def split_mysql_statements(text) -> list[dict]:
    """按 MySQL 方言切语句，只在「普通代码态」的分号处切。返回 `[{sql, startLine}]`。

    `DELIMITER` 是客户端指令而不是 SQL：它自己不成句，且**以换行结束**——不能等当前定界符，
    否则 `DELIMITER ;;` 里那个分号会先把它自己切断（这一版就错过一次）。
    切换之后按新定界符切，所以存储过程体里的分号留在同一条语句内。

    注释**保留在语句文本里**（与 `frontend/src/utils/sqlSplit.js` 同规则）：它不改变语义，
    却让行号与后端报错对得上。`startLine` 数的是「段首到第一个非空白字符之间的换行」，
    前导注释算在内——那段文字本来就在返回的 sql 里。
    """
    out: list[dict] = []
    if not text:
        return out
    delim = ";"
    n = len(text)
    seg_start, seg_line, line, i = 0, 1, 1, 0
    while i < n:
        # DELIMITER 出现在行首（可能前面有空白）。只在「段首」判会漏掉紧跟上一条定界符换行的
        # 那条恢复语句——`DELIMITER ;` 前面正是一个换行，实测错过一次。
        at_line_start = i == seg_start or text[i - 1] == "\n"
        if at_line_start:
            j = i
            while j < n and text[j] in " \t":
                j += 1
            if text[j:j + 9].upper() == "DELIMITER":
                nl = text.find("\n", j)
                end = n if nl == -1 else nl
                m = re.match(r"\s*DELIMITER\s+(\S+)", text[j:end], re.I)
                if m:
                    # 先结算已累计的一段：上一条语句没有结尾分号时（`SELECT 1\nDELIMITER ;;`）
                    # 直接搬走 seg_start 会把整条静默丢掉（审查实测）。
                    _push(out, text, seg_start, j, seg_line)
                    delim = m.group(1)
                    line += 1 if end < n else text[j:end].count("\n")
                    i = seg_start = end + 1
                    seg_line = line
                    continue
        ch = text[i]
        if ch == "\n":
            line += 1
            i += 1
            continue
        if delim and text.startswith(delim, i):
            _push(out, text, seg_start, i, seg_line)
            i += len(delim)
            seg_start = i
            seg_line = line
            continue
        rj = _region_end(text, i)
        if rj == -1:
            _push(out, text, seg_start, n, seg_line)
            return out
        if rj > i:
            line += text[i:rj].count("\n")
            i = rj
            continue
        i += 1
    _push(out, text, seg_start, n, seg_line)
    return out


def _push(out: list, text: str, start: int, stop: int, base_line: int) -> None:
    """[start, stop) 裁掉首尾空白后入栈；空段与纯注释段丢弃。"""
    raw = text[start:stop]
    a = 0
    while a < len(raw) and raw[a] in _WS:
        a += 1
    b = len(raw)
    while b > a and raw[b - 1] in _WS:
        b -= 1
    if b <= a:
        return
    sql = raw[a:b]
    if not _has_code(sql):
        return
    out.append({"sql": sql, "startLine": base_line + raw[:a].count("\n")})


# ==================== 存在性判断 ====================

_IDENT = r"(?:`[A-Za-z0-9_$]+`|[A-Za-z0-9_$]+)"
_NAME = rf"({_IDENT}(?:\.{_IDENT})?)"
CREATE_TABLE = re.compile(rf"^CREATE\s+(?:TEMPORARY\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{_NAME}",
                          re.I)
CREATE_TABLE_GUARDED = re.compile(r"^CREATE\s+(?:TEMPORARY\s+)?TABLE\s+IF\s+NOT\s+EXISTS", re.I)
ALTER_TABLE = re.compile(rf"^ALTER\s+TABLE\s+{_NAME}\s+", re.I)
ADD_COLUMN = re.compile(
    r"^ADD\s+(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?`?([A-Za-z0-9_$]+)`?", re.I)
ADD_COLUMN_GUARDED = re.compile(r"^ADD\s+(?:COLUMN\s+)?IF\s+NOT\s+EXISTS\b", re.I)
CREATE_INDEX = re.compile(rf"^CREATE\s+(?:UNIQUE\s+|FULLTEXT\s+|SPATIAL\s+)?INDEX\s+{_NAME}"
                          rf"\s+ON\s+{_NAME}", re.I)


def _clean_name(raw: str) -> str:
    """`db`.`tbl` → db.tbl：反引号是引用符号，不是名字的一部分。"""
    return ".".join(part.strip("`") for part in str(raw or "").split("."))


def _top_level_clauses(rest: str) -> list[str]:
    """按**顶层逗号**切 ALTER 的子句列表（括号与引号里的逗号不算分隔）。"""
    out, depth, i, start = [], 0, 0, 0
    while i < len(rest):
        ch = rest[i]
        if ch in ("'", '"', "`"):
            j = _skip_quoted(rest, i, ch)
            if j == -1:
                break
            i = j
            continue
        if ch == "/" and i + 1 < len(rest) and rest[i + 1] == "*":
            j = _skip_block_comment(rest, i)
            if j == -1:
                break
            i = j
            continue
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif ch == "," and depth == 0:
            out.append(rest[start:i].strip())
            start = i + 1
        i += 1
    tail = rest[start:].strip()
    if tail:
        out.append(tail)
    return out


CLAUSE_HEAD = re.compile(r"^(ADD|ALTER|MODIFY|CHANGE|DROP|RENAME)\b", re.I)


def parse_guard(sql):
    """这句是否需要「先查它在不在」的判断。不需要就返回 None（照原样执行）。

    已写了 `IF NOT EXISTS` 的语句返回 None——多查一次信息模式只是浪费一次往返。
    `DROP` 一类**永不加判断**：删不掉是真问题，判断会把它变成静默跳过。
    """
    s = " ".join(str(sql or "").split())
    if not s:
        return None
    m = CREATE_TABLE.match(s)
    if m and not CREATE_TABLE_GUARDED.match(s):
        return {"kind": "table", "table": _clean_name(m.group(1))}
    m = ALTER_TABLE.match(s)
    if m:
        # 一条 ALTER 带多个子句时**绝不加判断**：只看着第一个子句决定整句跑不跑，
        # 会出现「a 已存在 → 整句跳过 → b 永远加不上」，台账还记 success（审查实测）。
        # 退回原样执行至少会撞 1060 大声失败。多子句的正确写法是一句一个变更。
        clauses = [c for c in _top_level_clauses(s[m.end():].strip())
                   if CLAUSE_HEAD.match(c)]
        if len(clauses) != 1:
            return {"kind": "multi"}
        col = ADD_COLUMN.match(clauses[0])
        if col and not ADD_COLUMN_GUARDED.match(clauses[0]):
            name = col.group(1)
            if name and name.upper() not in ("CONSTRAINT", "PRIMARY", "INDEX", "KEY", "UNIQUE"):
                return {"kind": "column", "table": _clean_name(m.group(1)),
                        "column": name.strip("`")}
        return None                     # CHANGE/DROP/ADD INDEX 等：交给原样执行
    m = CREATE_INDEX.match(s)
    if m:
        return {"kind": "index", "table": _clean_name(m.group(2)),
                    "index": m.group(1).strip("`")}
    return None


# 表名/库名**精确匹配**：Linux 默认 lower_case_table_names=0 时它们是大小写敏感的，
# 用 LOWER() 会把已存在的 `log` 当成 `Log` 已存在而跳过建表。列名与索引名 MySQL 本身不区分，
# 继续用 LOWER 反而更稳。
_TABLE_SQL = ("SELECT COUNT(*) AS n FROM information_schema.tables "
              "WHERE table_schema = BINARY :schema AND table_name = BINARY :table")
_COLUMN_SQL = ("SELECT COUNT(*) AS n FROM information_schema.columns "
               "WHERE LOWER(table_schema) = LOWER(:schema) AND LOWER(table_name) = LOWER(:table) "
               "AND LOWER(column_name) = LOWER(:column)")
_INDEX_SQL = ("SELECT COUNT(*) AS n FROM information_schema.statistics "
              "WHERE LOWER(table_schema) = LOWER(:schema) AND LOWER(table_name) = LOWER(:table) "
              "AND LOWER(index_name) = LOWER(:index)")


def guard_query(guard, schema):
    """把判断翻成一条 information_schema 查询。**库名必须进参数**：
    同一台实例上两个同名库（`orders_dev` / `orders`）是常态，不带你查的就是别人的库。
    """
    table = str((guard or {}).get("table") or "")
    if "." in table:                        # `db`.`tbl` 写法：前缀即库名，优先于登记的库
        schema, table = table.split(".", 1)
    kind = (guard or {}).get("kind")
    if kind == "table":
        return {"sql": _TABLE_SQL, "params": {"schema": schema, "table": table},
                "key": ("table", guard["table"])}
    if kind == "column":
        return {"sql": _COLUMN_SQL,
                "params": {"schema": schema, "table": table, "column": guard["column"]},
                "key": ("column", guard["table"], guard["column"])}
    if kind == "index":
        return {"sql": _INDEX_SQL,
                "params": {"schema": schema, "table": table, "index": guard["index"]},
                "key": ("index", guard["table"], guard["index"])}
    return None


def plan_statements(stmts, exists, schema) -> list[dict]:
    """语句 + 存在性事实 → 逐句计划（`run` / `skip`）。顺序原样保留——顺序就是语义。"""
    plan = []
    for sql in stmts or []:
        g = parse_guard(sql)
        q = guard_query(g, schema) if g else None
        key = q["key"] if q else ()
        hit = bool(exists.get(key)) if key else False
        plan.append({"sql": sql, "guard": g, "query": q,
                     "action": "skip" if hit else "run",
                     "reason": "exists" if hit else None})
    return plan


# ==================== 执行（连接注入，便于无驱动环境测语义）====================

def engine_url(cred, database=None) -> str:
    """外部 MySQL 的连接串。用**宿主视角**地址——这条路是平台进程直连，不经应用容器。"""
    from sqlalchemy.engine import make_url
    base = make_url("mysql+aiomysql://")
    return base.set(username=cred.get("user"), password=cred.get("password", ""),
                    host=str(cred.get("host") or ""),
                    port=int(cred.get("port") or 3306),
                    database=database or cred.get("db")).render_as_string(hide_password=False)


async def fetch_exists(run_query, plan, schema) -> dict:
    """把计划里需要的存在性一次查齐。`run_query(sql, params) -> int` 由调用方注入。"""
    got = {}
    for p in plan or []:
        q = p.get("query")
        if not q or q["key"] in got:
            continue
        got[q["key"]] = bool(await run_query(q["sql"], q["params"]))
    return got


async def run_file(cred, sql_text, *, query=None, execute=None, on_note=None) -> dict:
    """对一个文件执行。`query` / `execute` 可注入（单测给替身，真栈走真连接）。"""
    from sqlalchemy.ext.asyncio import create_async_engine
    schema = cred.get("db")
    if query is not None and execute is not None:
        return await _run_with(cred, sql_text, schema, query, execute, on_note)
    engine = create_async_engine(engine_url(cred))
    try:
        async with engine.connect() as conn:      # 真连接
            async def query(sql, params):
                return (await conn.execute(_text(sql), params)).scalar() or 0

            async def execute(sql):
                await conn.execute(_text(sql))
                await conn.commit()
            return await _run_with(cred, sql_text, schema, query, execute, on_note)
    finally:
        await engine.dispose()


def _text(sql):
    from sqlalchemy import text
    return text(sql)


async def _maybe(fn, payload):
    if fn is None:
        return
    got = fn(payload)
    if got is not None:
        await got


async def _run_with(cred, sql_text, schema, query, execute, on_note) -> dict:
    stmts = [s["sql"] for s in split_mysql_statements(sql_text)]
    first = plan_statements(stmts, {}, schema)

    async def run_query(sql, params):
        return await query(sql, params)

    exists = await fetch_exists(run_query, first, schema)
    plan = plan_statements(stmts, exists, schema)
    lines, applied, skipped, failed = [], 0, 0, None
    for p in plan:
        if p["action"] == "skip":
            skipped += 1
            lines.append(f"SKIP {p['sql'][:80]}")
            await _maybe(on_note, ("skip", p["sql"]))
            continue
        try:
            await execute(p["sql"])
        except Exception as e:                 # noqa: BLE001
            failed = f"{p['sql'][:60]} → {e}"
            lines.append(f"ERROR {failed}")
            break
        applied += 1
        lines.append(f"APPLIED {p['sql'][:80]}")
        await _maybe(on_note, ("applied", p["sql"]))
    note = None
    if failed is None and skipped and not applied:
        # 一句都没执行却记 success：可能是「上次已做完」，也可能是判断层误判。
        # 把这个事实留在台账里，面板上才看得见「这个文件其实什么都没做」。
        note = f"all-statements-already-present: {skipped} 句被判断层跳过"
    return {"ok": failed is None, "applied": applied, "skipped": skipped,
            "failed": failed, "note": note, "log": "\n".join(lines)}


# ==================== 结构快照（非 PG 的取结构，票 010-D 留的空白）====================

# 与 pg_dump 同形状地渲染成 `CREATE TABLE 表 (列 类型 ...)` 文本，破坏性闸门与漂移比对
# 就能共用同一个解析器（`schemadiff.parse_schema`）。两端同源这条不变式来自票 006b：
# 一边文件一边 dump 会让归一化差异伪装成结构差异。
STRUCTURE_SQL = """
SELECT t.table_name AS tbl, c.column_name AS col,
       COALESCE(c.column_type, '') AS typ,
       COALESCE(c.is_nullable, '') AS nullable,
       COALESCE(c.column_key, '') AS colkey
FROM information_schema.tables t
LEFT JOIN information_schema.columns c
       ON c.table_schema = t.table_schema AND c.table_name = t.table_name
WHERE LOWER(t.table_schema) = LOWER(:schema) AND t.table_type = 'BASE TABLE'
ORDER BY t.table_name, c.ordinal_position
"""


def render_structure(rows) -> str:
    """information_schema 行 → 可比对的 DDL 文本。

    顺序必须稳定（同库两次取结构要逐字相同），所以按表名、列序排；
    不写引擎/字符集/注释——那些在 dev 与 prod 之间天然易变，进来只会制造假漂移。
    """
    tables: dict = {}
    for r in rows or []:
        tbl = str(r[0] or "")
        if not tbl:
            continue
        tables.setdefault(tbl, [])
        col, typ = str(r[1] or ""), str(r[2] or "")
        if not col:
            continue                                    # 空表：只有表名一行，列信息为空
        line = f"  {col} {typ}"
        if str(r[3] or "").upper() == "NO":
            line += " NOT NULL"
        if str(r[4] or "").upper() == "PRI":
            line += " PRIMARY KEY"
        tables[tbl].append(line)
    out = []
    for tbl in sorted(tables):
        cols = ",\n".join(tables[tbl])
        out.append(f"CREATE TABLE {tbl} (\n{cols}\n);" if cols else f"CREATE TABLE {tbl} ();")
    return "\n".join(out) + ("\n" if out else "")


async def fetch_structure(cred) -> str:
    """取一个外部 MySQL 库的结构。列名为空（无表）返回空串——调用侧按「无从比较」处理。"""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    engine = create_async_engine(engine_url(cred))
    try:
        async with engine.connect() as conn:
            res = await conn.execute(text(STRUCTURE_SQL), {"schema": cred.get("db")})
            return render_structure([tuple(r) for r in res.all()])
    finally:
        await engine.dispose()
