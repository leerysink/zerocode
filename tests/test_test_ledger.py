# tests/test_test_ledger.py
"""测试账本（规格 2026-12-24 §2.5，ADR-0098）：每次测试档运行留一行可查的账。

三条不变式钉在这里：
- 只有**真跑过**的测试档才落账：被拒跑（缺基建）与平台故障都不落——落了一条没跑过的账，
  卡片就会为用户从没发生过的运行亮徽章；
- 写账是旁路：落库失败绝不影响 `run_check` 的返回（同 `tool_metric_service` 纪律）；
- 账本按应用归属并随应用级联删除，`test_status` 的判定域只有两个测试档。
"""
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.agent.tools import ToolContext, execute_tool
from app.db import make_session_factory
from app.deploy import engine
from app.services import test_result_service as ledger

# pytest.ini 里 asyncio_mode = auto：异步用例不必再逐个带标记（文件级 pytestmark 会把
# 同步用例也标成 asyncio，pytest 每条都告一次警）。


async def _sf(test_engine):
    return make_session_factory(test_engine)


async def _plant_app(sf, root, *, stack="vue3-fastapi", slug="ledgerapp"):
    """直插 workspace + app_project（不烧创建链：建应用要起真栈）。"""
    from app.deploy import ports

    async with sf() as s:
        owner = (await s.execute(text("SELECT id FROM actor ORDER BY id LIMIT 1"))).scalar()
        wid = (await s.execute(text(
            "INSERT INTO workspace (name, root_path, owner_user_id) VALUES (:n, :p, :o) "
            "RETURNING id"), {"n": "账本工作区", "p": str(root), "o": owner})).scalar()
        pp, dp = await ports.allocate_pair(s)
        aid = (await s.execute(text(
            "INSERT INTO app_project (workspace_id, name, slug, scale, stack, prod_port, "
            "dev_port, owner_user_id) VALUES (:w, :n, :sl, 'small', :st, :pp, :dp, :o) "
            "RETURNING id"),
            {"w": wid, "n": "账本应用", "sl": slug, "st": stack, "pp": pp, "dp": dp,
             "o": owner})).scalar()
        await s.commit()
    return int(aid)


# ---------- 迁移与表结构 ----------

async def test_migration_creates_ledger_table_and_index(test_engine):
    async with test_engine.connect() as conn:
        cols = (await conn.execute(text(
            "SELECT column_name, is_nullable FROM information_schema.columns "
            "WHERE table_name='app_test_result'"))).all()
        idx = (await conn.execute(text(
            "SELECT indexname FROM pg_indexes WHERE tablename='app_test_result'"))).scalars().all()
    assert {"preset", "passed", "exit_code", "duration_seconds", "tested_at",
            "fingerprint", "output_tail"} <= {c[0] for c in cols}, cols
    assert "ix_app_test_result_app_preset" in idx, idx


async def test_ledger_rows_cascade_with_the_app(test_engine, tmp_path):
    """删应用必须带走它的账：外键是 ON DELETE CASCADE，漏写就是死行占表。"""
    sf = await _sf(test_engine)
    aid = await _plant_app(sf, tmp_path)
    await ledger.record_result(sf, app_id=aid, preset="backend_test", passed=True,
                               exit_code=0, duration_seconds=1.5, output_tail="1 passed")
    async with test_engine.begin() as conn:
        await conn.execute(text("DELETE FROM app_project WHERE id = :i"), {"i": aid})
        left = (await conn.execute(text(
            "SELECT count(*) FROM app_test_result WHERE app_id = :i"), {"i": aid})).scalar()
    assert left == 0


# ---------- 写入与读取 ----------

async def test_record_result_stores_every_field(test_engine, tmp_path):
    sf = await _sf(test_engine)
    aid = await _plant_app(sf, tmp_path)
    await ledger.record_result(sf, app_id=aid, preset="backend_test", passed=False,
                               exit_code=1, duration_seconds=12.34, fingerprint="f" * 64,
                               output_tail="1 failed")
    async with test_engine.connect() as conn:
        row = (await conn.execute(text(
            "SELECT preset, passed, exit_code, duration_seconds, fingerprint, output_tail, "
            "tested_at FROM app_test_result WHERE app_id = :i"), {"i": aid})).mappings().one()
    assert row["preset"] == "backend_test" and row["passed"] is False
    assert row["exit_code"] == 1 and abs(float(row["duration_seconds"]) - 12.34) < 0.01
    assert row["fingerprint"] == "f" * 64 and row["output_tail"] == "1 failed"
    assert row["tested_at"].tzinfo is not None


