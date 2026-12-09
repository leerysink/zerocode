# tests/test_import_gates.py
"""导入应用的发布闸门语义（票 007 / ADR-0079、ADR-0077）。

最要紧的一条是**平台不改导入项目的文件**。原先那三处存量回填只靠「形状不认识所以放过」，
而外部项目里 `FROM nginx` 的 Dockerfile、逐字命中 `"build": "vue-tsc -b && vite build"`
的 package.json 都很常见——形状一撞上，平台就在别人的工程里动刀。
所以断言必须用**故意撞形状**的样本，否则它测的是「模板恰好没匹配上」。
"""
import hashlib
import json
from pathlib import Path

import pytest

from app.deploy import prod

NGINX_DOCKERFILE = "FROM nginx:alpine\nCOPY dist /usr/share/nginx/html\n"
# 逐字命中 ensure_prod_build_script 的替换源（_LEGACY_TYPECHECK_BUILD）
TSC_PKG = '{"name":"ui","scripts":{"build": "vue-tsc -b && vite build"}}\n'
PIP_DOCKERFILE = "FROM python:3.12-slim\nRUN pip install -r requirements.txt\n"

IMPORTED_APP = {"id": 1, "slug": "g1", "name": "外部", "stack": "imported",
                "scale": "imported", "prod_port": 8210, "dev_port": 8211,
                "current_version": None}
V1_APP = {**IMPORTED_APP, "id": 2, "slug": "g2", "stack": "vue3-fastapi", "scale": "small"}


def hostile_tree(root: Path):
    """构造一棵「三处回填的形状全都撞上」的前端。"""
    fe = root / "frontend"
    fe.mkdir(parents=True)
    (fe / "Dockerfile").write_text(NGINX_DOCKERFILE, encoding="utf-8", newline="")
    (fe / "package.json").write_text(TSC_PKG, encoding="utf-8", newline="")
    be = root / "backend"
    be.mkdir(parents=True)
    (be / "Dockerfile").write_text(PIP_DOCKERFILE, encoding="utf-8", newline="")
    (root / "app.json").write_text(json.dumps({"schema": "zc-app/2", "slug": root.name}),
                                   encoding="utf-8")


def fingerprint(root: Path):
    """工作区里项目自己文件的指纹（排除平台 owns 的目录）。"""
    skip = {"deploy", "releases", ".git", "node_modules"}
    out = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if rel.parts[0] in skip:
            continue
        out[rel.as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


@pytest.fixture
async def quiet_config(client):
    """关掉结构等价校验，**用完删掉**：本文件测的是「改不改文件」，不想拖进一次真 docker 校验。

    走的是生产同一个配置键（deploy.skip_schema_parity），不是给测试开后门——
    等价校验自己的语义在票 007 的第二组用例里单独验。
    必须还原：这个键不在 conftest 的种子名单里，泄漏给后续用例就会把 v1 的
    「等价校验该拦下漂移」断言静默变成「闸门被关」。
    """
    from sqlalchemy import text
    sf = client.app.state.session_factory
    async with sf() as s:
        await s.execute(text(
            "INSERT INTO app_config (key, value) VALUES ('deploy.skip_schema_parity', 'true') "
            "ON CONFLICT (owner_user_id, key) DO UPDATE SET value='true'"))
        await s.commit()
    yield
    async with sf() as s:
        await s.execute(text(
            "DELETE FROM app_config WHERE key = 'deploy.skip_schema_parity' "
            "AND owner_user_id IS NULL"))
        await s.commit()


async def _items(sf, root, app):
    return [i async for i in prod.preflight_checks(sf, root, app, None)]


async def test_imported_project_files_are_never_touched(client, tmp_path, quiet_config):
    """红线：撞Shapes 也不改。这是 ADR-0079 唯一的可执行形式。"""
    root = tmp_path / "g1"
    root.mkdir()
    hostile_tree(root)
    before = fingerprint(root)

    items = await _items(client.app.state.session_factory, root, IMPORTED_APP)
    assert [i for i in items if i["kind"] == "fix"] == [], items
    assert fingerprint(root) == before          # 一个字节都没变
    assert not (root / "frontend" / "nginx.conf").exists()


async def test_the_same_shapes_still_get_patched_for_v1_apps(client, tmp_path, quiet_config):
    """对照半边：跳过是按栈判定的，不是那三处回填失去了匹配能力。

    没有这条，把 `if stack != imported` 整块删掉也能让上一个用例变绿——
    那才是这道守卫最容易被无声拆掉的方式。
    """
    root = tmp_path / "g2"
    root.mkdir()
    hostile_tree(root)
    (root / "app.json").write_text(json.dumps({"schema": "zc-app/1", "slug": "g2",
                                               "stack": "vue3-fastapi"}), encoding="utf-8")
    items = await _items(client.app.state.session_factory, root, V1_APP)
    codes = {i["code"] for i in items if i["kind"] == "fix"}
    assert {"prod_proxy", "build_mirror", "build_script"} <= codes, items


async def test_imported_app_still_uses_the_data_track_parity(client, tmp_path):
    """数据轨判据对 imported 是「铺轨」：它确实有 sqlchange/，等价校验该跑而不是跳过。"""
    from app.deploy.scaffold import has_data_track
    assert has_data_track("imported") is True
    assert has_data_track("static") is False


async def test_sqlchange_naming_gate_accepts_a_legitimate_v_name(client, tmp_path):
    """导入应用的 sqlchange/ 由用户自己追加，命名闸不能把规范名判成违规。

    原用例钉的是平台自动落的 `_00_baseline` 文件名（票 006a）；ADR-0083 之后平台不再
    往导入应用的 sqlchange/ 里写任何东西，这条只剩「用户写的规范名要过闸」这一层意义。
    """
    d = tmp_path / "sqlchange"
    d.mkdir()
    (d / "V20261209_01_init.sql").write_text("CREATE TABLE a (i int);\n", encoding="utf-8")
    (d / "D20261209_01_种子.sql").write_text("INSERT INTO a VALUES (1);\n", encoding="utf-8")
    assert prod.scan_sqlchange(tmp_path) == []
    # 反向半边：乱名仍要被抓住，说明上一条不是因为闸门整体失效
    (d / "init.sql").write_text("SELECT 1;\n", encoding="utf-8")
    assert prod.scan_sqlchange(tmp_path) == ["init.sql"]
