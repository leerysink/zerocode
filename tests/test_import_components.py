# tests/test_import_components.py
"""外部组件（票 002 / ADR-0090）：清单 `comps` 模型与校验判据（纯函数接缝）。"""
import pytest

from app.deploy import components
from app.deploy.manifest import manifest_from_v2, validate

WEB = {"name": "web", "context": "app", "expose": True, "container_port": 8000,
       "dev_mode": "build", "health": ["/"], "env": {}}

RABBIT_DEV = {"engine": "rabbitmq", "host": "10.0.0.5", "port": 5672, "user": "app",
              "vhost": "/dev", "container_host": "host.docker.internal"}
RABBIT_PROD = {"engine": "rabbitmq", "host": "10.0.1.5", "port": 5672, "user": "app",
               "vhost": "/prod", "container_host": "host.docker.internal"}


def _manifest(comps=None, *, services=None, infra=None):
    meta = {"schema": "zc-app/2", "name": "外部组件", "slug": "extcomp", "stack": "imported",
            "ports": {"prod": 8210, "dev": 8211},
            "services": services if services is not None else [dict(WEB)],
            "infra": infra or []}
    if comps is not None:
        meta["comps"] = comps
    return manifest_from_v2(meta)


def _problems(m):
    return validate(m, require_ports=False)


# ---- 模型 ----

def test_manifest_carries_comps_from_the_v2_json():
    comps = {"mq": {"dev": dict(RABBIT_DEV), "prod": dict(RABBIT_PROD)}}
    m = _manifest(comps)
    assert m.comps == comps


def test_wellformed_component_passes_validation():
    m = _manifest({"mq": {"dev": dict(RABBIT_DEV), "prod": dict(RABBIT_PROD)}})
    assert _problems(m) == []


# ---- 校验：名单 / 名称 / 缺侧 ----

def test_non_builtin_engine_with_invalid_shape_is_reported_with_the_shape_rule():
    dev = {**RABBIT_DEV, "engine": "My Engine!"}
    m = _manifest({"mq": {"dev": dev, "prod": dict(RABBIT_PROD)}})
    ps = _problems(m)
    assert any("引擎标识" in p and "My Engine!" in p for p in ps), ps


def test_component_name_must_be_valid_and_not_collide_with_existing_nodes():
    bad = _manifest({"MQ": {"dev": dict(RABBIT_DEV), "prod": dict(RABBIT_PROD)}})
    assert any("组件名非法" in p for p in _problems(bad)), _problems(bad)

    collide = _manifest({"web": {"dev": dict(RABBIT_DEV), "prod": dict(RABBIT_PROD)}})
    assert any("重名" in p for p in _problems(collide)), _problems(collide)


def test_component_requires_both_env_sides():
    m = _manifest({"mq": {"dev": dict(RABBIT_DEV)}})
    ps = _problems(m)
    assert any("prod" in p and "mq" in p for p in ps), ps


def test_component_requires_host():
    dev = {k: v for k, v in RABBIT_DEV.items() if k != "host"}
    m = _manifest({"mq": {"dev": dev, "prod": dict(RABBIT_PROD)}})
    ps = _problems(m)
    assert any("host" in p and "dev" in p for p in ps), ps


# ---- 校验：口令形态键拒绝（不回显值） ----

def test_component_connection_rejects_password_like_keys_without_echoing_values():
    dev = {**RABBIT_DEV, "amqp_url": "amqp://app:TOPSECRET@10.0.0.5/dev"}
    m = _manifest({"mq": {"dev": dev, "prod": dict(RABBIT_PROD)}})
    ps = _problems(m)
    assert any("amqp_url" in p and "凭据库" in p for p in ps), ps
    assert all("TOPSECRET" not in p for p in ps), ps


def test_component_connection_rejects_unknown_keys():
    dev = {**RABBIT_DEV, "sneaky": "x"}
    m = _manifest({"mq": {"dev": dev, "prod": dict(RABBIT_PROD)}})
    ps = _problems(m)
    assert any("sneaky" in p and "不认识" in p for p in ps), ps