async def test_record_result_swallows_db_failure(test_engine):
    """旁路纪律：库写不进去也不能把异常抛回工具通路（同 tool_metric_service）。"""
    def broken():
        raise RuntimeError("pool is dead")

    await ledger.record_result(broken, app_id=1, preset="backend_test", passed=True,
                              exit_code=0, duration_seconds=1)


async def test_latest_map_returns_one_row_per_preset(test_engine, tmp_path):
    sf = await _sf(test_engine)
    aid = await _plant_app(sf, tmp_path)
    await ledger.record_result(sf, app_id=aid, preset="backend_test", passed=False,
                              exit_code=1, duration_seconds=1)
    await ledger.record_result(sf, app_id=aid, preset="backend_test", passed=True,
                              exit_code=0, duration_seconds=2)
    await ledger.record_result(sf, app_id=aid, preset="frontend_test", passed=True,
                              exit_code=0, duration_seconds=3)
    latest = await ledger.latest_map(sf, [aid])
    got = latest[aid]
    assert got["backend"]["passed"] is True, "同档多次取最近一次，不是取最好一次"
    assert got["frontend"]["passed"] is True
    assert float(got["backend"]["duration_seconds"]) == 2.0


async def test_latest_map_skips_apps_without_any_run(test_engine, tmp_path):
    sf = await _sf(test_engine)
    aid = await _plant_app(sf, tmp_path)
    assert await ledger.latest_map(sf, [aid]) == {}
    assert await ledger.latest_map(sf, []) == {}


async def test_only_test_presets_are_ledgers():
    """账本判定域只有两个测试档：typecheck / compile 不进账（否则「测试通过」被编译过冒充）。"""
    assert ledger.TEST_PRESETS == ("backend_test", "frontend_test")
    assert ledger.arm_of("backend_test") == "backend"
    assert ledger.arm_of("frontend_test") == "frontend"
    assert ledger.arm_of("backend_compile") is None


# ---------- run_check 记账接线 ----------

class Recorder:
    async def __call__(self, ev):
        return None


class DockerSpy:
    def __init__(self, code=0, log="4 passed"):
        self.calls = []
        self.code, self.log = code, log

    async def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.code, self.log


def _py_backend(root):
    (root / "backend" / "app").mkdir(parents=True)
    (root / "backend" / "requirements-dev.txt").write_text("pytest\n", encoding="utf-8")
    (root / "backend" / "tests").mkdir(exist_ok=True)
    (root / "backend" / "tests" / "test_notes_api.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8")


def _fe_package(root, *, script=True):
    d = root / "frontend"
    d.mkdir(exist_ok=True)
    scripts = {"dev": "vite", "build": "vite build"}
    if script:
        scripts["test"] = "vitest run"
    (d / "package.json").write_text(json.dumps({"scripts": scripts, "devDependencies": {}}),
                                    encoding="utf-8")


@pytest.fixture
async def wired_app(test_engine, tmp_path, monkeypatch):
    """把 run_check 的执行面接到测试库：app 行真插、docker 与工程根替身。"""
    sf = make_session_factory(test_engine)
    aid = await _plant_app(sf, tmp_path)
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "dev-compose.yml").write_text("services: {}", encoding="utf-8")
    _py_backend(tmp_path)
    _fe_package(tmp_path)

    async def fake_fetch_app(ctx):
        return {"id": aid, "slug": "ledgerapp", "stack": "vue3-fastapi"}

    async def fake_root(session_factory, app):
        return tmp_path

    async def fake_preflight():
        return None

    monkeypatch.setattr("app.agent.preview_tools.fetch_app", fake_fetch_app)
    monkeypatch.setattr(engine, "_app_root", fake_root)
    monkeypatch.setattr(engine, "preflight_docker", fake_preflight)
    return sf, aid, tmp_path


async def _rows(sf, aid):
    async with sf() as s:
        return (await s.execute(text(
            "SELECT preset, passed FROM app_test_result WHERE app_id = :i"),
            {"i": aid})).mappings().all()


