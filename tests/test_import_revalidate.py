# tests/test_import_revalidate.py
"""清单的第二次校验（票 007 收尾 / 规格 US-06）。

为什么必须有第二次：清单对 AI 只读、由**人**在工作台改（票 008 的设计），创建时那一次
校验早就过去了。人改坏一格（两个入口服务、上下文越界、依赖指向不存在的服务）如果不在
起栈/发布时重判，症状是 `docker compose up` 甩一句英文的 undefined service——
发生在用户已经点了启动之后，而且他完全不知道是刚才那一格改坏了。

同样重要的是**不放在哪里**：`render_meta` 是渲染入口的单点，但停止链路也在用它。
`stop_dev` 的注释写着「停栈是栈卡死时唯一的自救通道，不许把它变成点不动」——
清单坏了必须还能停栈，所以校验只在启动与发布两处。这条也钉成测试。
"""
import json
from pathlib import Path

import pytest

from app.deploy import engine, prod
from app.deploy.manifest import SCHEMA_V2, IMPORTED_STACK

V1_APP = {"id": 1, "slug": "a", "stack": "vue3-fastapi", "scale": "small",
          "prod_port": 8210, "dev_port": 8211}
IMPORTED_APP = {"id": 2, "slug": "bim", "stack": IMPORTED_STACK, "scale": IMPORTED_STACK,
                "prod_port": 8212, "dev_port": 8213}

GOOD = {"schema": SCHEMA_V2, "name": "云", "slug": "bim", "stack": IMPORTED_STACK,
        "ports": {"prod": 8212, "dev": 8213},
        "services": [{"name": "web", "context": "web", "expose": True, "dev_mode": "build"}],
        "infra": []}


@pytest.fixture
async def parity_off(client):
    """用例结束后删掉 `deploy.skip_schema_parity`。

    这个键不在 conftest 的种子名单里，插了不还原就会泄漏给同一会话后续所有用例——
    包括 v1 里断言「等价校验该拦下漂移」的那几条，把闸门该拦静默变成闸门被关。
    """
    yield
    from sqlalchemy import text
    async with client.app.state.session_factory() as s:
        await s.execute(text(
            "DELETE FROM app_config WHERE key = 'deploy.skip_schema_parity' "
            "AND owner_user_id IS NULL"))
        await s.commit()


def write(root: Path, meta: dict):
    (root / "app.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def test_v1_never_enters_the_manifest_path(tmp_path):
    """v1 不读清单：存量应用的清单是行字典归一出来的，判它等于给五个栈凭空加一道失败面。"""
    assert engine.manifest_problems(V1_APP, tmp_path) == []   # 目录里根本没有 app.json


def test_valid_manifest_reports_nothing(tmp_path):
    write(tmp_path, GOOD)
    assert engine.manifest_problems(IMPORTED_APP, tmp_path) == []


@pytest.mark.parametrize("break_it", [
    {"services": [{"name": "a", "context": "a", "expose": True},
                  {"name": "b", "context": "b", "expose": True}]},          # 两个入口
    {"services": [{"name": "a", "context": "../outside", "expose": True}]},  # 越界上下文
    {"services": [{"name": "a", "context": "a", "expose": True,
                   "dev_mode": "mount"}]},                                   # 挂卷却没有运行时基座
    {"services": [{"name": "a", "context": "a", "expose": True,
                   "depends_on": ["ghost"]}]},                               # 依赖不存在
])
def test_human_edits_are_caught_before_the_stack_starts(tmp_path, break_it):
    write(tmp_path, {**GOOD, **break_it})
    problems = engine.manifest_problems(IMPORTED_APP, tmp_path)
    assert problems, break_it


async def test_preflight_blocks_a_broken_manifest(client, tmp_path, parity_off):
    from sqlalchemy import text
    async with client.app.state.session_factory() as s:
        await s.execute(text(
            "INSERT INTO app_config (key, value) VALUES ('deploy.skip_schema_parity','true') "
            "ON CONFLICT (owner_user_id, key) DO UPDATE SET value='true'"))
        await s.commit()
    write(tmp_path, {**GOOD, "services": [
        {"name": "a", "context": "a", "expose": True},
        {"name": "b", "context": "b", "expose": True}]})
    items = [i async for i in prod.preflight_checks(
        client.app.state.session_factory, tmp_path, IMPORTED_APP, None)]
    blocks = [i for i in items if i["kind"] == "block"]
    assert any(i["code"] == "import_manifest" for i in blocks), items
    assert any("入口服务" in i["message"] for i in blocks), items


async def test_preflight_passes_a_clean_manifest(client, tmp_path, parity_off):
    from sqlalchemy import text
    async with client.app.state.session_factory() as s:
        await s.execute(text(
            "INSERT INTO app_config (key, value) VALUES ('deploy.skip_schema_parity','true') "
            "ON CONFLICT (owner_user_id, key) DO UPDATE SET value='true'"))
        await s.commit()
    write(tmp_path, GOOD)
    items = [i async for i in prod.preflight_checks(
        client.app.state.session_factory, tmp_path, IMPORTED_APP, None)]
    assert not [i for i in items if i["code"] == "import_manifest"], items


def test_stop_paths_do_not_revalidate():
    """安全性质：清单坏了必须还能停栈。

    直接读源码断言——`stop_dev` / `prod_stop` 的函数体里不许出现 manifest_problems。
    用行为测这条要起真栈再改坏清单，代价大而脆弱；而这条约束的内容本身就是
    「某段代码不在某个函数里」，源码断言是它的自然表达形式。
    """
    src = Path(engine.__file__).read_text(encoding="utf-8")
    stop_body = src[src.index("async def stop_dev"):src.index("async def restart_dev")]
    assert "manifest_problems" not in stop_body

    psrc = Path(prod.__file__).read_text(encoding="utf-8")
    pstop = psrc[psrc.index("async def prod_stop"):psrc.index("async def prod_restart")]
    assert "manifest_problems" not in pstop
    # 对照半边：启动与发布两处确实调了，否则上面的「没有」只是因为整块都没做
    assert "manifest_problems" in src[src.index("async def start_dev"):src.index("async def stop_dev")]
    assert "manifest_problems" in psrc
