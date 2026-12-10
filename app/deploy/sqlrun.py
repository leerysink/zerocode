# app/deploy/sqlrun.py
"""sqlrunner 镜像构建与一次性执行（规格 07 §4.3）。退出码：0 成功 / 2 迁移失败 / 3 篡改。

镜像 zerocode-sqlrunner:2（postgres:16-alpine + /run.sh）：输入 env TARGET_HOST/TARGET_DB/
TARGET_USER/TARGET_PASSWORD/TARGET_ENV，只读挂载 /sql，跑「公共段 + TARGET_ENV 段」增量迁移并写
sqlchange_history（记账用相对 sqlchange/ 的路径，ADR-0040）。
tag 从 :1 bump 到 :2 是刻意的：build_if_missing 只在镜像缺失时构建，沿用 :1 会让宿主上那份陈旧
镜像带着「不认识 TARGET_ENV」的旧 run.sh 继续被复用，环境段从此静默不跑。
"""
import asyncio
import time
from dataclasses import dataclass
from pathlib import Path
from app.deploy.provision import ensure_zcnet

IMAGE = "zerocode-sqlrunner:2"
SQLRUNNER_DIR = Path(__file__).resolve().parent / "sqlrunner"
# 数据轨的环境段（ADR-0040）：run.sh 用它决定「公共段 + 本环境段」，野值一律拒。
SEGMENT_ENVS = ("dev", "prod")


