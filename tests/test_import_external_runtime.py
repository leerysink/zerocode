# tests/test_import_external_runtime.py
"""外部直连应用的**运行时读取侧**（票 010-B / ADR-0084 决策 1、2）。

登记做对了但运行时仍连平台实例，是最坏的一种完成：创建成功、预检全绿、`db_query` 里
却是一个空的 `<slug>_dev`，而用户自己的库里数据好好躺着——没有一个报错会指向真正的原因。
所以这里钉的是「host 从哪来」，而不是「有没有 host 字段」。
"""
import types

import yaml
from sqlalchemy.engine import make_url

from app.agent import db_tools
from app.deploy import compose_imported
from app.services import db_admin_service as dba
from app.deploy.manifest import IMPORTED_STACK, SCHEMA_V2, manifest_from_v2

EXT_DBS = {
    "dev": {"host": "10.0.0.5", "port": 5433, "database": "cust_dev", "user": "cust_ro",
            "engine": "postgres", "container_host": "host.docker.internal",
            "container_port": 5433},
    "prod": {"host": "10.0.0.9", "port": 5433, "database": "cust_prod", "user": "cust_rw",
             "engine": "postgres", "container_host": "192.168.65.254", "container_port": 5433},
}

BASE = {
    "schema": SCHEMA_V2, "name": "外部", "slug": "ext", "stack": IMPORTED_STACK,
    "ports": {"prod": 8210, "dev": 8211},
    "services": [{"name": "web", "context": "app", "expose": True, "dev_mode": "build",
                  "container_port": 8000, "health": ["/"],
                  "env": {"DB_HOST": "${ZC_DB_HOST}", "DB_URL": "${ZC_DB_URL}"}}],
    "infra": [],
}


def manifest(**over):
    return manifest_from_v2({**BASE, "db_mode": "external", "dbs": EXT_DBS, **over})


def _env_of(doc, svc="web"):
    return yaml.safe_load(doc)["services"][svc]["environment"]


# ---- compose：容器视角 ----

def test_external_service_renders_the_container_view_address():
    env = _env_of(compose_imported.render_dev(manifest()))
    assert env["DB_HOST"] == "host.docker.internal"
    # 关键的反向半边：不能再出现平台那个容器别名，否则应用连的是平台的库
    assert "zerocode-pg16" not in compose_imported.render_dev(manifest())


def test_external_prod_side_uses_the_prod_registration():
    env = _env_of(compose_imported.render_prod(manifest()))
    assert env["DB_HOST"] == "192.168.65.254"      # prod 登记的容器视角地址
    assert env["DB_URL"].endswith("/${PROD_DB}")   # 库名仍走 .env，口令不进 compose 文本


def test_platform_imported_still_renders_the_platform_alias():
    """反向半边：external 分派必须只作用于 external，托管档与五栈一个字节都不动。"""
    doc = compose_imported.render_dev(manifest(db_mode=None, dbs={}))
    assert "zerocode-pg16" in doc


def test_url_scheme_follows_the_declared_engine():
    dbs = {"dev": {**EXT_DBS["dev"], "engine": "mysql", "port": 3306, "container_port": 3306},
           "prod": {**EXT_DBS["prod"], "engine": "mysql", "port": 3306, "container_port": 3306}}
    env = _env_of(compose_imported.render_dev(manifest(dbs=dbs)))
    assert env["DB_URL"].startswith("mysql://")
    assert "postgresql" not in env["DB_URL"]


def test_container_view_falls_back_to_the_prefilled_default():
    dbs = {"dev": {k: v for k, v in EXT_DBS["dev"].items() if k != "container_host"},
           "prod": EXT_DBS["prod"]}
    env = _env_of(compose_imported.render_dev(manifest(dbs=dbs)))
    assert env["DB_HOST"] == "host.docker.internal"


def test_missing_registration_is_named_not_rendered_empty():
    """登记缺位时渲染必须响：compose 静默把变量展成空串，症状是「应用起来了但库是空的」。"""
    from app.deploy.errors import DeployError
    import pytest
    with pytest.raises(DeployError) as ei:
        compose_imported.render_dev(manifest(dbs={}))
    assert "dev" in str(ei.value)


