# tests/test_import_dependencies.py
"""服务间依赖顺序（票 014）。

Spring Cloud 那类工程的第一号可复现症状：注册中心还没起来，业务服务就抢跑，
于是它注册失败、网关路由是空的、页面 502——而每个容器单独看都是「起来了」的。
所以这里要钉的不是「字段能透传」，而是**校验拦住乱指 + 渲染真的写出 depends_on**。

condition 一律 `service_started`（迁移闸门除外）：平台不知道别人家的服务
什么时候算「就绪」，谎报 `service_healthy` 会让整栈卡在等一个没声明过的健康检查上。
"""
import pytest
import yaml

from app.deploy import compose
from app.deploy.errors import DeployError
from app.deploy.manifest import SCHEMA_V2, manifest_from_v2, validate

BASE = {"schema": SCHEMA_V2, "name": "云", "slug": "cloud", "stack": "imported",
        "ports": {"prod": 8210, "dev": 8211}, "db_mode": None}


def m(**over):
    return manifest_from_v2({**BASE, **over})


SERVICES = [
    {"name": "gateway", "context": "gateway", "expose": True, "runtime": "jvm",
     "container_port": 8080, "dev_mode": "build", "health": ["/actuator/health"],
     "depends_on": ["registry", "user"]},
    {"name": "user", "context": "user", "expose": False, "runtime": "jvm",
     "container_port": 8081, "dev_mode": "build",
     "env": {"NACOS_ADDR": "registry:8848"}},
]
INFRA = [{"name": "registry", "image": "nacos/nacos-server:v2.3.0", "depends_on": ["user"]}]


def test_declared_dependencies_pass_validation():
    assert validate(m(services=SERVICES, infra=INFRA)) == []


def test_unknown_dependency_is_rejected_by_name():
    """引用不存在的服务不能只是忽略：compose 会在起栈时甩一句
    "depends on undefined service"，那是英文的、发生在用户已经点了启动之后。"""
    bad = m(services=[{**SERVICES[0], "depends_on": ["ghost"]}])
    problems = validate(bad)
    assert any("ghost" in p for p in problems), problems
    assert any("可用" in p for p in problems), problems


def test_self_dependency_is_rejected():
    bad = m(services=[{**SERVICES[1], "depends_on": ["user"]}])
    assert any("不能依赖自己" in p for p in validate(bad))


def test_infra_can_depend_on_a_service_too():
    bad = m(services=SERVICES, infra=[{"name": "registry", "image": "x",
                                       "depends_on": ["nope"]}])
    assert any("nope" in p for p in validate(bad))


def test_dev_compose_renders_depends_on_with_service_started():
    doc = yaml.safe_load(compose.render_dev_compose(m(services=SERVICES, infra=INFRA)))
    deps = doc["services"]["gateway"]["depends_on"]
    assert deps["registry"]["condition"] == "service_started"
    assert deps["user"]["condition"] == "service_started"


def test_prod_compose_keeps_the_same_order():
    """顺序不能只在预览里成立：预览是并发抢起来的侥幸，发布才是稳定复现的那次。"""
    doc = yaml.safe_load(compose.render_prod_compose(m(services=SERVICES, infra=INFRA)))
    assert "registry" in doc["services"]["gateway"]["depends_on"]


def test_db_service_gets_both_the_migrate_gate_and_its_deps():
    """同一条依赖表里合并两种条件——覆盖成单一条件会让迁移闸门失效。"""
    svc = [{**SERVICES[1], "expose": True,
            "env": {"DB": "${ZC_DB_URL}", "NACOS_ADDR": "registry:8848"},
            "depends_on": ["registry"]}]
    doc = yaml.safe_load(compose.render_dev_compose(m(services=svc, infra=INFRA)))
    deps = doc["services"]["user"]["depends_on"]
    assert deps["migrate"]["condition"] == "service_completed_successfully"
    assert deps["registry"]["condition"] == "service_started"


def test_infra_depends_on_is_rendered():
    doc = yaml.safe_load(compose.render_dev_compose(m(services=SERVICES, infra=INFRA)))
    assert doc["services"]["registry"]["depends_on"] == {"user": {"condition": "service_started"}}


def test_services_without_dependencies_get_no_depends_on_key():
    """不声明就不该长出空键：compose 对空 depends_on 的容忍度随版本变，没必要赌。"""
    plain = [{"name": "web", "context": "web", "expose": True, "dev_mode": "build"}]
    doc = yaml.safe_load(compose.render_dev_compose(m(services=plain)))
    assert "depends_on" not in doc["services"]["web"]