def docker_available() -> bool:
    """docker 引擎是否可用——仅供 pytest.mark.skipif 的收集期判定（收集期无运行中 loop）。

    _check 不依赖外层 loop，asyncio.run 起独立事件循环即可；若在已有 loop 内调用，
    asyncio.run 抛 RuntimeError，被下面的 except 兜住返回 False（守卫语义本就是「不可用则跳过」）。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass

    async def _check():
        p = await asyncio.create_subprocess_exec(
            "docker", "info", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        return await p.wait() == 0

    try:
        return asyncio.run(_check())
    except Exception:
        return False


async def _docker(*args, cwd=None, on_line=None, timeout=600) -> tuple[int, str]:
    """执行一条 docker 命令（stdout+stderr 合流逐行收集），返回 (退出码, 末尾 200 行日志)。"""
    p = await asyncio.create_subprocess_exec(
        "docker", *args, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    lines: list[str] = []

    async def _pump():
        assert p.stdout
        while raw := await p.stdout.readline():
            line = raw.decode(errors="replace").rstrip()
            lines.append(line)
            if on_line:
                await on_line(line) if asyncio.iscoroutinefunction(on_line) else on_line(line)

    pump = asyncio.create_task(_pump())
    code = await asyncio.wait_for(p.wait(), timeout)
    # 进程退出时管道里可能还有未读完的尾部输出：立即 cancel 会丢掉末行（OK/FAIL/TAMPER 正是断言目标），
    # 故先等泵任务自然读到 EOF 收尾（超时兜底，避免异常情况下悬挂）。
    try:
        await asyncio.wait_for(pump, 10)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        pump.cancel()
    return code, "\n".join(lines[-200:])


async def build_if_missing() -> None:
    """镜像不存在则从 app/deploy/sqlrunner/ 构建（构建失败抛 RuntimeError 带日志）。"""
    code, _ = await _docker("image", "inspect", IMAGE)
    if code == 0:
        return
    code, log = await _docker("build", "-t", IMAGE, ".", cwd=str(SQLRUNNER_DIR))
    if code != 0:
        raise RuntimeError(f"sqlrunner 镜像构建失败:\n{log}")


async def history_rows(url: str, sql: str) -> list[dict]:
    """读应用库的 sqlchange_history；库没供给/历史表没建（应用刚创建还没迁移过）→ 空列表而非 500。

    收口在 sqlrun（迁移记账就住在这里）：REST 的 records/files 与 Agent 的 sqlchange_status 共用。
    吞异常是刻意的——「历史读不到」与「一条都没执行」对调用方是同一个结论，
    不该让一次状态查询把整页打成 500。
    """
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    eng = create_async_engine(url)
    try:
        async with eng.connect() as c:
            return [dict(r) for r in (await c.execute(text(sql))).mappings().all()]
    except Exception:
        return []
    finally:
        await eng.dispose()


def segment_files(sqlchange_dir: Path, env: str) -> list[str]:
    """某环境一次执行会看到的 .sql **相对 sqlchange/ 的路径**（公共段在前、本环境段在后）。

    与 run.sh 的 `ls /sql/*.sql /sql/$TARGET_ENV/*.sql | sort` 同口径：顶层文件名首字母是 V/D（大写），
    排序天然早于小写的段目录名，所以「先公共后环境」在全局 sort 下也成立。
    环境段目录缺失是合法的（存量应用不回填，ADR-0040），此时只剩公共段。
    """
    if env not in SEGMENT_ENVS:
        raise ValueError(f"segment_files 的 env 只接受 {'/'.join(SEGMENT_ENVS)}，收到 {env!r}")
    out = [p.name for p in sorted(sqlchange_dir.glob("*.sql"))]
    seg = sqlchange_dir / env
    if seg.is_dir():
        out += [f"{env}/{p.name}" for p in sorted(seg.glob("*.sql"))]
    return out


async def run_sqlchange(app_dir: Path, env: str, cred: dict, on_log=None) -> dict:
    """对 <app_dir>/sqlchange 执行一次性迁移容器；cred 为 provision 返回 {db,user,password}。

    env 决定数据轨跑哪一段（ADR-0040）：容器执行「公共段（顶层）+ `<env>/` 段」，另一段对本库不可见。
    它同时是连库凭据的选择器（`<slug>_dev` / `<slug>_prod`），两者必须一致——传错 env 会把 dev 段
    写进线上库，或让线上种子静默失踪，故非 dev/prod 的取值直接 raise（不起容器）。
    Windows 下 -v 传 D:\\... 形式，Docker Desktop 自行转换挂载路径。

    fail-closed 闸门（审查 I-1）：挂载源目录缺失时 Docker Desktop 会静默补一个空 /sql，run.sh 走
    「空目录=成功」分支退 0 → 绿色空跑击穿 depends_on: migrate 闸门；宿主侧才分得清「缺失 vs 空」，
    故在起任何 docker 命令之前先拒绝（空目录仍合法，按现路径 exit 0）。

    **台账在目标库里**（存量语义）。外部直连的应用不走这个函数，走 `run_external_sqlchange`：
    它的台账在平台库、给容器的命令里没有写库能力。分成两个入口而不是加一个开关，是因为
    这个参数会改变「谁负责记账」——而存量那 13 个文件的测试桩全压在本函数的签名与语义上，
    一个会偷偷改道参数的入口，挡不住那些桩想挡的东西。
    """
    if env not in SEGMENT_ENVS:
        raise ValueError(f"run_sqlchange 的 env 只接受 {'/'.join(SEGMENT_ENVS)}，收到 {env!r}")
    sql_dir = app_dir / "sqlchange"
    if not sql_dir.is_dir():
        return {"ok": False, "code": 2,
                "log": f"sqlchange 目录不存在: {sql_dir}（迁移闸门拒绝空跑）"}
    # P2 结构轨：存在 schema 目录才挂 /schema（缺时不挂，避免 Docker Desktop 静默造空 /schema；
    # run.sh 的 [ -f /schema/schema.sql ] 双保险，缺快照时 fold 段自动跳过）。
    schema_dir = app_dir / "schema"
    mounts = ["-v", f"{sql_dir}:/sql:ro"]
    if schema_dir.is_dir():
        mounts = ["-v", f"{schema_dir}:/schema:ro", *mounts]
    await ensure_zcnet()
    # M-1（终审 F-01）：镜像只在平台启动构建一次，Docker 晚启动即永久缺失——main.py 注释承诺
    # 「首次预览时会重试」，这里兑现：网络自愈旁补镜像自愈（build_if_missing 幂等，inspect 命中即返回）。
    await build_if_missing()
    code, log = await _docker(
        "run", "--rm", "--network", "zcnet",
        "-e", f"TARGET_DB={cred['db']}",
        "-e", f"TARGET_USER={cred['user']}",
        "-e", f"TARGET_PASSWORD={cred['password']}",
        "-e", f"TARGET_ENV={env}",
        *mounts,
        IMAGE, on_line=on_log)
    return {"ok": code == 0, "code": code, "log": log}


# ==================== 外部直连：台账在平台库（票 010-C / ADR-0083 决策 4）====================

# 容器只执行 SQL，**不建表、不写任何台账**：记账能力根本不在这条命令里。
# 这不是风格选择——ADR-0083 决策 4 说「往客户库里塞平台自己的表等于静默改人家 schema」，
# 那么复用 run.sh（它开头就是 CREATE TABLE IF NOT EXISTS sqlchange_history）就得靠
# 一个环境变量把它关掉；靠 `if` 关得住的能力，将来一定会有人忘掉那个 if。
# 另注：不复用 run.sh 也不是「新写一个执行器」——同一个镜像、同一个 psql、同一段事务语义，
# 只是不再让容器替平台记账。
@dataclass
class PlatformLedger:
    """「这次执行的台账记在平台库」所需的全部信息（外部直连，ADR-0083 决策 4）。

    `host` / `port` 是**容器视角**那一栏：迁移容器与应用容器住在同一个命名空间，
    能用同一个地址（ADR-0084 决策 1）。`engine` 用来在执行之前就挡住尚未交付的引擎。
    """
    sf: object
    app_id: int
    host: str
    port: int
    engine: str = "postgres"


# 台账里那句「不是真跑过」的标记：面板与 Agent 都直接读它，别改成模糊说法。
IMPORTED_ASSUMED_NOTE = "import-shipped: 导入包里自带的历史迁移，按已执行登记（平台未实际执行）"


async def seed_imported_ledger(sf, app_id: int, app_dir) -> list:
    """把导入包自带的 `sqlchange/` 记成「已执行」，返回被记的文件名。

    外部直连的应用连的是客户**已有**的库，那些文件是人家项目自己的历史迁移，多半早就跑过了。
    照数据轨的常规范式（新文件 = 待执行）走，第一次预览就会把历史重放进现网库——非幂等的
    INSERT 直接翻倍，而且没有任何一步会报错。平台托管档相反：那边的库是平台新建的空库，
    这些文件本来就该执行，所以调用点只在 external 分支上种子这一次。

    标记写在 `error` 列里而不是抹平它：面板与 Agent 读台账时能看出「这条是导入时假定已执行的，
    不是平台真跑过」。真要让平台执行某个文件，删掉它那条台账即可（下一次就回到 pending）。
    """
    d = Path(app_dir) / "sqlchange"
    if not d.is_dir():
        return []
    names = list(dict.fromkeys(segment_files(d, "dev") + segment_files(d, "prod")))
    names = [n for n in names if (d / n).is_file()]
    if not names:
        return []
    rows = [{"filename": n, "success": True, "checksum": _file_md5(d / n),
             "error": IMPORTED_ASSUMED_NOTE, "duration_ms": 0} for n in names]
    for env in SEGMENT_ENVS:
        await record_ledger(sf, app_id=app_id, env=env, results=rows)
    return names


EXTERNAL_ENTRYPOINT = "sh"
EXTERNAL_MIGRATE_SH = (
    "set -u; rc=0; "
    "for rel in $PENDING; do "
    'if psql -h "$TARGET_HOST" -p "$TARGET_PORT" -U "$TARGET_USER" -d "$TARGET_DB" '
    '--single-transaction -v ON_ERROR_STOP=1 -q -f "/sql/$rel"; '
    'then echo "OK $rel"; '
    'else echo "FAIL $rel"; rc=2; break; fi; '
    "done; if [ $rc -eq 0 ]; then echo \"ALL DONE\"; fi; exit $rc"
)
EXTERNAL_MIGRATE_CMD = ("-c", EXTERNAL_MIGRATE_SH)


def _file_md5(path: Path) -> str:
    import hashlib
    return hashlib.md5(path.read_bytes()).hexdigest()


def plan_pending(sql_dir: Path, files: list[str], rows: list[dict]) -> dict:
    """按平台台账把文件分成 pending / skipped / tampered / missing。纯函数（只读文件算校验和）。

    与 run.sh 的判定同语义：`success=true` 且校验和一致 → 跳过；校验和变了 → 篡改（**不进 pending**，
    否则下一步就是拿改动后的正文重放一遍）；`success=false` → 重试。
    台账按**相对路径**记，`dev/x.sql` 与 `prod/x.sql` 各记各的（ADR-0040）。
    """
    by_name = {r.get("filename"): r for r in (rows or [])}
    out: dict[str, list[str]] = {"pending": [], "skipped": [], "tampered": [], "missing": []}
    seen = set(files or [])
    # missing 必须从**台账侧**算：files 来自目录 glob，被删掉的文件根本不在里面——
    # 上一轮按「遍历 files 找 not exists」写，那条分支在生产里永远走不到（假绿）。
    for r in rows or []:
        if r.get("success") and r.get("filename") and r["filename"] not in seen:
            out["missing"].append(r["filename"])
    for rel in files or []:
        p = Path(sql_dir) / rel
        if not p.is_file():
            # 清单里有名字却没落盘：同样报 missing，不在算 md5 时抛栈
            out["missing"].append(rel)
            continue
        got = by_name.get(rel)
        if got and got.get("success"):
            checksum = _file_md5(p)
            old = str(got.get("checksum") or "")
            out["tampered" if (old and old != checksum) else "skipped"].append(rel)
            continue
        out["pending"].append(rel)
    return out


def parse_migrate_log(log) -> list[dict]:
    """把容器输出里的 `OK <rel>` / `FAIL <rel>` 读成记账行（含失败原因）。

    入参可以是行列表或整段文本。**调用方一律并行列表**：`_docker` 返回的文本被截到末尾
    200 行，几十上百个文件时靠前的标记行会被切掉——少记一条，下次就把它重放进客户的现网库。

    行首锚定不是洁癖：psql 回显的 SQL 正文里一句 `echo 'OK notreal.sql'` 就能伪造一条记账。
    失败行后面紧跟的第一条非空文本当作原因（run.sh 写的是固定串 'execution failed'，
    这里能给出真实的 psql 报错，面板上的失败行因此不是空白）。
    """
    lines = log if isinstance(log, (list, tuple)) else str(log or "").splitlines()
    out: list[dict] = []
    for line in lines:
        s = str(line).strip()
        if s.startswith("OK ") or s.startswith("FAIL "):
            parts = s.split()
            if len(parts) >= 2:
                out.append({"filename": parts[1], "success": s.startswith("OK"), "error": None})
        elif out and not out[-1]["success"] and not out[-1]["error"] and s:
            out[-1]["error"] = s[:500]
    return out


async def record_ledger(sf, *, app_id: int, env: str, results: list[dict]) -> None:
    """把一次执行的结果写进平台台账（同 app + env + 文件 只有一行，重跑覆盖）。"""
    from sqlalchemy import text
    if not results:
        return
    async with sf() as s:
        for r in results:
            await s.execute(text(
                "INSERT INTO app_sqlchange_ledger (app_id, env, filename, checksum, success, "
                "error, duration_ms) VALUES (:a, :e, :f, :c, :s, :er, :d) "
                "ON CONFLICT (app_id, env, filename) DO UPDATE SET "
                "checksum = EXCLUDED.checksum, success = EXCLUDED.success, "
                "error = EXCLUDED.error, duration_ms = EXCLUDED.duration_ms, applied_at = now()"),
                {"a": app_id, "e": env, "f": r["filename"], "c": r.get("checksum"),
                 "s": bool(r.get("success")), "er": r.get("error"),
                 "d": r.get("duration_ms")})
        await s.commit()


async def read_ledger(sf, *, app_id: int, env: str, limit: int | None = None) -> list[dict]:
    """平台台账读取：外部直连应用的「跑过哪些文件」从这里来，不再问客户的库。"""
    from sqlalchemy import text
    sql = ("SELECT filename, checksum, success, error, duration_ms, applied_at "
           "FROM app_sqlchange_ledger WHERE app_id = :a AND env = :e "
           "ORDER BY applied_at DESC")
    params = {"a": app_id, "e": env}
    if limit:
        sql += " LIMIT :l"
        params["l"] = int(limit)
    async with sf() as s:
        return [dict(r) for r in (await s.execute(text(sql), params)).mappings().all()]


async def run_external_sqlchange(pl: PlatformLedger, *, app_dir, env: str, cred: dict,
                                 on_log=None) -> dict:
    """外部直连的一次迁移：**读平台台账 → 判篡改 → 只执行 → 记回平台台账**。

    `pl` 由 `externaldb.migrate_context(sf, app_id=.., env=.., manifest=..)` 给出，
    里面带着**容器视角**的地址（迁移容器与应用容器同一个命名空间）。
    与 `run_sqlchange` 分开成两个入口，是因为两者的「谁负责记账」不同：那条交给容器写
    目标库的 history，这条由平台在容器之后写台账。
    """
    if env not in SEGMENT_ENVS:
        raise ValueError(f"run_external_sqlchange 的 env 只接受 {'/'.join(SEGMENT_ENVS)}，收到 {env!r}")
    sf, app_id, host, port = pl.sf, pl.app_id, pl.host, pl.port
    sql_dir = Path(app_dir) / "sqlchange"
    if not sql_dir.is_dir():
        return {"ok": False, "code": 2, "log": f"sqlchange 目录不存在: {sql_dir}（迁移闸门拒绝空跑）"}
    files = segment_files(sql_dir, env)
    rows = await read_ledger(sf, app_id=app_id, env=env)
    plan = plan_pending(sql_dir, files, rows)
    if plan["tampered"]:
        # 这条必须发生在起容器之前：客户库被写了一半才发现篡改，比闸门红一次贵得多。
        return {"ok": False, "code": 3,
                "log": "TAMPER " + "、".join(plan["tampered"])
                       + "：已记账的迁移文件被修改，未执行任何迁移（你的库没有被动过）"}
    if plan["missing"]:
        # 台账记过、盘上却没有：这通常是有人直接删了文件。静默跳过等于把「这段历史没跑」
        # 与「这段历史跑过」混成同一个答案。
        return {"ok": False, "code": 2,
                "log": "MISSING " + "、".join(plan["missing"])
                       + "：台账记过这些文件，但 sqlchange/ 里已经找不到它们"}
    if pl.engine and pl.engine not in SUPPORTED_ENGINES:
        # 明确「未交付」而不是丢一句驱动报错给用户：真相是这个引擎平台还没接。
        return {"ok": False, "code": 2,
                "log": f"NOT SUPPORTED：{pl.engine} 的迁移执行尚未交付（支持的引擎："
                       f"{'、'.join(SUPPORTED_ENGINES)}），未对你的库做任何操作"}
    if pl.engine == "mysql":
        # MySQL 由**平台进程 + 驱动**执行，不在容器里跑 psql（ADR-0087 决策 2）。
        # 记账仍走同一份平台台账：两条引擎路共用一套记账语义，不出现第二份真相。
        return await _run_external_mysql(sf, app_id, env, sql_dir, cred, pl, on_log,
                                         plan["pending"])
    pending = plan["pending"]
    if not pending:
        return {"ok": True, "code": 0, "log": "SKIP（台账已覆盖全部数据轨文件）"}
    await ensure_zcnet()
    await build_if_missing()
    marks = {rel: _file_md5(sql_dir / rel) for rel in pending}
    started = time.monotonic()
    args = ("run", "--rm", "--network", "zcnet",
            "-e", f"TARGET_HOST={host}", "-e", f"TARGET_PORT={port}",
            "-e", f"TARGET_DB={cred['db']}", "-e", f"TARGET_USER={cred['user']}",
            "-e", f"PGPASSWORD={cred.get('password', '')}",
            "-e", "PENDING=" + " ".join(pending),
            "--entrypoint", EXTERNAL_ENTRYPOINT,
            "-v", f"{sql_dir}:/sql:ro",
            IMAGE, *EXTERNAL_MIGRATE_CMD)
    # 记账读的是**全量行**，不是 `_docker` 回传的那份截尾日志（见 parse_migrate_log 的说明）。
    stamped: list = []

    async def _sink(line: str) -> None:
        stamped.append((time.monotonic(), line))
        if on_log:
            got = on_log(line)
            if got is not None:
                await got

    code, log = await _docker(*args, on_line=_sink)
    results = parse_migrate_log([ln for _, ln in stamped])
    if results:
        # 逐文件耗时按标记行的时间差算（容器里没有计时器）：量的是「两次打印之间的间隔」，
        # 与 run.sh 在容器内测的值同量级但不是同一个东西，够面板用，不当指标用。
        # 按顺序配对：results 就是照同一批标记行读出来的，第 n 个标记对应第 n 条结果。
        prev, n = started, 0
        for at, line in stamped:
            s = str(line).strip()
            if s.startswith("OK ") or s.startswith("FAIL "):
                if n < len(results):
                    results[n]["duration_ms"] = max(int((at - prev) * 1000), 0)
                    prev = at
                n += 1
        await record_ledger(sf, app_id=app_id, env=env,
                            results=[{**r, "checksum": marks.get(r["filename"])} for r in results])
    return {"ok": code == 0, "code": code, "log": log}


SUPPORTED_ENGINES = ("postgres", "mysql")


async def _run_external_mysql(sf, app_id, env, sql_dir, cred, pl, on_log, pending) -> dict:
    """MySQL 外部迁移：逐文件交给 `mysqlrun.run_file`，日志沿用 `OK/FAIL <rel>` 协议。

    沿用那套标记是因为记账、`sql_applied` 提取与面板解析都按它读；换一套说法就等于
    在三处各加一个分支。

    **只跑 `pending`，不是全部文件**：「同一环境一个文件只执行一次」是数据轨的不变式
    （ADR-0083 决策 7），MySQL 这条也不例外。语句级的存在性判断只是让**部分失败之后能重试**，
    不能替代文件级的记账——否则一个已记账文件里的裸 INSERT 会在每次执行时再跑一遍。
    """
    from app.deploy import mysqlrun
    lines = []
    if not pending:
        return {"ok": True, "code": 0, "log": "SKIP（台账已覆盖全部数据轨文件）"}
    marks, plan_rows, failed = {}, [], None
    for rel in pending:
        f = sql_dir / rel
        try:
            text_ = f.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            failed = f"READ {rel}: {e}"
            lines.append(f"FAIL {rel}")
            break
        try:
            got = await mysqlrun.run_file(cred, text_)
        except Exception as e:                 # noqa: BLE001
            # 连接层抛错（2003/1045 之类）必须**照样记账**：否则这一批里前面已经
            # 执行过的文件没有台账，下次会被整段重放，裸 INSERT 直接翻倍（审查实测）。
            rel_md5 = _file_md5(f)
            await record_ledger(sf, app_id=app_id, env=env, results=plan_rows + [
                {"filename": rel, "success": False, "checksum": rel_md5,
                 "error": f"{type(e).__name__}: {e}"[:500]}])
            return {"ok": False, "code": 2,
                    "log": "\n".join(lines + [f"FAIL {rel}", f"{type(e).__name__}: {e}"])}
        if on_log:
            for ln in (got.get("log") or "").splitlines():
                out = on_log(ln)
                if out is not None:
                    await out
        marks[rel] = _file_md5(f)
        if got["ok"]:
            lines.append(f"OK {rel}")
            lines.append(got["log"])
            plan_rows.append({"filename": rel, "success": True, "checksum": marks[rel],
                              "error": got.get("note")})
        else:
            lines.append(f"FAIL {rel}")
            lines.append(got["log"])
            plan_rows.append({"filename": rel, "success": False, "checksum": marks[rel],
                              "error": (got.get("failed") or "")[:500]})
            failed = got.get("failed")
            break
    if plan_rows:
        await record_ledger(sf, app_id=app_id, env=env, results=plan_rows)
    log = "\n".join(x for x in lines if x)
    return {"ok": failed is None, "code": 0 if failed is None else 2, "log": log}


async def ledger_state(sf, *, app_id: int, env: str, external: bool, cred, limit=None) -> list:
    """台账读取单点：外部直连 → 平台表；其余 → 应用库 history（存量语义逐字不变）。

    外部支路**一次都不连客户的库**：读台账不需要访问它，而拿客户库名去平台实例上查
    `sqlchange_history` 只会得到一个假的「什么都没跑过」——面板空、Agent 报 pending=全部。
    """
    if external:
        return await read_ledger(sf, app_id=app_id, env=env, limit=limit)
    from app.store.anchor import app_db_url
    sql = ("SELECT filename, checksum, success, error, duration_ms, applied_at "
           "FROM sqlchange_history ORDER BY applied_at DESC")
    return await history_rows(app_db_url(cred), sql + (f" LIMIT {int(limit)}" if limit else ""))

