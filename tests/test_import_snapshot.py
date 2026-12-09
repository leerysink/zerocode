# tests/test_import_snapshot.py
"""票 006b（方案 C）：导入应用的破坏性闸门两端改为「活库结构 dump」。

为什么不生成 `schema/schema.sql`：`sqlrunner/run.sh` 先全量 fold 结构、再跑数据轨，而当年
票 006a 落进数据轨的那份原样 SQL 带的是不带 `IF NOT EXISTS` 的 `CREATE TABLE foo`；
两边并存时 scratch 校验必然在它那句上撞表——**红的原因是我们自己生成的文件，
不是用户写错的任何一行**。（那份基线已由 ADR-0083 撤掉，撞表的具体场景不再成立，
但「结构真相不落脚本文件」的结论留着。）所以本版结构从库里取（ADR-0082 同一判断：外部项目的
权威结构在库里，`db_schema` 读它也永不过期）。

两个必须守住的性质：比对两端**同源**（都是 dump），以及 dev 还没起过预览时
不能把「结构为空」读成「所有表都被删了」。
"""
import json
from pathlib import Path

import pytest

from app.deploy import prod

PREV_DUMP = "CREATE TABLE public.note (\n    id integer NOT NULL,\n    body text\n);\n"
CUR_DUMP = "CREATE TABLE public.other (\n    id integer\n);\n"

IMPORTED = {"id": 1, "slug": "g1", "name": "外部", "stack": "imported", "scale": "imported",
            "prod_port": 8210, "dev_port": 8211, "current_version": "b1"}
V1 = {**IMPORTED, "id": 2, "slug": "g2", "stack": "vue3-fastapi", "scale": "small"}

# 一份**完整合法**的清单。preflight 现在会重判清单（票 007 收尾 / US-06），
# 只带 schema+slug 的残缺夹具会被 `import_manifest` 阻断——那条阻断是对的，
# 本文件这两条用例要验的是破坏性闸门，所以夹具必须干净，否则测的是别的东西。
VALID_MANIFEST = {"schema": "zc-app/2", "slug": "g1", "name": "外部", "stack": "imported",
                  "ports": {"prod": 8210, "dev": 8211},
                  "services": [{"name": "web", "context": "web", "expose": True,
                                "dev_mode": "build", "health": ["/"]}],
                  "infra": []}


def archive(root: Path, version: str, body: str):
    d = root / "releases" / version
    d.mkdir(parents=True, exist_ok=True)
    (d / "schema.sql").write_text(body, encoding="utf-8", newline="")


def _stub_creds(monkeypatch):
    async def cred(sf, slug, env):
        return {"db": f"{slug}_dev", "user": f"{slug}_dev", "password": "p"}
    monkeypatch.setattr(prod, "read_cred", cred)


# ---- 取结构 ----

