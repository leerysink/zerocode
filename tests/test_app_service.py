# tests/test_app_service.py
import json
import os
import shutil
import pytest
from pathlib import Path
from sqlalchemy import text
from app.db import make_engine, make_session_factory
from app.deploy import compose, ports, provision
from app.deploy.errors import DeployError
from app.services import app_service

pytestmark = pytest.mark.asyncio

SLUG = "zctask5"
# 隔离目录按进程 PID 分段：同一工作区可能有并行会话同时跑 pytest，固定路径会互踩成
# 「目录已存在且非空」的假红（2026-12-25 全量实测 12 例）。PID 不同的两次运行各用各的目录。
_PID = os.getpid()
ROOT = Path(f"D:/__zc_task5_{_PID}__/{SLUG}")   # 隔离目录：不落仓库 apps/（裁定 R-B：create 调用一律显式传 root）
ROOT2 = Path(f"D:/__zc_task5_b_{_PID}__/{SLUG}")  # 同 slug 的另一个空目录：用于绕过目录预检、精确命中 _insert_rows 分支
SEED_SLUG = "zctask5seed"                # 端口竞态用例的占位应用（本文件自己的产物，收尾/起手都清）
SEED_ROOT = f"D:/__zc_task5_{_PID}__seed"

async def _wipe():
    """清本文件自己的产物（含上一次崩溃残留的占位行）。

    只按本文件的 slug / root_path 精确删——共享 dev 库里并行会话的应用行（test1 等）一律不碰，
    那些行是门禁假红的来源，靠断言相对化来免疫（本波 Task 1），不靠清库。
    """
    sf = make_session_factory(make_engine())
    try:
        await provision.drop_env(sf, SLUG, "dev")
    except Exception:
        pass
    async with sf() as s:
        await s.execute(text("DELETE FROM app_project WHERE slug = ANY(:s)"), {"s": [SLUG, SEED_SLUG]})
        await s.execute(text("DELETE FROM workspace WHERE root_path = ANY(:p)"),
                        {"p": [str(ROOT), str(ROOT2), SEED_ROOT]})
        await s.commit()
    shutil.rmtree(ROOT.parent, ignore_errors=True)
    shutil.rmtree(ROOT2.parent, ignore_errors=True)

@pytest.fixture(autouse=True)
async def _clean():
    await _wipe()
    yield
    await _wipe()

async def test_create_app_happy_path():
    sf = make_session_factory(make_engine())
    app = await app_service.create_app_project(
        sf, name="测试应用", slug=SLUG, scale="small", stack="vue3-fastapi", root=str(ROOT))
    assert app["slug"] == SLUG and app["scale"] == "small"
    assert app["prod_port"] % 2 == 0 and app["dev_port"] == app["prod_port"] + 1
    # 目录产物
    assert (ROOT / "app.json").is_file()
    assert (ROOT / "backend" / "app" / "main.py").is_file()
    assert list((ROOT / "sqlchange").glob("D*.sql"))          # P2 数据轨种子（结构真相已迁至 schema.sql）
    assert (ROOT / "schema" / "schema.sql").is_file()          # P2 结构轨声明式快照
    assert not list((ROOT / "sqlchange").glob("V*.sql"))       # 不再有结构增量 V 文件
    assert (ROOT / "deploy" / "dev-compose.yml").is_file()      # 由 ensure_deploy_files 生成（Task 10）
    assert (ROOT / "deploy" / ".env").is_file()
    # 裁定 R-A：端口分配前置于 render —— README 必须渲染出真实端口，不得是空端口
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"http://localhost:{app['dev_port']}" in readme
    # 数据库供给
    cred = await provision.read_cred(sf, SLUG, "dev")
    assert cred and cred["db"] == f"{SLUG}_dev"
    # 平台记录
    rows = await app_service.list_apps(sf)
    assert any(a["slug"] == SLUG for a in rows)
    detail = await app_service.get_app(sf, app["id"])
    assert detail["workspace_id"] > 0
    import json
    meta = json.loads((ROOT / "app.json").read_text(encoding="utf-8"))
    assert meta["schema"] == "zc-app/1" and meta["database"]["dev"]["name"] == f"{SLUG}_dev"
    assert "password" not in meta