async def test_backend_test_run_lands_a_row(wired_app, monkeypatch):
    sf, aid, root = wired_app
    spy = DockerSpy(0, "4 passed in 1.2s")
    monkeypatch.setattr(engine, "docker", spy)
    ctx = ToolContext(root=root, session_id=1, session_factory=sf, send=Recorder())
    r = await execute_tool(ctx, "run_check", {"preset": "backend_test"})
    assert r["ok"] is True and r["passed"] is True
    rows = await _rows(sf, aid)
    assert [dict(x) for x in rows] == [{"preset": "backend_test", "passed": True}]


async def test_failing_suite_lands_a_failed_row(wired_app, monkeypatch):
    """用例红也是跑过：必须落一条 passed=false，卡片要如实亮失败而不是「未跑」。"""
    sf, aid, root = wired_app
    monkeypatch.setattr(engine, "docker", DockerSpy(1, "1 failed"))
    ctx = ToolContext(root=root, session_id=1, session_factory=sf, send=Recorder())
    r = await execute_tool(ctx, "run_check", {"preset": "backend_test"})
    assert r["ok"] is True and r["passed"] is False
    assert (await _rows(sf, aid))[0]["passed"] is False


async def test_vacuous_run_is_not_ledgered(wired_app, monkeypatch):
    """缺基建被拒跑（ok=False）不落账：没跑过的东西不能有一行历史。"""
    sf, aid, root = wired_app
    (root / "backend" / "tests" / "test_notes_api.py").unlink()
    spy = DockerSpy(0, "")
    monkeypatch.setattr(engine, "docker", spy)
    ctx = ToolContext(root=root, session_id=1, session_factory=sf, send=Recorder())
    r = await execute_tool(ctx, "run_check", {"preset": "backend_test"})
    assert r["ok"] is False
    assert await _rows(sf, aid) == [] and spy.calls == []


async def test_compile_and_typecheck_are_not_ledgered(wired_app, monkeypatch):
    sf, aid, root = wired_app
    monkeypatch.setattr(engine, "docker", DockerSpy(0, ""))
    ctx = ToolContext(root=root, session_id=1, session_factory=sf, send=Recorder())
    for preset in ("backend_compile", "frontend_typecheck"):
        assert (await execute_tool(ctx, "run_check", {"preset": preset}))["ok"] is True
    assert await _rows(sf, aid) == []


async def test_ledger_failure_does_not_change_the_result(wired_app, monkeypatch):
    """库写不进去时工具返回值必须与不记账时同形：旁路守卫在 `record_result` 里，
    所以这里注入的是**坏会话工厂**（真 DB 故障的形状），而不是把守卫函数本身换掉。"""
    sf, aid, root = wired_app
    monkeypatch.setattr(engine, "docker", DockerSpy(0, "4 passed"))

    def broken_factory():
        raise RuntimeError("pool is dead")

    ctx = ToolContext(root=root, session_id=1, session_factory=broken_factory, send=Recorder())
    r = await execute_tool(ctx, "run_check", {"preset": "backend_test"})
    assert r["ok"] is True and r["passed"] is True and r["preset"] == "backend_test"
    assert await _rows(sf, aid) == [], "会话炸了就不该有半行账留下"


# ---------- API 面：卡片要读得到 ----------

async def _owner_sf(client):
    return client.app.state.session_factory


async def _items(client):
    r = await client.get("/api/apps")
    assert r.status_code == 200, r.text
    assert isinstance(r.json(), list), r.text[:400]
    return r.json()


async def test_apps_list_carries_test_status(client, tmp_path):
    """列表项带 `test_status`：跑过的臂给真值，没跑过的臂给 null（不是 0、不是 false）。"""
    sf = await _owner_sf(client)
    aid = await _plant_app(sf, tmp_path)
    await ledger.record_result(sf, app_id=aid, preset="backend_test", passed=True,
                              exit_code=0, duration_seconds=3.5,
                              fingerprint=ledger.refresh_fingerprint(tmp_path),
                              output_tail="4 passed")
    item = next(a for a in await _items(client) if a["id"] == aid)
    be = item["test_status"]["backend"]
    assert be["passed"] is True and be["exit_code"] == 0 and be["stale"] is False
    assert be["tested_at"], be
    assert item["test_status"]["frontend"] == {
        "passed": None, "exit_code": None, "stale": False, "tested_at": None}


