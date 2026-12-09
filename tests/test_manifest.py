# tests/test_manifest.py
"""应用清单（zc-app/2）与导入应用身份（票 001）。

清单是 compose 渲染、prod_roles、健康判据、回滚与 keep-N 的共同入参。本文件只钉「清单对象本身」
与它的校验；渲染侧的逐字节兼容由 tests/test_compose_render.py 的 golden 钉住。
"""
import json

import pytest
from sqlalchemy import text

from app.deploy.errors import DeployError
from app.deploy.manifest import (IMPORTED_STACK, SCHEMA_V1, SCHEMA_V2, Manifest, as_manifest,
                                 load_manifest, manifest_from_stack, manifest_from_v2, validate)

META = {"schema": SCHEMA_V1, "name": "来料登记", "slug": "lailiao", "scale": "small",
        "stack": "vue3-fastapi", "ports": {"prod": 8210, "dev": 8211},
        "database": {"dev": {"name": "lailiao_dev", "user": "lailiao_dev"},
                     "prod": {"name": "lailiao_prod", "user": "lailiao_prod"}},
        "health": {"frontend": "/", "backend": "/api/health"}}

V2 = {"schema": SCHEMA_V2, "name": "订单中心", "slug": "order", "stack": IMPORTED_STACK,
      "ports": {"prod": 8212, "dev": 8213}, "db_mode": None,
      "services": [
          {"name": "gateway", "context": "gateway", "expose": True, "container_port": 8080,
           "health": ["/actuator/health"], "dev_mode": "build", "runtime": "jvm"},
          {"name": "order", "context": "order", "expose": False, "container_port": 8081,
           "dev_mode": "mount", "runtime": "jvm"},
      ],
      "infra": [{"name": "appredis", "image": "redis:7-alpine"}]}


def _v2(**over):
    """V2 清单的浅/深覆盖：services 与 infra 整体替换，其余键逐键覆盖。"""
    out = {**V2, **over}
    return out


# ---- 五栈适配器（zc-app/1 → 清单对象） ----

def test_manifest_from_stack_keeps_v1_facts():
    m = manifest_from_stack(META)
    assert m.schema == SCHEMA_V1
    assert m.stack == "vue3-fastapi"
    assert m.slug == "lailiao"
    assert m.name == "来料登记"
    assert m.ports == {"prod": 8210, "dev": 8211}
    assert m.db_mode is None
    assert [s.name for s in m.services] == ["frontend", "backend"]
    assert m.entry == "frontend"
    # v1 的健康真相仍住在 raw 里（engine/prod 读的是那一份），清单层不另造一份
    assert all(s.health is None for s in m.services)
    assert m.raw is META


def test_manifest_from_stack_static_has_no_backend():
    m = manifest_from_stack({**META, "stack": "static"})
    assert [s.name for s in m.services] == ["frontend"]
    assert m.entry == "frontend"


def test_manifest_from_stack_tolerates_a_flat_row():
    """engine/prod 传进来的是 get_app 的扁平行（无 schema 键），不是 app.json——不能因此炸。"""
    row = {"id": 7, "name": "来料登记", "slug": "lailiao", "scale": "small",
           "stack": "vue3-springboot", "ports": {"prod": 8210, "dev": 8211}}
    m = manifest_from_stack(row)
    assert m.schema == SCHEMA_V1 and m.stack == "vue3-springboot"
    assert validate(m) == []


def test_as_manifest_is_idempotent():
    m = manifest_from_stack(META)
    assert as_manifest(m) is m
    assert as_manifest(META) == m


def test_as_manifest_rejects_non_dict():
    with pytest.raises(DeployError):
        as_manifest(["not", "a", "manifest"])


# ---- v2 解析 ----

def test_manifest_from_v2_reads_services_and_infra():
    m = manifest_from_v2(V2)
    assert m.schema == SCHEMA_V2 and m.stack == IMPORTED_STACK
    assert m.entry == "gateway"
    assert [s.name for s in m.services] == ["gateway", "order"]
    assert m.services[0].health == ("/actuator/health",)
    assert m.services[1].health is None            # 未声明 ≠ 声明了空
    assert m.services[0].dev_mode == "build" and m.services[1].dev_mode == "mount"
    assert [i.name for i in m.infra] == ["appredis"]
    assert m.infra[0].image == "redis:7-alpine"


def test_manifest_from_v2_db_mode_external():
    assert manifest_from_v2(_v2(db_mode="external")).db_mode == "external"


def test_validate_accepts_a_well_formed_v2():
    assert validate(manifest_from_v2(V2)) == []


def test_validate_accepts_all_five_stacks():
    for stack in ("vue3-fastapi", "vue3-node", "static", "vue3-springboot",
                  "vue3-springboot-mobile"):
        assert validate(manifest_from_stack({**META, "stack": stack})) == [], stack