async def test_create_app_rejects_bad_scale_stack():
    sf = make_session_factory(make_engine())
    with pytest.raises(DeployError):
        await app_service.create_app_project(
            sf, name="x", slug=SLUG, scale="middle", stack="vue3-fastapi", root=str(ROOT))
    with pytest.raises(DeployError):
        await app_service.create_app_project(
            sf, name="x", slug=SLUG, scale="large", stack="vue3-fastapi", root=str(ROOT))  # large 锁定 springboot
    # 小型档三个栈今天全部已交付，档位反方向仍要守：small + 大型栈一律拒
    with pytest.raises(DeployError):
        await app_service.create_app_project(
            sf, name="x", slug=SLUG, scale="small", stack="vue3-springboot", root=str(ROOT))
    assert not ROOT.exists()


async def test_delivery_gate_still_blocks_undelivered_stack(monkeypatch, tmp_path):
    """栈交付闸门（裁定 R-C）判据本体：模板层目录不存在 → 400「尚未开放」，且不留半成品目录。

    小栈补齐后没有一个真栈会被它拦下，所以判据只能靠「把模板根指到一个空目录」来钉：
    变异检查——注释掉 app_service 里的存在性判定，本用例必须红（否则向导里又能出现必挂的选项）。
    """
    monkeypatch.setattr(app_service, "TEMPLATES", tmp_path / "no-such-templates")
    sf = make_session_factory(make_engine())
    with pytest.raises(DeployError) as ei:
        await app_service.create_app_project(
            sf, name="x", slug=SLUG, scale="small", stack="vue3-fastapi", root=str(ROOT))
    assert ei.value.status == 400 and "尚未开放" in str(ei.value)
    assert not ROOT.exists()


async def test_create_app_node_stack_lays_typescript_backend():
    """US-01：选 Node 栈创建成功，铺底是 TypeScript 工程（不是 Python 那套），双轨目录照旧在位。"""
    sf = make_session_factory(make_engine())
    await app_service.create_app_project(
        sf, name="Node 应用", slug=SLUG, scale="small", stack="vue3-node", root=str(ROOT))
    assert (ROOT / "backend" / "src" / "index.ts").is_file()
    assert (ROOT / "backend" / "tsconfig.json").is_file()
    assert not (ROOT / "backend" / "requirements.txt").exists()
    assert not (ROOT / "backend" / "app").exists()
    pkg = json.loads((ROOT / "backend" / "package.json").read_text(encoding="utf-8"))
    assert "5." in pkg["dependencies"]["express"] and "pg-promise" in pkg["dependencies"]
    # 铺底零修改可预览的四件事实：健康路径、app.json 栈、数据轨种子、无占位符残留
    meta = json.loads((ROOT / "app.json").read_text(encoding="utf-8"))
    assert meta["stack"] == "vue3-node" and meta["health"]["backend"] == "/api/health"
    assert list((ROOT / "sqlchange").glob("D*.sql"))
    assert (ROOT / "deploy" / "dev-compose.yml").is_file()
    for p in ROOT.rglob("*"):
        # `.git` 是工作区版本线的平台元数据（ADR-0099），不是模板产物；
        # 二进制对象里偶然出现 `{{` 不算占位符残留
        if p.is_file() and ".git" not in p.relative_to(ROOT).parts:
            assert "{{" not in p.read_text(encoding="utf-8", errors="replace"), p

