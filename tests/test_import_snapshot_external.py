# tests/test_import_snapshot_external.py
"""外部实例的结构快照（票 010-D）。

两件事必须同时成立，而它们容易被一起写坏：

1. **取结构要能从平台容器之外打出去**：`dump_schema` 今天写死 `docker exec zerocode-pg16`，
   那条路只能取平台自己的库。外部实例要用一次性容器 `pg_dump -h/-p` 打出去。
2. **五栈与托管档那条路一字不变**：它们的凭据里没有 host，走的仍是 exec 进平台容器。

顺带钉住 ADR-0083 决策 6 的降级：外部应用的 dev 漂移**只告警不阻断**——dev 是客户自己的库，
漂移是他们的既有属性，拦下来会变成用户无法通过我们修好的红灯。
"""
import pytest

from app.deploy import externaldb, prod, schemacheck

EXT_CRED = {"db": "cust_dev", "user": "cust_ro", "password": "pw", "host": "10.0.0.5",
            "port": 5433, "engine": "postgres", "container_host": "host.docker.internal",
            "container_port": 5433}
MANAGED_CRED = {"db": "order_dev", "user": "order_dev", "password": "pw"}


class DockerSpy:
    def __init__(self, code=0, out="CREATE TABLE public.note (id int);\n"):
        self.calls = []
        self.code, self.out = code, out

    async def __call__(self, *args):
        self.calls.append([str(a) for a in args])
        return self.code, self.out


@pytest.fixture
def spy(monkeypatch):
    s = DockerSpy()
    monkeypatch.setattr(schemacheck, "_docker", s)
    return s


# ---- 登记的凭据带上两个视角 ----

def test_registered_cred_carries_both_views():
    cred = externaldb.cred_from_raw({"host": "10.0.0.5", "port": 5433, "database": "d",
                                     "user": "u", "engine": "postgres",
                                     "container_host": "host.docker.internal"}, "pw", "dev")
    assert cred["host"] == "10.0.0.5" and cred["container_host"] == "host.docker.internal"
    assert cred["container_port"] == 5433


# ---- dump 的目标分派 ----

async def test_external_dump_runs_a_one_shot_container_with_host_and_port(spy):
    out = await schemacheck.dump_schema(EXT_CRED)
    assert "note" in out
    args = spy.calls[0]
    assert args[0] == "run" and "--rm" in args and "zcnet" in args
    assert args[args.index("--entrypoint") + 1] == "pg_dump", args
    joined = " ".join(args)
    assert "-h host.docker.internal" in joined, joined      # 从容器里打出去，用容器视角
    assert "-p 5433" in joined, joined
    assert "--schema-only" in joined and "--no-owner" in joined
    assert "exec" not in args


async def test_managed_dump_still_execs_into_the_platform_container(spy):
    """反向半边：存量那条一字不变（它取的是平台实例上的应用库）。"""
    await schemacheck.dump_schema(MANAGED_CRED)
    args = spy.calls[0]
    assert args[0] == "exec" and "zerocode-pg16" in args, args
    assert "-h" not in args, args


async def test_dump_failure_still_raises(spy):
    spy.code, spy.out = 1, "pg_dump: error: connection failed"
    with pytest.raises(RuntimeError):
        await schemacheck.dump_schema(EXT_CRED)


async def test_password_only_travels_as_an_env_pair(spy):
    """口令只能以 `-e PGPASSWORD=...` 走：argv 里的其它位置会出现在 `docker inspect` 与进程表里。

    （env 本身在 inspect 里也可见——这与 `sqlrun.run_sqlchange` 传 TARGET_PASSWORD 同一条既有
    暴露面，一次性容器 `--rm` 比 exec 进常驻平台容器活得更短。要收紧就得换成挂载 pgpass，
    那是另一件事，不在本票偷偷改口径。）
    """
    await schemacheck.dump_schema(EXT_CRED)
    args = spy.calls[0]
    assert "-e" in args and args[args.index("-e") + 1] == "PGPASSWORD=pw", args
    others = [a for i, a in enumerate(args) if not (i and args[i - 1] == "-e")]
    assert not any("pw" in str(a) for a in others), others


# ---- 破坏性闸门与漂移告警 ----