# ---- 校验：三条必须有牙齿的判据 ----

def test_validate_rejects_two_entry_services():
    m = manifest_from_v2(_v2(services=[
        {"name": "gateway", "context": "gateway", "expose": True},
        {"name": "order", "context": "order", "expose": True},
    ]))
    problems = validate(m)
    assert any("入口服务必须恰好一个" in p for p in problems), problems
    assert any("gateway" in p and "order" in p for p in problems), problems
    assert m.entry == ""                            # 判据不成立时不谎报入口


def test_validate_rejects_zero_entry_services():
    m = manifest_from_v2(_v2(services=[{"name": "order", "context": "order"}]))
    assert any("入口服务必须恰好一个" in p for p in validate(m))


@pytest.mark.parametrize("context", ["../outside", "/etc", "C:/Windows", "a/../../b", ""])
def test_validate_rejects_context_escaping_the_workspace(context):
    m = manifest_from_v2(_v2(services=[
        {"name": "gateway", "context": context, "expose": True},
    ]))
    problems = validate(m)
    assert any("越出工作区" in p for p in problems), (context, problems)


def test_validate_allows_a_nested_context_inside_the_workspace():
    m = manifest_from_v2(_v2(services=[
        {"name": "gateway", "context": "services/gateway", "expose": True},
    ]))
    assert validate(m) == []


def test_validate_rejects_declared_but_empty_health():
    m = manifest_from_v2(_v2(services=[
        {"name": "gateway", "context": "gateway", "expose": True, "health": []},
    ]))
    problems = validate(m)
    assert any("声明了健康路径但为空" in p for p in problems), problems


def test_validate_accepts_tcp_only_health():
    m = manifest_from_v2(_v2(services=[
        {"name": "gateway", "context": "gateway", "expose": True, "health": ["tcp"]},
    ]))
    assert validate(m) == []


def test_validate_rejects_health_path_without_leading_slash():
    m = manifest_from_v2(_v2(services=[
        {"name": "gateway", "context": "gateway", "expose": True, "health": ["actuator/health"]},
    ]))
    assert any("必须以 / 开头或为 tcp" in p for p in validate(m))


def test_validate_rejects_unknown_schema_and_bad_slug_and_bad_ports():
    assert any("schema" in p for p in validate(manifest_from_stack({**META, "schema": "zc-app/9"})))
    assert any("slug" in p for p in validate(manifest_from_stack({**META, "slug": "Bad_Slug"})))
    assert any("端口" in p for p in validate(manifest_from_stack({**META, "ports": {"prod": 8210}})))


def test_validate_rejects_bad_service_name_and_infra_without_image():
    m = manifest_from_v2(_v2(
        services=[{"name": "Gateway", "context": "gateway", "expose": True}],
        infra=[{"name": "appredis"}]))
    problems = validate(m)
    assert any("服务名非法" in p for p in problems), problems
    assert any("缺镜像" in p for p in problems), problems


# ---- load_manifest ----

def test_load_manifest_reads_v1_and_v2(tmp_path):
    (tmp_path / "app.json").write_text(json.dumps(META, ensure_ascii=False), encoding="utf-8")
    assert load_manifest(tmp_path).stack == "vue3-fastapi"
    (tmp_path / "app.json").write_text(json.dumps(V2, ensure_ascii=False), encoding="utf-8")
    assert load_manifest(tmp_path).entry == "gateway"


def test_load_manifest_rejects_missing_and_corrupt_and_unknown(tmp_path):
    with pytest.raises(DeployError):
        load_manifest(tmp_path)
    (tmp_path / "app.json").write_text("{ not json", encoding="utf-8")
    with pytest.raises(DeployError):
        load_manifest(tmp_path)
    (tmp_path / "app.json").write_text(json.dumps({"schema": "zc-app/9"}), encoding="utf-8")
    with pytest.raises(DeployError):
        load_manifest(tmp_path)


# ---- 身份与迁移 ----

def test_imported_stack_is_not_one_of_the_five_template_stacks():
    from app.services import app_service
    assert app_service.IMPORTED_STACK == "imported"
    assert app_service.IMPORTED_STACK not in app_service.STACKS


async def test_db_mode_column_is_nullable_varchar_20(test_engine):
    async with test_engine.begin() as conn:
        row = (await conn.execute(text(
            "SELECT data_type, character_maximum_length, is_nullable "
            "FROM information_schema.columns "
            "WHERE table_name = 'app_project' AND column_name = 'db_mode'"))).first()
    assert row is not None, "changelog 未给 app_project 加 db_mode 列"
    assert row[0] == "character varying" and row[1] == 20 and row[2] == "YES"