def test_conn_keys_are_engine_specific():
    """vhost 只属于 rabbitmq：给 mongodb 填 vhost 就是填错栏。"""
    dev = {"engine": "mongodb", "host": "10.0.0.6", "port": 27017, "database": "dev_db",
           "vhost": "/dev"}
    prod = {"engine": "mongodb", "host": "10.0.1.6", "port": 27017, "database": "prod_db"}
    m = _manifest({"mongo": {"dev": dev, "prod": prod}})
    ps = _problems(m)
    assert any("vhost" in p for p in ps), ps


# ---- 隔离单位硬判据 ----

def test_rabbitmq_same_instance_same_vhost_is_blocked_but_different_vhost_passes():
    same_vhost = {"dev": dict(RABBIT_DEV), "prod": {**RABBIT_DEV, "host": "10.0.0.5"}}
    ps = _problems(_manifest({"mq": {"dev": same_vhost["dev"], "prod": same_vhost["prod"]}}))
    assert any("vhost" in p and "mq" in p for p in ps), ps

    # 同实例、不同 vhost 合法（这是隔离的正解）
    diff_vhost = {"dev": dict(RABBIT_DEV), "prod": {**RABBIT_DEV, "host": "10.0.0.5"}}
    diff_vhost["prod"]["vhost"] = "/prod"
    assert _problems(_manifest({"mq": diff_vhost})) == []


def test_rabbitmq_instance_comparison_normalizes_host_case_and_trailing_dot_and_default_port():
    dev = {**RABBIT_DEV, "host": "MQ.Internal.", "port": 5672}
    prod = {**RABBIT_DEV, "host": "mq.internal", "port": None}   # 缺省按引擎补 5672
    prod.pop("vhost")
    dev["vhost"] = "/"
    ps = _problems(_manifest({"mq": {"dev": dev, "prod": prod}}))
    assert any("vhost" in p for p in ps), ps


def test_kafka_has_no_isolation_unit_so_same_broker_is_blocked():
    dev = {"engine": "kafka", "host": "10.0.0.7", "port": 9092}
    prod = {"engine": "kafka", "host": "10.0.0.7", "port": 9092}
    ps = _problems(_manifest({"bus": {"dev": dev, "prod": prod}}))
    assert any("kafka" in p.lower() and "bus" in p for p in ps), ps

    ok = _manifest({"bus": {"dev": dev, "prod": {**prod, "host": "10.0.1.7"}}})
    assert _problems(ok) == []


def test_mongodb_is_blocked_on_same_instance_same_database():
    dev = {"engine": "mongodb", "host": "10.0.0.8", "port": 27017, "database": "orders_dev"}
    prod = {"engine": "mongodb", "host": "10.0.0.8", "port": 27017, "database": "orders_dev"}
    ps = _problems(_manifest({"mongo": {"dev": dev, "prod": prod}}))
    assert any("database" in p and "mongo" in p for p in ps), ps

    ok = _manifest({"mongo": {"dev": dev, "prod": {**prod, "database": "orders_prod"}}})
    assert _problems(ok) == []


def test_elasticsearch_same_instance_is_warning_only_never_blocks():
    dev = {"engine": "elasticsearch", "host": "10.0.0.9", "port": 9200}
    prod = {"engine": "elasticsearch", "host": "10.0.0.9", "port": 9200}
    comps = {"search": {"dev": dev, "prod": prod}}
    assert _problems(_manifest(comps)) == []          # 截不住就不假装拦
    warns = components.component_warnings(comps)
    assert any("search" in w and "Elasticsearch" in w for w in warns), warns


def test_dev_and_prod_engine_must_match():
    dev = dict(RABBIT_DEV)
    prod = {"engine": "kafka", "host": "10.0.1.7", "port": 9092}
    ps = _problems(_manifest({"mq": {"dev": dev, "prod": prod}}))
    assert any("引擎不一致" in p for p in ps), ps


def test_component_placeholder_tokens_must_be_unique_and_not_steal_db():
    db_named = _manifest({"db": {"dev": dict(RABBIT_DEV), "prod": dict(RABBIT_PROD)}})
    assert any("ZC_DB" in p for p in _problems(db_named)), _problems(db_named)

    dup = _manifest({"my-mq": {"dev": dict(RABBIT_DEV), "prod": dict(RABBIT_PROD)},
                     "my_mq": {"dev": dict(RABBIT_DEV), "prod": dict(RABBIT_PROD)}})
    assert any("同名" in p for p in _problems(dup)), _problems(dup)