async def test_create_app_static_stack_lays_no_backend_or_sql():
    """US-02 + US-05：static 创建成功、产物零 SQL 零后端，但库与凭据照旧供给。

    两个半边都得钉：只钉「没有 sqlchange」会放行「顺手给 static 跳过 provision」那种"优化"——
    D-5 的取舍是**宁可浪费一对没人用的库，也不让创建链路出现栈分支**；而只钉 provision 那半边，
    「脚手架又给纯前端补了句 INSERT INTO demo_notes」就会溜过去（首预览红在 run.sh）。
    """
    sf = make_session_factory(make_engine())
    await app_service.create_app_project(
        sf, name="静态页应用", slug=SLUG, scale="small", stack="static", root=str(ROOT))
    for gone in ("backend", "schema", "sqlchange"):
        assert not (ROOT / gone).exists(), gone
    assert not list(ROOT.rglob("*.sql"))
    assert (ROOT / "frontend" / "nginx.conf").is_file()
    meta = json.loads((ROOT / "app.json").read_text(encoding="utf-8"))
    assert meta["stack"] == "static" and meta["health"]["backend"] == ""
    dev = (ROOT / "deploy" / "dev-compose.yml").read_text(encoding="utf-8")
    assert "migrate" not in dev and "backend:" not in dev   # 闸门与后端服务都不在，只剩一个 vite
    cred = await provision.read_cred(sf, SLUG, "dev")
    assert cred and cred["db"] == f"{SLUG}_dev"             # provision 栈无关
    assert f"DEV_DB={SLUG}_dev" in (ROOT / "deploy" / ".env").read_text(encoding="utf-8")
    for p in ROOT.rglob("*"):
        # `.git` 是工作区版本线的平台元数据（ADR-0099），不是模板产物；
        # 二进制对象里偶然出现 `{{` 不算占位符残留
        if p.is_file() and ".git" not in p.relative_to(ROOT).parts:
            assert "{{" not in p.read_text(encoding="utf-8", errors="replace"), p


async def test_create_app_rejects_name_over_100():
    """M-2（终审 F-02）：150 字名此前穿透 VARCHAR(100) 抛 DBAPIError、被兜底包装成「创建应用失败: <SQLAlchemy 原文>」；
    入口必须按 strip 后 1..100 校验，中文 400 且不做任何渲染/落库动作（ROOT 不得出现半成品目录）。"""
    sf = make_session_factory(make_engine())
    with pytest.raises(DeployError) as ei:
        await app_service.create_app_project(
            sf, name="长" * 150, slug=SLUG, scale="small", stack="vue3-fastapi", root=str(ROOT))
    assert ei.value.status == 400
    msg = str(ei.value)
    assert "名称" in msg and "100" in msg and "VARCHAR" not in msg   # 中文引导，不外露驱动原文
    assert not ROOT.exists()
    # 空白名（strip 后为空）同样拒：长度判定基于 strip 后的值
    with pytest.raises(DeployError) as ei2:
        await app_service.create_app_project(
            sf, name="   ", slug=SLUG, scale="small", stack="vue3-fastapi", root=str(ROOT))
    assert ei2.value.status == 400


async def test_create_app_duplicate_slug():
    sf = make_session_factory(make_engine())
    await app_service.create_app_project(
        sf, name="一", slug=SLUG, scale="small", stack="vue3-fastapi", root=str(ROOT))
    with pytest.raises(DeployError) as ei:
        await app_service.create_app_project(
            sf, name="二", slug=SLUG, scale="small", stack="vue3-fastapi", root=str(ROOT))
    assert ei.value.status == 409

async def test_create_app_rollback_on_provision_failure(monkeypatch):
    sf = make_session_factory(make_engine())
    async def boom(*a, **k):
        raise RuntimeError("pg down")
    monkeypatch.setattr(app_service.provision, "provision_env", boom)
    with pytest.raises(DeployError):
        await app_service.create_app_project(
            sf, name="x", slug=SLUG, scale="small", stack="vue3-fastapi", root=str(ROOT))
    assert not ROOT.exists()                                   # 目录已回滚
    async with sf() as s:
        assert (await s.execute(text(
            "SELECT count(*) FROM app_project WHERE slug=:s"), {"s": SLUG})).scalar() == 0
        assert (await s.execute(text(
            "SELECT count(*) FROM workspace WHERE root_path=:p"), {"p": str(ROOT)})).scalar() == 0