async def test_structure_snapshot_for_external_uses_the_registered_target(monkeypatch):
    seen = {}

    async def fake_dump(cred, **kw):
        seen.update(cred)
        return "CREATE TABLE public.note (id int);\n"
    async def fake_read(sf, slug, env):
        return dict(EXT_CRED)
    monkeypatch.setattr(prod, "dump_schema", fake_dump)
    monkeypatch.setattr(prod, "read_cred", fake_read)
    body = await prod.structure_snapshot(None, {"slug": "x", "stack": "imported"})
    assert "note" in body and seen["container_host"] == "host.docker.internal", seen


def test_drift_message_is_a_warning_not_a_block():
    """ADR-0083 决策 6：漂移要看得见，但不许拦住一次客户本来就没对齐的发布。"""
    drift = {"only_in_dev": ["public.extra"], "only_in_prod": []}
    msg = prod.drift_note_message(drift)
    assert msg and msg.startswith("⚠"), msg
    assert "extra" in msg
    assert prod.drift_is_blocking(drift) is False


def test_no_drift_produces_no_note():
    assert prod.drift_note_message({"only_in_dev": [], "only_in_prod": []}) is None


# ==================== 发布链上的两条：漂移只告警、删表仍拦 ====================

IMPORTED = {"id": 1, "slug": "extd", "name": "外部", "stack": "imported", "scale": "imported",
            "prod_port": 8210, "dev_port": 8211, "current_version": "b1"}


def _write_manifest(root, db_mode="external"):
    import json
    (root / "app.json").write_text(json.dumps({
        "schema": "zc-app/2", "slug": "extd", "name": "外部", "stack": "imported",
        "db_mode": db_mode, "ports": {"prod": 8210, "dev": 8211},
        "services": [{"name": "web", "context": "app", "expose": True, "dev_mode": "build",
                      "health": ["/"]}], "infra": [],
        "dbs": {"dev": {"host": "10.0.0.5", "port": 5433, "database": "cust_dev",
                        "user": "cust_ro", "engine": "postgres",
                        "container_host": "host.docker.internal"},
                "prod": {"host": "10.0.0.9", "port": 5433, "database": "cust_prod",
                         "user": "cust_rw", "engine": "postgres",
                         "container_host": "host.docker.internal"}}},
        ensure_ascii=False), encoding="utf-8")


async def test_preflight_warns_on_drift_without_blocking(client, tmp_path, monkeypatch):
    """验收点：dev 手工加一列 → 只告警不阻断（ADR-0083 决策 6）。"""
    from app.deploy import prod
    _write_manifest(tmp_path)
    sf = client.app.state.session_factory
    monkeypatch.setattr(prod, "external_drift", lambda sf_, app_, root_: _ret(
        {"only_in_dev": ["public.extra_col"], "only_in_prod": []}))
    monkeypatch.setattr(prod, "compute_schema_diff_for",
                        lambda sf_, root_, app_, prev: _ret(None))
    items = [i async for i in prod.preflight_checks(sf, tmp_path, IMPORTED, "b1")]
    drift = [i for i in items if i["code"] == "schema_drift"]
    assert len(drift) == 1, items
    assert drift[0]["kind"] == "note" and drift[0]["message"].startswith("⚠"), drift[0]
    assert "extra_col" in drift[0]["message"]
    assert not [i for i in items if i["kind"] == "block"], items      # 不阻断


async def test_preflight_still_blocks_an_external_drop(client, tmp_path, monkeypatch):
    """验收点：外部 PG 应用删表 → 破坏性闸门仍拦（006b 的成果靠泛化保住）。"""
    from app.deploy import prod
    _write_manifest(tmp_path)
    sf = client.app.state.session_factory
    monkeypatch.setattr(prod, "external_drift", lambda sf_, app_, root_: _ret(
        {"only_in_dev": [], "only_in_prod": []}))
    monkeypatch.setattr(prod, "compute_schema_diff_for", lambda sf_, root_, app_, prev: _ret(
        {"dropped_tables": ["note"], "dropped_columns": {}, "type_changed": {},
         "added_tables": [], "added_columns": {}}))
    items = [i async for i in prod.preflight_checks(sf, tmp_path, IMPORTED, "b1")]
    blocks = [i for i in items if i["kind"] == "block"]
    assert {i["code"] for i in blocks} == {"schema_destructive"}, items


async def _ret(v):
    return v