async def test_untested_app_reports_never_not_missing(client, tmp_path):
    """从没跑过的应用也要有这一键：缺键会让卡片渲染分支静默不测（前端要能区分「未跑」）。"""
    sf = await _owner_sf(client)
    aid = await _plant_app(sf, tmp_path, slug="ledgernever")
    item = next(a for a in await _items(client) if a["id"] == aid)
    assert item["test_status"]["backend"]["passed"] is None
    assert item["test_status"]["backend"]["stale"] is False


async def test_imported_app_has_no_test_status(client, tmp_path):
    """导入工程不在 run_check 覆盖内（ADR-0095）：不亮徽章，也不给一个永远未跑的假靶。"""
    sf = await _owner_sf(client)
    aid = await _plant_app(sf, tmp_path, stack="imported", slug="ledgerimp")
    item = next(a for a in await _items(client) if a["id"] == aid)
    assert item["test_status"] is None


async def test_app_detail_carries_test_status(client, tmp_path):
    """详情与列表同形状：一处判定逻辑两处复用（同 app_service 的既有约定）。"""
    sf = await _owner_sf(client)
    aid = await _plant_app(sf, tmp_path, slug="ledgerdetail")
    await ledger.record_result(sf, app_id=aid, preset="frontend_test", passed=False,
                              exit_code=1, duration_seconds=2)
    r = await client.get(f"/api/apps/{aid}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["test_status"]["frontend"]["passed"] is False
    assert body["test_status"]["backend"]["passed"] is None


# ---------- 源码指纹与「已过期」（票 002） ----------

@pytest.fixture(autouse=True)
def _fresh_fp_cache():
    """指纹带进程内缓存：不清就会把上一轮的指纹漏给下一轮（同 tmp_path 复用时的假新鲜）。"""
    ledger.clear_fingerprint_cache()
    yield
    ledger.clear_fingerprint_cache()


def _tree(root):
    (root / "backend" / "app").mkdir(parents=True, exist_ok=True)
    (root / "backend" / "app" / "main.py").write_text("print(1)\n", encoding="utf-8")
    (root / "frontend" / "src").mkdir(parents=True, exist_ok=True)
    (root / "frontend" / "src" / "App.vue").write_text("<template>a</template>\n", encoding="utf-8")


def test_fingerprint_is_stable_and_byte_sensitive(tmp_path):
    _tree(tmp_path)
    first = ledger.source_fingerprint(tmp_path)
    assert len(first) == 64 and first == ledger.source_fingerprint(tmp_path)
    (root_file := tmp_path / "backend" / "app" / "main.py").write_text("print(2)\n", encoding="utf-8")
    assert ledger.source_fingerprint(tmp_path) != first


def test_fingerprint_ignores_build_and_dep_dirs(tmp_path):
    """`node_modules` / `__pycache__` / 锁之外的产物改动不该让徽章过期：它们不是用户改的代码。"""
    _tree(tmp_path)
    base = ledger.source_fingerprint(tmp_path)
    junk = [
        tmp_path / "frontend" / "node_modules" / "vue" / "index.js",
        tmp_path / "backend" / "__pycache__" / "main.cpython-312.pyc",
        tmp_path / "backend" / "app" / "stale.pyc",
        tmp_path / "frontend" / "dist" / "assets" / "app.js",
    ]
    for p in junk:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"junk")
    assert ledger.source_fingerprint(tmp_path) == base


def test_fingerprint_ignores_hidden_caches_written_by_the_checks_themselves(tmp_path):
    """真容器验收抓到的假过期：`backend_test` 跑完会在挂载的 backend/ 里留下 `.pytest_cache`，
    被算进指纹会让另一臂刚落的账立刻变「已过期」。隐藏目录与覆盖率产物一律不进指纹。"""
    _tree(tmp_path)
    base = ledger.source_fingerprint(tmp_path)
    junk = [
        tmp_path / "backend" / ".pytest_cache" / "v" / "cache" / "lastfailed",
        tmp_path / "frontend" / ".vite" / "deps" / "chunk.js",
        tmp_path / "backend" / ".mypy_cache" / "x.json",
        tmp_path / "backend" / ".coverage",
    ]
    for p in junk:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"artifact")
    assert ledger.source_fingerprint(tmp_path) == base