async def test_create_app_port_race_falls_back_to_unique(monkeypatch):
    """裁定 R-A 兜底：只读探测与行插入之间的端口竞态，由 app_project.prod_port UNIQUE 拦下 → 409 且全回滚。

    硬化（本波 Task 1）：占位应用的端口对改为**从共享 dev 库当前登记状态推导**（ports.allocate_pair），
    不再钉死 8210/8211。原写法在段首被他方应用行（并行会话 / 冒烟残留）占住时，插桩自己先撞
    app_project_prod_port_key 而假红（造干扰实测：Key (prod_port)=(8210) already exists）——
    用例要验的是「同一对被抢走」，与是哪一对无关，故被抢的那一对也必须跟着环境推导。
    """
    sf = make_session_factory(make_engine())
    async with sf() as s:
        seed_prod, seed_dev = await ports.allocate_pair(s)        # 此刻真实可用的一对（避开一切已登记/占用）
    async with sf() as s:                                         # 占位应用把这**一对**登记占走
        wid = (await s.execute(text(
            "INSERT INTO workspace (name, root_path) VALUES ('占位', :p) RETURNING id"),
            {"p": SEED_ROOT})).scalar()
        await s.execute(text(
            "INSERT INTO app_project (workspace_id, name, slug, scale, stack, prod_port, dev_port) "
            "VALUES (:w, '占位', :sl, 'small', 'static', :pp, :dp)"),
            {"w": wid, "sl": SEED_SLUG, "pp": seed_prod, "dp": seed_dev})
        await s.commit()
    try:
        async def fake_pair(session, probe=None):                 # 探测被绕过 → 模拟并发抢走同一对
            return seed_prod, seed_dev
        monkeypatch.setattr(app_service, "allocate_pair", fake_pair)
        with pytest.raises(DeployError) as ei:
            await app_service.create_app_project(
                sf, name="竞态", slug=SLUG, scale="small", stack="vue3-fastapi", root=str(ROOT))
        assert ei.value.status == 409
        assert not ROOT.exists()                                  # 已渲染的半成品目录一并回滚
        async with sf() as s:
            assert (await s.execute(text(
                "SELECT count(*) FROM app_project WHERE slug=:s"), {"s": SLUG})).scalar() == 0
            assert (await s.execute(text(
                "SELECT count(*) FROM workspace WHERE root_path=:p"), {"p": str(ROOT)})).scalar() == 0
    finally:
        async with sf() as s:
            await s.execute(text("DELETE FROM app_project WHERE slug=:s"), {"s": SEED_SLUG})
            await s.execute(text("DELETE FROM workspace WHERE root_path=:p"), {"p": SEED_ROOT})
            await s.commit()

async def test_create_app_duplicate_slug_insert_row():
    """I-1：dup_slug 命中 _insert_rows 分支时（目录预检被不同空目录绕过），回滚绝不得销毁既有应用的库与凭据。"""
    sf = make_session_factory(make_engine())
    app = await app_service.create_app_project(
        sf, name="既有应用", slug=SLUG, scale="small", stack="vue3-fastapi", root=str(ROOT))
    cred = await provision.read_cred(sf, SLUG, "dev")
    assert cred and cred["db"] == f"{SLUG}_dev"            # 前置：A 的凭据键与 dev 库真实存在

    async def _select1():                                  # 用 A 自己的凭据连它的 dev 库
        from sqlalchemy.ext.asyncio import create_async_engine
        e = create_async_engine(
            f"postgresql+asyncpg://{cred['user']}:{cred['password']}@localhost:5433/{cred['db']}")
        try:
            async with e.connect() as c:
                return (await c.execute(text("SELECT 1"))).scalar()
        finally:
            await e.dispose()

    assert await _select1() == 1

    with pytest.raises(DeployError) as ei:                 # 同 slug、不同空目录 → 必进 _insert_rows
        await app_service.create_app_project(
            sf, name="撞车应用", slug=SLUG, scale="small", stack="vue3-fastapi", root=str(ROOT2))
    assert ei.value.status == 409 and "slug 已存在" in str(ei.value)
    # 关键断言：A 零损伤（回滚只允许删本流自己建的东西）
    assert (ROOT / "app.json").is_file()                   # A 的目录未被 rmtree
    assert await provision.read_cred(sf, SLUG, "dev") == cred   # dbcred 键未被 drop_env 抹掉
    assert await _select1() == 1                           # A 的 dev 库未被 DROP
    rows = await app_service.list_apps(sf)
    # 相对化（本波 Task 1）：共享 dev 库里可以并存他方会话的应用行，全表条数不是本用例的不变式；
    # 要钉的是「本 slug 恰一行」——既没误删 A，也没留下撞车行。
    mine = [a for a in rows if a["slug"] == SLUG]
    assert len(mine) == 1 and mine[0]["id"] == app["id"]
    assert not ROOT2.exists()                              # 本次半成品目录仍应被清理
    async with sf() as s:                                  # 本次未提交任何 workspace 行
        assert (await s.execute(text(
            "SELECT count(*) FROM workspace WHERE root_path=:p"), {"p": str(ROOT2)})).scalar() == 0