# ---- 自定义组件引擎（spec 2026-12-18 / ADR-0092）：形状合法即放行 ----

CUSTOM_DEV = {"engine": "ollama", "host": "10.0.0.11", "port": 11434, "user": "app",
              "container_host": "host.docker.internal"}
CUSTOM_PROD = {"engine": "ollama", "host": "10.0.1.11", "port": 11434, "user": "app",
               "container_host": "host.docker.internal"}


def test_custom_engine_outside_the_built_in_list_is_accepted():
    for engine in ("redis", "ollama", "rocketmq", "a-b_c"):
        comps = {"cache": {"dev": {**CUSTOM_DEV, "engine": engine},
                           "prod": {**CUSTOM_PROD, "engine": engine}}}
        assert _problems(_manifest(comps)) == [], engine


def test_builtin_engine_names_keep_the_full_builtin_rules():
    """内置名照内置处理：填 rabbitmq 就是 rabbitmq，vhost 隔离硬判据照走。"""
    comps = {"mq": {"dev": dict(RABBIT_DEV),
                    "prod": {**RABBIT_DEV, "host": "10.0.0.5"}}}
    ps = _problems(_manifest(comps))
    assert any("vhost" in p for p in ps), ps


def test_custom_engine_identifier_shape_is_validated():
    for engine in ("", "Ollama", "9ball", "a b", "a" * 33, "ollama!"):
        comps = {"cache": {"dev": {**CUSTOM_DEV, "engine": engine},
                           "prod": dict(CUSTOM_PROD)}}
        ps = _problems(_manifest(comps))
        assert any("引擎标识" in p for p in ps), (engine, ps)


def test_custom_engine_requires_port_on_both_sides():
    dev = {k: v for k, v in CUSTOM_DEV.items() if k != "port"}
    ps = _problems(_manifest({"cache": {"dev": dev, "prod": dict(CUSTOM_PROD)}}))
    assert any("端口" in p and "dev" in p for p in ps), ps

    prod = {k: v for k, v in CUSTOM_PROD.items() if k != "port"}
    ps = _problems(_manifest({"cache": {"dev": dict(CUSTOM_DEV), "prod": prod}}))
    assert any("端口" in p and "prod" in p for p in ps), ps


def test_custom_engine_dev_and_prod_identifiers_must_match():
    comps = {"cache": {"dev": dict(CUSTOM_DEV),
                       "prod": {**CUSTOM_PROD, "engine": "redis"}}}
    ps = _problems(_manifest(comps))
    assert any("引擎不一致" in p for p in ps), ps


def test_custom_engine_same_instance_is_warning_only_never_blocks():
    comps = {"cache": {"dev": dict(CUSTOM_DEV),
                       "prod": {**CUSTOM_PROD, "host": "10.0.0.11"}}}
    assert _problems(_manifest(comps)) == []          # 判不了就不假装拦
    warns = components.component_warnings(comps)
    assert any("cache" in w and "ollama" in w for w in warns), warns
    assert components.component_warnings(
        {"cache": {"dev": dict(CUSTOM_DEV), "prod": dict(CUSTOM_PROD)}}) == []


def test_builtin_isolation_fields_are_not_legal_keys_for_custom_engines():
    dev = {**CUSTOM_DEV, "vhost": "/dev"}
    comps = {"cache": {"dev": dev, "prod": dict(CUSTOM_PROD)}}
    ps = _problems(_manifest(comps))
    assert any("vhost" in p and "不认识" in p for p in ps), ps


def test_custom_engine_connection_rejects_password_like_keys_without_echoing_values():
    dev = {**CUSTOM_DEV, "access_token": "SK-TOPSECRET"}
    comps = {"cache": {"dev": dev, "prod": dict(CUSTOM_PROD)}}
    ps = _problems(_manifest(comps))
    assert any("access_token" in p and "凭据库" in p for p in ps), ps
    assert all("SK-TOPSECRET" not in p for p in ps), ps