def test_fingerprint_survives_missing_trees(tmp_path):
    """空工程/只有一侧目录都不能炸：新建中与导入中的工程本来就可能缺 `backend/`。"""
    assert len(ledger.source_fingerprint(tmp_path)) == 64
    (tmp_path / "frontend" / "src").mkdir(parents=True)
    (tmp_path / "frontend" / "src" / "App.vue").write_text("x", encoding="utf-8")
    assert len(ledger.source_fingerprint(tmp_path)) == 64


def test_fingerprint_renaming_a_file_changes_it(tmp_path):
    """只改名不改内容也要算过期：路径本身进了指纹。"""
    _tree(tmp_path)
    base = ledger.source_fingerprint(tmp_path)
    (tmp_path / "backend" / "app" / "main.py").rename(tmp_path / "backend" / "app" / "other.py")
    assert ledger.source_fingerprint(tmp_path) != base


def test_fingerprint_cache_skips_rehash_until_tree_changes(tmp_path, monkeypatch):
    """卡片 5s 轮询不能每次重哈希整棵工程，但改动必须**立刻**可见——所以按树签名判等，
    而不是按时间窗（时间窗会造出「改了代码但徽章 10 秒内还说没过期」的假新鲜）。"""
    _tree(tmp_path)
    calls = []
    real = ledger.source_fingerprint

    def counting(root):
        calls.append(1)
        return real(root)

    monkeypatch.setattr(ledger, "source_fingerprint", counting)
    first = ledger.current_fingerprint(tmp_path)
    assert ledger.current_fingerprint(tmp_path) == first
    assert len(calls) == 1, "工程没动时第二次读必须复用缓存"

    (tmp_path / "backend" / "app" / "main.py").write_text("print(2)\n", encoding="utf-8")
    assert ledger.current_fingerprint(tmp_path) != first
    assert len(calls) == 2, "动过源码要立刻重算，不等任何时间窗"


def test_refresh_fingerprint_reseeds_the_cache(tmp_path):
    """跑完测试要拿当时指纹并让缓存同步：否则缓存里的旧值会让刚落的账立刻显示已过期。"""
    _tree(tmp_path)
    stale_view = ledger.current_fingerprint(tmp_path)
    (tmp_path / "backend" / "app" / "main.py").write_text("print(999)\n", encoding="utf-8")
    fresh = ledger.refresh_fingerprint(tmp_path)
    assert fresh != stale_view
    assert ledger.current_fingerprint(tmp_path) == fresh


async def test_backend_test_run_records_the_live_fingerprint(wired_app, monkeypatch):
    sf, aid, root = wired_app
    monkeypatch.setattr(engine, "docker", DockerSpy(0, "4 passed"))
    ctx = ToolContext(root=root, session_id=1, session_factory=sf, send=Recorder())
    await execute_tool(ctx, "run_check", {"preset": "backend_test"})
    async with sf() as s:
        got = (await s.execute(text(
            "SELECT fingerprint FROM app_test_result WHERE app_id = :i"), {"i": aid})).scalar()
    assert got == ledger.source_fingerprint(root) and len(got) == 64


async def test_status_stale_after_code_changes(client, tmp_path):
    """测过又改了代码 → 徽章转「已过期」，但上次结果保留（hover 要说清上次是通过）。"""
    sf = await _owner_sf(client)
    _tree(tmp_path)
    aid = await _plant_app(sf, tmp_path, slug="ledgerstale")
    fp = ledger.refresh_fingerprint(tmp_path)
    await ledger.record_result(sf, app_id=aid, preset="backend_test", passed=True,
                              exit_code=0, duration_seconds=1, fingerprint=fp)
    item = next(a for a in await _items(client) if a["id"] == aid)
    assert item["test_status"]["backend"]["stale"] is False

    (tmp_path / "frontend" / "src" / "App.vue").write_text("<template>changed</template>\n",
                                                           encoding="utf-8")
    item = next(a for a in await _items(client) if a["id"] == aid)
    be = item["test_status"]["backend"]
    assert be["stale"] is True and be["passed"] is True, "过期不等于失败"


