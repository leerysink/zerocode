# tests/test_import_external_stack.py
"""外部直连应用在预览/发布链上的取数与迁移分派（票 010-B / ADR-0083、ADR-0084）。

创建做对了不代表起栈时不会偷偷建库。这条切片钉的是三个「顺手就写错」的点：

- `start_dev` 的惰性供给：凭据缺位时它今天会**现场建一个平台库**——对直连应用那是凭空造一个
  同名空库，然后应用连的是客户库，迁移写的是平台库，两边都不报错。
- 发布第 3 步 `provision_env(prod)`：同理，平台不该为客户库建任何东西。
- 迁移容器：`sqlrunner/run.sh` 的 `TARGET_HOST` 缺省是 `zerocode-pg16`（接线在票 010-C），
  所以本版对外部直连**不跑**迁移，且必须把这句话说出来，不能静默跳过。
"""
import json


import pytest

from app.deploy import engine, externaldb, prod, provision
from app.deploy.errors import DeployError
from app.deploy.manifest import IMPORTED_STACK, SCHEMA_V2, manifest_from_v2

EXT_MANIFEST = {"schema": SCHEMA_V2, "name": "外部", "slug": "extstack",
                "stack": IMPORTED_STACK, "ports": {"prod": 8210, "dev": 8211},
                "db_mode": "external",
                "dbs": {"dev": {"host": "10.0.0.5", "port": 5433, "database": "cust_dev",
                                "user": "cust_ro", "engine": "postgres",
                                "container_host": "host.docker.internal"},
                        "prod": {"host": "10.0.0.9", "port": 5433, "database": "cust_prod",
                                 "user": "cust_rw", "engine": "postgres",
                                 "container_host": "192.168.65.254"}},
                "services": [{"name": "web", "context": "app", "expose": True,
                              "dev_mode": "build", "container_port": 8000, "health": ["/"],
                              "env": {}}],
                "infra": []}


@pytest.fixture
def ext_root(tmp_path):
    root = tmp_path / "extstack"
    root.mkdir()
    (root / "app.json").write_text(json.dumps(EXT_MANIFEST, ensure_ascii=False), encoding="utf-8")
    return root


@pytest.fixture
def v1_root(tmp_path):
    root = tmp_path / "mine"
    root.mkdir()
    (root / "app.json").write_text(json.dumps(
        {"schema": "zc-app/1", "slug": "mine", "stack": "vue3-fastapi"}, ensure_ascii=False),
        encoding="utf-8")
    return root


ROW = {"id": 9, "slug": "extstack", "name": "外部", "stack": IMPORTED_STACK,
       "scale": IMPORTED_STACK, "prod_port": 8210, "dev_port": 8211,
       "ports": {"prod": 8210, "dev": 8211}}

# ---- 判据单点 ----

def test_is_external_reads_both_manifest_and_row_shapes():
    assert externaldb.is_external(manifest_from_v2(EXT_MANIFEST)) is True
    assert externaldb.is_external({"db_mode": "external"}) is True
    assert externaldb.is_external({"db_mode": None}) is False
    assert externaldb.is_external(ROW) is False          # 行字典没有这个字段
    assert externaldb.is_external(None) is False


def test_migration_plan_refuses_the_platform_runner_for_external():
    """跑 = 往平台的同名空库里写迁移，而应用连的是客户库——绿色空跑比红更难查。"""
    run, note = externaldb.data_track_plan(stack_tracked=True, external=True)
    assert run is False and note and "外部" in note


def test_migration_plan_keeps_existing_words_for_the_other_two_shapes():
    """反向半边：托管档与不铺轨的栈那句话一个字都不许改（旧测试与发布日志按它断言）。"""
    run, note = externaldb.data_track_plan(stack_tracked=True, external=False)
    assert run is True and note == ""
    run2, note2 = externaldb.data_track_plan(stack_tracked=False, external=False)
    assert run2 is False and "不铺数据轨" in note2


# ---- 预览：凭据缺位时不许现场建库 ----

async def test_dev_cred_guard_refuses_to_provision_for_external(ext_root, monkeypatch):
    async def never(*a, **kw):
        raise AssertionError("外部直连不许 provision 一个平台库")
    monkeypatch.setattr(engine, "provision_env", never)   # engine 是 from-import 进来的，桩要挂在它自己的名字上
    with pytest.raises(DeployError) as ei:
        await engine._ensure_dev_cred(None, 9, {"slug": "extstack", "stack": IMPORTED_STACK},
                                      ext_root, None, 0.0)
    assert "登记" in str(ei.value)


async def test_dev_cred_guard_still_provisions_for_managed_apps(tmp_path, monkeypatch):
    """反向半边：托管档的惰性供给是 ADR-0015 的正解，不许被这条闸门一起关掉。"""
    root = tmp_path / "managed"
    root.mkdir()
    (root / "app.json").write_text(json.dumps({**EXT_MANIFEST, "db_mode": None, "dbs": {}},
                                              ensure_ascii=False), encoding="utf-8")
    called = []

    async def fake(sf, slug, env):
        called.append(env)
        return {"db": f"{slug}_{env}", "user": "u", "password": "p"}
    monkeypatch.setattr(engine, "provision_env", fake)
    cred = await engine._ensure_dev_cred(None, 9, {"slug": "managed", "stack": IMPORTED_STACK},
                                         root, None, 0.0)
    assert called == ["dev"] and cred["password"] == "p"


# ---- 发布：第 3 步的凭据来源 ----

async def test_publish_takes_the_registered_prod_cred_without_provisioning(ext_root, monkeypatch):
    async def never(sf, slug, env):
        raise AssertionError("外部直连的 prod 库不归平台建")
    monkeypatch.setattr(prod, "provision_env", never)
    got = {"dev": {"db": "cust_dev", "user": "cust_ro", "password": "p", "host": "10.0.0.5",
                   "port": 5433},
           "prod": {"db": "cust_prod", "user": "cust_rw", "password": "p2", "host": "10.0.0.9",
                    "port": 5433}}

    async def fake_read(sf, slug, env):
        return got[env]
    monkeypatch.setattr(prod, "read_cred", fake_read)
    cred, external = await prod.prod_cred_source(None, ROW, ext_root, "extstack")
    assert external is True and cred["db"] == "cust_prod"


async def test_publish_still_provisions_prod_for_managed_apps(v1_root, monkeypatch):
    called = []

    async def fake(sf, slug, env):
        called.append(env)
        return {"db": f"{slug}_{env}", "user": "u", "password": "p"}
    monkeypatch.setattr(prod, "provision_env", fake)
    cred, external = await prod.prod_cred_source(None, {"slug": "mine", "stack": "vue3-fastapi"},
                                                 v1_root, "mine")
    assert called == ["prod"] and external is False


async def test_publish_refuses_an_external_app_without_a_prod_registration(ext_root, monkeypatch):
    async def fake_read(sf, slug, env):
        return None
    monkeypatch.setattr(prod, "read_cred", fake_read)
    with pytest.raises(DeployError) as ei:
        await prod.prod_cred_source(None, ROW, ext_root, "extstack")
    assert "prod" in str(ei.value)