def write(root: Path, meta: dict):
    (root / "app.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


async def _parity_on(client):
    """临时关掉结构等价校验：本文件测的是破坏性闸门，不想被一次真 scratch 校验拖进来。"""
    from sqlalchemy import text
    async with client.app.state.session_factory() as s:
        await s.execute(text(
            "INSERT INTO app_config (key, value) VALUES ('deploy.skip_schema_parity','true') "
            "ON CONFLICT (owner_user_id, key) DO UPDATE SET value='true'"))
        await s.commit()


async def _parity_off(client):
    """必须还原：`deploy.skip_schema_parity` 不在 conftest 的种子名单里，
    插了不删就会泄漏给同一会话后续所有用例——包括 v1 验等价校验该拦下的那几条。"""
    from sqlalchemy import text
    async with client.app.state.session_factory() as s:
        await s.execute(text(
            "DELETE FROM app_config WHERE key = 'deploy.skip_schema_parity' "
            "AND owner_user_id IS NULL"))
        await s.commit()


async def test_snapshot_dumps_dev_not_prod(monkeypatch):
    """取的是 dev：dev 才是 AI 改过、即将发布的那份结构。"""
    seen = {}

    async def dump(cred, container="zerocode-pg16"):
        seen["called"] = True
        return CUR_DUMP
    _stub_creds(monkeypatch)
    monkeypatch.setattr(prod, "dump_schema", dump)
    assert await prod.structure_snapshot(None, IMPORTED) == CUR_DUMP
    assert seen.get("called") is True


async def test_snapshot_none_without_cred(monkeypatch):
    async def none(sf, slug, env):
        return None
    monkeypatch.setattr(prod, "read_cred", none)
    assert await prod.structure_snapshot(None, IMPORTED) is None


async def test_snapshot_degrades_when_dump_fails(monkeypatch):
    """取不到结构 = 无从比较，不当成「结构被清空」，也不掀掉整次发布。"""
    async def boom(cred, container="zerocode-pg16"):
        raise RuntimeError("pg_dump 失败")
    _stub_creds(monkeypatch)
    monkeypatch.setattr(prod, "dump_schema", boom)
    assert await prod.structure_snapshot(None, IMPORTED) is None


# ---- 比对 ----

async def test_dropped_table_is_detected(tmp_path, monkeypatch):
    archive(tmp_path, "b1", PREV_DUMP)
    async def snap(sf, app):
        return CUR_DUMP
    monkeypatch.setattr(prod, "structure_snapshot", snap)
    d = await prod.compute_schema_diff_for(None, tmp_path, IMPORTED, "b1")
    assert "note" in d["dropped_tables"]
    assert prod.destructive_message(d)


async def test_added_column_is_not_destructive(tmp_path, monkeypatch):
    """加列放行：拦加列会把闸门用成绊马索，两步走规则只管删/改名/收窄。"""
    archive(tmp_path, "b1", PREV_DUMP)
    async def snap(sf, app):
        return PREV_DUMP
    monkeypatch.setattr(prod, "structure_snapshot", snap)
    d = await prod.compute_schema_diff_for(None, tmp_path, IMPORTED, "b1")
    assert not prod.destructive_changes(d)


async def test_empty_dev_structure_skips_instead_of_false_blocking(tmp_path, monkeypatch):
    """假红灯防护：dev 没起过预览时结构为空，不能读成「所有表都被删了」。"""
    archive(tmp_path, "b1", PREV_DUMP)
    async def snap(sf, app):
        return ""
    monkeypatch.setattr(prod, "structure_snapshot", snap)
    assert await prod.compute_schema_diff_for(None, tmp_path, IMPORTED, "b1") is None


async def test_no_previous_archive_skips(tmp_path, monkeypatch):
    async def snap(sf, app):
        return CUR_DUMP
    monkeypatch.setattr(prod, "structure_snapshot", snap)
    assert await prod.compute_schema_diff_for(None, tmp_path, IMPORTED, None) is None
    assert await prod.compute_schema_diff_for(None, tmp_path, IMPORTED, "b_missing") is None


async def test_v1_still_diffs_from_the_file_and_never_dumps(tmp_path, monkeypatch):
    """反向半边：v1 继续读 schema/schema.sql；碰到它就说明分派写反了。"""
    async def never(sf, app):
        raise AssertionError("v1 不该去 dump 活库")
    monkeypatch.setattr(prod, "structure_snapshot", never)
    (tmp_path / "schema").mkdir()
    (tmp_path / "schema" / "schema.sql").write_text(CUR_DUMP, encoding="utf-8")
    archive(tmp_path, "b1", PREV_DUMP)
    d = await prod.compute_schema_diff_for(None, tmp_path, V1, "b1")
    assert "note" in d["dropped_tables"]


# ---- 发布链上的两处接线 ----

async def test_preflight_blocks_an_imported_drop(tmp_path, monkeypatch, client):
    """闸门真的接在 preflight 上，而不是只写了个没人调的函数。"""
    await _parity_on(client)
    archive(tmp_path, "b1", PREV_DUMP)
    write(tmp_path, VALID_MANIFEST)

    async def snap(sf, app):
        return CUR_DUMP
    monkeypatch.setattr(prod, "structure_snapshot", snap)
    try:
        items = [i async for i in prod.preflight_checks(
            client.app.state.session_factory, tmp_path, IMPORTED, "b1")]
    finally:
        await _parity_off(client)
    blocks = [i for i in items if i["kind"] == "block"]
    assert any(i["code"] == "schema_destructive" for i in blocks), items
    # 只剩破坏性那一条：清单本身必须是干净的，否则这条断言会被别的阻断顺带满足
    assert {i["code"] for i in blocks} == {"schema_destructive"}, items


async def test_preflight_passes_a_clean_imported_publish(tmp_path, monkeypatch, client):
    await _parity_on(client)
    archive(tmp_path, "b1", PREV_DUMP)
    write(tmp_path, VALID_MANIFEST)

    async def snap(sf, app):
        return PREV_DUMP
    monkeypatch.setattr(prod, "structure_snapshot", snap)
    try:
        items = [i async for i in prod.preflight_checks(
            client.app.state.session_factory, tmp_path, IMPORTED, "b1")]
    finally:
        await _parity_off(client)
    assert not [i for i in items if i["kind"] == "block"], items
    assert any(i["code"] == "destructive_ok" for i in items), items