async def test_attach_status_scans_fingerprints_off_the_event_loop(client, tmp_path, monkeypatch):
    """过期判定要扫源码树：必须在工作线程里算，同步跑在事件循环里会把并发的侧栏请求全堵住。"""
    import threading
    sf = await _owner_sf(client)
    _tree(tmp_path)
    aid = await _plant_app(sf, tmp_path, slug="ledgerthread")
    await ledger.record_result(sf, app_id=aid, preset="backend_test", passed=True,
                              exit_code=0, duration_seconds=1,
                              fingerprint=ledger.refresh_fingerprint(tmp_path))
    seen = []
    real = ledger.current_fingerprint

    def probe(root):
        seen.append(threading.current_thread())
        return real(root)

    monkeypatch.setattr(ledger, "current_fingerprint", probe)
    item = next(a for a in await _items(client) if a["id"] == aid)
    assert item["test_status"]["backend"]["stale"] is False
    assert seen, "有账且拿得到工程根的应用必须参与过期判定"
    assert all(t is not threading.main_thread() for t in seen), "指纹扫盘必须在工作线程里跑"


async def test_status_stays_fresh_when_only_docs_change(client, tmp_path):
    """改文档/改 deploy/ 不该让徽章过期：受测面只有 `backend/` 与 `frontend/`。"""
    sf = await _owner_sf(client)
    _tree(tmp_path)
    aid = await _plant_app(sf, tmp_path, slug="ledgerdocs")
    await ledger.record_result(sf, app_id=aid, preset="backend_test", passed=True,
                              exit_code=0, duration_seconds=1,
                              fingerprint=ledger.refresh_fingerprint(tmp_path))
    (tmp_path / "README.md").write_text("改写说明\n", encoding="utf-8")
    (tmp_path / "deploy").mkdir(exist_ok=True)
    (tmp_path / "deploy" / "dev-compose.yml").write_text("services: {}\n", encoding="utf-8")
    item = next(a for a in await _items(client) if a["id"] == aid)
    assert item["test_status"]["backend"]["stale"] is False


async def test_detail_resolves_root_without_root_path(client, tmp_path):
    """详情响应本来没有 `root_path`：过期判定要自己回表取工程根，不能默默当不过期。"""
    sf = await _owner_sf(client)
    _tree(tmp_path)
    aid = await _plant_app(sf, tmp_path, slug="ledgerdetailroot")
    await ledger.record_result(sf, app_id=aid, preset="backend_test", passed=True,
                              exit_code=0, duration_seconds=1,
                              fingerprint=ledger.refresh_fingerprint(tmp_path))
    (tmp_path / "backend" / "app" / "main.py").write_text("print('edited')\n", encoding="utf-8")
    body = (await client.get(f"/api/apps/{aid}")).json()
    assert body["test_status"]["backend"]["stale"] is True



# ---------- 历史查询端点（票 005）----------

async def _seed(client, tmp_path, slug, rows):
    sf = await _owner_sf(client)
    aid = await _plant_app(sf, tmp_path, slug=slug)
    for preset, passed in rows:
        await ledger.record_result(sf, app_id=aid, preset=preset, passed=passed,
                                  exit_code=0 if passed else 1, duration_seconds=1)
    return aid


async def test_history_is_newest_first_and_filterable(client, tmp_path):
    aid = await _seed(client, tmp_path, "ledgerhist",
                      [("backend_test", True), ("frontend_test", False), ("backend_test", False)])
    body = (await client.get(f"/api/apps/{aid}/test-results")).json()
    got = [(x["preset"], x["passed"]) for x in body["items"]]
    assert got[0] == ("backend_test", False), got          # 同档多次：最近一条在最前
    assert {g[0] for g in got} == {"backend_test", "frontend_test"}
    assert all(x["tested_at"] >= y["tested_at"] for x, y in zip(body["items"], body["items"][1:]))

    only_fe = (await client.get(f"/api/apps/{aid}/test-results?preset=frontend_test")).json()
    assert [x["preset"] for x in only_fe["items"]] == ["frontend_test"]


async def test_history_carries_output_tail_for_triage(client, tmp_path):
    sf = await _owner_sf(client)
    aid = await _plant_app(sf, tmp_path, slug="ledgertail")
    await ledger.record_result(sf, app_id=aid, preset="backend_test", passed=False,
                              exit_code=1, duration_seconds=2, output_tail="AssertionError: 42")
    item = (await client.get(f"/api/apps/{aid}/test-results")).json()["items"][0]
    assert item["output_tail"] == "AssertionError: 42" and item["passed"] is False