@pytest.mark.parametrize("bad", ['库存<管理>', 'R&D 中心', '设备"台账"', 'C:\\仓库', '巡检\n日志', 'a\x00b'])
async def test_check_name_rejects_source_breaking_chars(bad):
    """名字会被内插进生成工程的 pom/Java/py/html，这些宿主没有通用转义，入口就得拒。"""
    with pytest.raises(DeployError, match="应用名称"):
        app_service.check_name(bad)


@pytest.mark.parametrize("ok", ["来料登记", "库存 管理 v2", "O'Brien 仓库", "巡检·看板", "50% 折扣", "a" * 100])
async def test_check_name_still_accepts_ordinary_names(ok):
    """对照钉：只拒写坏源码的字符，不顺手把中文/空格/单引号/%/长度边界一起拒掉。

    `50% 折扣` 是 I-1 的另一半：模板侧靠「名字只作格式化实参」兜住，不是平台拒 `%`，
    有人反手把 `%` 加进 NAME_UNSAFE 时这条会红。
    """
    assert app_service.check_name(ok) == ok


async def test_large_stack_health_path_matches_template():
    """健康路径必须与模板真实探针同形（决策 D-7：context-path /api + actuator base-path /）。

    这个值会写进 app.json，再经 contract.py 原文喂给 AI、经 store/release.py 打进商店包；
    留 /actuator/health 就是让 AI 按一个 404 的路径去改后端。整栈真创建的端到端断言在
    `test_create_large_app_end_to_end_lands_the_springboot_stack`。
    """
    assert app_service.HEALTH_BY_STACK["vue3-springboot"] == "/api/health"