# ---- 运行时连接串：cred 里带 host 就用它 ----

def _request_stub():
    engine = types.SimpleNamespace(url=make_url(
        "postgresql+asyncpg://zerocode:zerocode123@localhost:5433/zerocode"))
    return types.SimpleNamespace(app=types.SimpleNamespace(state=types.SimpleNamespace(
        engine=engine)))


EXT_CRED = {"db": "cust_dev", "user": "cust_ro", "password": "pw",
            "host": "10.0.0.5", "port": 5433, "engine": "postgres"}
MANAGED_CRED = {"db": "order_dev", "user": "order_dev", "password": "pw"}


def test_target_engine_url_follows_a_registered_host():
    url = dba.target_engine_url(_request_stub(), EXT_CRED)
    assert "10.0.0.5" in url and "cust_dev" in url
    assert "localhost:5433/zerocode" not in url        # 不许悄悄连回平台库


def test_target_engine_url_keeps_the_platform_instance_without_a_host():
    """反向半边：平台自建应用的凭据没有 host，仍走同实例——那条旧假设对它们是**对的**。"""
    url = dba.target_engine_url(_request_stub(), MANAGED_CRED)
    assert "localhost:5433" in url and "order_dev" in url


def test_agent_engine_url_follows_a_registered_host(monkeypatch):
    from app import config as app_config
    monkeypatch.setattr(app_config, "database_url",
                        lambda: "postgresql+asyncpg://zerocode:z@localhost:5433/zerocode")
    url = db_tools._engine_url_for(EXT_CRED)
    assert "10.0.0.5" in url and "cust_dev" in url
    assert db_tools._engine_url_for(MANAGED_CRED).count("localhost") == 1


def test_both_read_sides_share_one_rule():
    """两处派生逻辑（操作台与 Agent）必须同口径——两份各写一遍早晚漂移。"""
    url_a = dba.target_engine_url(_request_stub(), EXT_CRED)
    monkey_url = db_tools._engine_url_for(EXT_CRED)
    for u in (url_a, monkey_url):
        assert "@10.0.0.5:5433/cust_dev" in u, u


MYSQL_CRED = {"db": "cust_dev", "user": "root", "password": "pw",
              "host": "127.0.0.1", "port": 3306, "engine": "mysql"}


def test_target_engine_url_switches_driver_for_mysql():
    """MySQL 外部库不能沿用平台底座的 PG 驱动：asyncpg 握 3306 只会报
    「PostgreSQL server ... rejected SSL upgrade」。驱动与方言必须整条换掉。"""
    parsed = make_url(dba.target_engine_url(_request_stub(), MYSQL_CRED))
    assert parsed.drivername == "mysql+aiomysql"
    assert parsed.host == "127.0.0.1" and parsed.port == 3306
    assert parsed.database == "cust_dev" and parsed.username == "root"
    assert parsed.password == "pw"


def test_agent_engine_url_switches_driver_for_mysql(monkeypatch):
    from app import config as app_config
    monkeypatch.setattr(app_config, "database_url",
                        lambda: "postgresql+asyncpg://zerocode:z@localhost:5433/zerocode")
    parsed = make_url(db_tools._engine_url_for(MYSQL_CRED))
    assert parsed.drivername == "mysql+aiomysql"
    assert parsed.host == "127.0.0.1" and parsed.port == 3306
    assert "postgresql" not in parsed.drivername


def test_ledger_reader_follows_a_registered_host():
    """迁移台账 / 待办清单读的是第三处派生（`store/anchor.app_db_url`）。

    漏了它的话，外部应用的台账会去连平台上的同名库——多半不存在，于是操作台直接冒 500，
    或者更坏：给出一个空的「已执行」清单让人以为迁移跑过了。
    """
    from app.store import anchor
    url = anchor.app_db_url(EXT_CRED)
    assert "10.0.0.5" in url and "cust_dev" in url


def test_ledger_reader_keeps_the_platform_instance_for_managed_creds():
    """反向半边：商店链（安装 / 升级 / 上架锚点）用的凭据没有 host，串必须逐字不变。"""
    from app.store import anchor
    url = anchor.app_db_url(MANAGED_CRED)
    assert "localhost:5433" in url and "order_dev" in url