async def test_history_limit_is_clamped_and_guarded(client, tmp_path):
    aid = await _seed(client, tmp_path, "ledgerlim",
                      [("backend_test", bool(i % 2)) for i in range(3)])
    assert len((await client.get(f"/api/apps/{aid}/test-results?limit=2")).json()["items"]) == 2
    assert len((await client.get(f"/api/apps/{aid}/test-results?limit=9999")).json()["items"]) == 3
    for bad in ("0", "-1", "abc"):
        r = await client.get(f"/api/apps/{aid}/test-results?limit={bad}")
        assert r.status_code == 400, (bad, r.status_code, r.text)


async def test_history_rejects_unknown_preset_without_a_500(client, tmp_path):
    """非法 preset 必须是 400 族：转译漏一处就是 500，前端只看得见「请求失败」。"""
    aid = await _seed(client, tmp_path, "ledgerbad", [("backend_test", True)])
    r = await client.get(f"/api/apps/{aid}/test-results?preset=rm+-rf")
    assert r.status_code == 400, (r.status_code, r.text)


async def test_history_permission_matches_the_detail(client, tmp_path):
    """判权与详情同一个入口：未登录 401、别人的/不存在的 404。

    这里不能同时要 `anon_client` 夹具——`client` 就是注册后的同一个对象（conftest 的说明），
    两个名字指向一份 cookie，所以另起一个裸 client。
    """
    from httpx import ASGITransport, AsyncClient

    aid = await _seed(client, tmp_path, "ledgerperm", [("backend_test", True)])
    async with AsyncClient(transport=ASGITransport(app=client.app), base_url="http://t") as bare:
        assert (await bare.get(f"/api/apps/{aid}/test-results")).status_code == 401
    assert (await client.get("/api/apps/999999/test-results")).status_code == 404


async def test_history_defaults_to_twenty_and_caps_at_hundred(client, tmp_path):
    """默认 20、上限 100 都要有区分性断言：只种 3 行时删掉 `min(n, HISTORY_MAX)` 也照样绿。"""
    sf = await _owner_sf(client)
    aid = await _plant_app(sf, tmp_path, slug="ledgercap")
    for _ in range(105):
        await ledger.record_result(sf, app_id=aid, preset="backend_test", passed=True,
                                  exit_code=0, duration_seconds=0.1)
    default = (await client.get(f"/api/apps/{aid}/test-results")).json()["items"]
    assert len(default) == 20, "缺省 limit 必须是 20"
    capped = (await client.get(f"/api/apps/{aid}/test-results?limit=999")).json()["items"]
    assert len(capped) == 100, "上限必须是 100（多一行都不行）"


async def test_shared_list_carries_test_status_and_collaborator_reads_history(
        two_auth_clients, tmp_path):
    """US-16/US-17 的两个「有代码无断言」缺口：共享列表带 test_status、被共享者可读历史。"""
    alice, bob = two_auth_clients
    sf = alice.app.state.session_factory
    aid = await _plant_app(sf, tmp_path, slug="ledgershared")
    async with sf() as s:
        bob_id = (await s.execute(text("SELECT id FROM actor WHERE nickname='bob'"))).scalar()
        alice_id = (await s.execute(text("SELECT id FROM actor WHERE nickname='alice'"))).scalar()
        await s.execute(text(
            "INSERT INTO app_share (app_id, user_id, created_by) VALUES (:a, :u, :o)"),
            {"a": aid, "u": bob_id, "o": alice_id})
        await s.commit()
    await ledger.record_result(sf, app_id=aid, preset="backend_test", passed=True,
                              exit_code=0, duration_seconds=1)

    shared = await bob.get("/api/apps/shared")
    assert shared.status_code == 200, shared.text
    item = next(a for a in shared.json() if a["id"] == aid)
    assert item["test_status"]["backend"]["passed"] is True
    assert item["test_status"]["frontend"]["passed"] is None

    hist = await bob.get(f"/api/apps/{aid}/test-results")
    assert hist.status_code == 200, hist.text
    assert [x["preset"] for x in hist.json()["items"]] == ["backend_test"]