async def test_create_large_app_end_to_end_lands_the_springboot_stack():
    """大型栈端到真创建（B2）：真建库、真渲染、真落盘，把 Phase A+B 的接缝钉住。

    创建闸门与 `HEALTH_BY_STACK` 单看都不新（A3 落模板、A4c 改健康路径），但没人验过
    「用户选 large + vue3-springboot」这条路今天真能走到磁盘上：模板缺失、scaffold 渲染报错、
    compose 忘渲染 dev 件、密钥没回填——都在此处暴露，而不是到 B4 真跑时才发现。
    """
    sf = make_session_factory(make_engine())
    app = await app_service.create_app_project(
        sf, name="大型", slug=SLUG, scale="large", stack="vue3-springboot", root=str(ROOT))
    assert app["scale"] == "large" and app["stack"] == "vue3-springboot"
    # 模板真渲染：后端工程与结构快照都在，包名已改过（不是 base-pro 的 com.leerysink）
    assert (ROOT / "backend" / "pom.xml").is_file()
    assert (ROOT / "backend" / "src" / "main" / "java" / "com" / "zerocode" / "app").is_dir()
    assert (ROOT / "schema" / "schema.sql").is_file()
    # A2 的让位：本栈自带 RBAC 基线种子，平台不得再追 demo_notes
    assert sorted(p.name for p in (ROOT / "sqlchange").glob("*.sql")) == ["D20260101_01_rbac_seed.sql"]
    meta = json.loads((ROOT / "app.json").read_text(encoding="utf-8"))
    assert meta["health"] == {"frontend": "/", "backend": "/api/health"}
    # B1 的 compose 分支：maven 就地跑 + 栈私有 redis（B1 N-3 改名后的名字）
    dev_y = (ROOT / "deploy" / "dev-compose.yml").read_text(encoding="utf-8")
    assert "maven:3.9-eclipse-temurin-17" in dev_y and "appredis" in dev_y
    # C1 已放行大型栈发布（原 N-5 钉的「不带 prod 件」临时态翻案）：创建即落一份可 build 的 prod 件
    prod_y = (ROOT / "deploy" / "prod-compose.yml").read_text(encoding="utf-8")
    assert f"zc-{SLUG}-backend:prod-${{PROD_VERSION}}" in prod_y and "appredis" in prod_y
    # 密钥位不是空字（ensure 回填过），否则 compose 的 `${VAR:?}` 会在起栈时直接拒收
    env = (ROOT / "deploy" / ".env").read_text(encoding="utf-8")
    assert compose._env_get(env, "JWT_SECRET") and compose._env_get(env, "REDIS_PASSWORD")
    # 库里的凭据 → `deploy/.env`（建库后供给 ensure 的那一段）；模板 mapping 里的 DEV_DB 不靠这句钉，
    # 它在 test_store_install_seam.py::test_materialize_replaces_template_render 那里有钉。
    assert compose._env_get(env, "DEV_DB") == f"{SLUG}_dev"
    # 裁定 R-A 在大型栈同样成立：README 里是渲染后的真端口，不是 {{DEV_PORT}} 空占位
    # （平台占位符自检归 scaffold，这里只验「创建路径传对了映射」）
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"http://localhost:{app['dev_port']}" in readme
    assert "{{DEV_PORT}}" not in readme


# ---------------------------------------------------------------------------
# 移动栈登记（规格 2026-11-03 §5，决策 D-2/D-4/D-5）
# ---------------------------------------------------------------------------

async def test_mobile_stack_is_registered_as_large_only():
    """移动栈是第 5 个 stack key，且只挂在 large 档下。

    它不进 SMALL_STACKS 是 D-4 的地基：小型栈模板后端匿名、无鉴权代码，
    移动端一登录就要重造整套安全体系。健康路径与大型栈同形（context-path /api）。
    """
    assert app_service.MOBILE_STACK == "vue3-springboot-mobile"
    assert app_service.MOBILE_STACK in app_service.LARGE_STACKS
    assert app_service.MOBILE_STACK not in app_service.SMALL_STACKS
    assert app_service.MOBILE_STACK in app_service.STACKS
    assert app_service.HEALTH_BY_STACK[app_service.MOBILE_STACK] == "/api/health"


async def test_mobile_stack_renders_base_then_overlay_not_a_copy():
    """叠加层而非复制整份模板（ADR-0039）：基底是 springboot，覆盖层只带移动端那一层。

    这条断言存在的意义是拦住「图省事把 vue3-springboot 目录拷一份改名」的实现——
    那会让仓库里出现两份 springboot 后端代码，修一个 bug 要改两处。
    """
    assert app_service.template_layers_of(app_service.MOBILE_STACK) == (
        app_service.LARGE_STACK, app_service.MOBILE_OVERLAY)
    # 其余栈仍是「一个栈一个目录」，不得被顺手改成叠加形态
    assert app_service.template_layers_of(app_service.LARGE_STACK) == (app_service.LARGE_STACK,)
    assert app_service.template_layers_of("vue3-fastapi") == ("vue3-fastapi",)


async def test_create_app_rejects_mobile_stack_with_small_scale():
    """反向闸门：small + 移动栈必须拒。

    只守「large ⇒ 必须 springboot 系」而不守反方向，用户/前端一填错就会拿到一个
    scale 与 stack 语义打架的应用行，且它渲染出来的是大型栈目录。
    """
    sf = make_session_factory(make_engine())
    with pytest.raises(DeployError):
        await app_service.create_app_project(
            sf, name="x", slug=SLUG, scale="small", stack=app_service.MOBILE_STACK, root=str(ROOT))
    assert not ROOT.exists()
