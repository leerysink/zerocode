# tests/test_compose_import_components.py
"""外部组件占位符泛化与 Spring 标准键注入（票 003）。

接缝：`manifest_from_v2` → `compose.render_dev_compose/render_prod_compose` 与
`compose.render_env`（真值落 .env）。所有期望都按「容器视角地址」写死。
"""
import pytest
import yaml

from app.deploy import compose, compose_imported
from app.deploy.errors import DeployError
from app.deploy.manifest import IMPORTED_STACK, SCHEMA_V2, manifest_from_v2

MQ = {
    "dev": {"engine": "rabbitmq", "host": "10.0.0.5", "port": 5672, "user": "app",
            "vhost": "/dev", "container_host": "mq-dev.internal", "container_port": 5673},
    "prod": {"engine": "rabbitmq", "host": "10.0.1.5", "port": 5672, "user": "app",
             "vhost": "/prod", "container_host": "mq-prod.internal", "container_port": 5674},
}

DRAFT = {
    "schema": SCHEMA_V2, "name": "外部组件", "slug": "compapp", "stack": IMPORTED_STACK,
    "ports": {"prod": 8210, "dev": 8211}, "db_mode": None,
    "services": [
        {"name": "web", "context": "web", "expose": True, "runtime": "node",
         "container_port": 80, "dev_port": 5173, "dev_mode": "mount",
         "command": "npm run dev", "health": ["/"], "env": {}},
        {"name": "api", "context": "api", "expose": False, "runtime": "jvm",
         "container_port": 8080, "dev_mode": "build", "health": ["/"], "env": {}},
    ],
    "infra": [],
}

DB_CREDS = {"dev": {"db": "compapp_dev", "user": "compapp_dev", "password": "pwdev"},
            "prod": {"db": "compapp_prod", "user": "compapp_prod", "password": "pwprod"}}


def manifest(comps="default", **over):
    meta = {**DRAFT, **over}
    if comps == "default":
        meta["comps"] = {"mq": {"dev": dict(MQ["dev"]), "prod": dict(MQ["prod"])}}
    elif comps is not None:
        meta["comps"] = comps
    return manifest_from_v2(meta)


def env_of(doc_text, name):
    return yaml.safe_load(doc_text)["services"][name].get("environment") or {}


# ---- 占位符族：把值按侧解析成容器视角地址 ----

def test_component_placeholders_resolve_per_side_from_container_view():
    api = {**DRAFT["services"][1],
           "env": {"H": "${ZC_MQ_HOST}", "P": "${ZC_MQ_PORT}", "U": "${ZC_MQ_USER}",
                   "W": "${ZC_MQ_PASSWORD}", "L": "${ZC_MQ_URL}"}}
    m = manifest(services=[DRAFT["services"][0], api])

    env = env_of(compose.render_dev_compose(m), "api")
    assert env["H"] == "mq-dev.internal"
    assert env["P"] == "5673"
    assert env["U"] == "app"
    assert env["W"] == "${ZC_COMP_MQ_DEV_PASSWORD}"
    assert env["L"] == "amqp://app:${ZC_COMP_MQ_DEV_PASSWORD}@mq-dev.internal:5673/dev"

    env = env_of(compose.render_prod_compose(m), "api")
    assert env["H"] == "mq-prod.internal"
    assert env["P"] == "5674"
    assert env["W"] == "${ZC_COMP_MQ_PROD_PASSWORD}"
    assert env["L"] == "amqp://app:${ZC_COMP_MQ_PROD_PASSWORD}@mq-prod.internal:5674/prod"


# ---- 自定义组件引擎：占位符四件，URL 不发（spec 2026-12-18 / ADR-0092）----

OLLAMA = {
    "dev": {"engine": "ollama", "host": "10.0.0.11", "port": 11434, "user": "app",
            "container_host": "ollama-dev.internal", "container_port": 11435},
    "prod": {"engine": "ollama", "host": "10.0.1.11", "port": 11434, "user": "app",
             "container_host": "ollama-prod.internal", "container_port": 11436},
}


def _ollama_manifest(svc_env):
    api = {**DRAFT["services"][1], "env": svc_env}
    return manifest({"ollama": {"dev": dict(OLLAMA["dev"]), "prod": dict(OLLAMA["prod"])}},
                    services=[DRAFT["services"][0], api])


def test_custom_engine_placeholders_emit_the_four_item_family_only():
    m = _ollama_manifest({"H": "${ZC_OLLAMA_HOST}", "P": "${ZC_OLLAMA_PORT}",
                          "U": "${ZC_OLLAMA_USER}", "W": "${ZC_OLLAMA_PASSWORD}"})
    env = env_of(compose.render_dev_compose(m), "api")
    assert env["H"] == "ollama-dev.internal"
    assert env["P"] == "11435"
    assert env["U"] == "app"
    assert env["W"] == "${ZC_COMP_OLLAMA_DEV_PASSWORD}"

    env = env_of(compose.render_prod_compose(m), "api")
    assert env["H"] == "ollama-prod.internal"
    assert env["P"] == "11436"
    assert env["W"] == "${ZC_COMP_OLLAMA_PROD_PASSWORD}"


def test_custom_engine_url_placeholder_is_unknown_and_reports_the_available_family():
    m = _ollama_manifest({"L": "${ZC_OLLAMA_URL}"})
    with pytest.raises(DeployError) as ei:
        compose.render_dev_compose(m)
    msg = str(ei.value)
    assert "ZC_OLLAMA_URL" in msg
    assert "ZC_OLLAMA_HOST" in msg and "ZC_OLLAMA_PASSWORD" in msg, msg


def test_custom_engine_env_can_compose_its_own_url_shape():
    m = _ollama_manifest({"BASE": "http://${ZC_OLLAMA_HOST}:${ZC_OLLAMA_PORT}"})
    env = env_of(compose.render_dev_compose(m), "api")
    assert env["BASE"] == "http://ollama-dev.internal:11435"


def test_custom_engine_injects_no_spring_keys():
    m = manifest({"ollama": {"dev": dict(OLLAMA["dev"]), "prod": dict(OLLAMA["prod"])}})
    env = env_of(compose.render_dev_compose(m), "api")
    assert not any(k.startswith("SPRING_") for k in env), env


def test_builtin_engines_keep_their_url_shapes():
    """内置回归钉：kafka 的 bootstrap（host:port，容器视角）逐字符不变。"""
    kafka = {"dev": {"engine": "kafka", "host": "10.0.0.7", "port": 9092,
                     "container_host": "kafka-dev.internal", "container_port": 9093},
             "prod": {"engine": "kafka", "host": "10.0.1.7", "port": 9092,
                      "container_host": "kafka-prod.internal", "container_port": 9094}}
    api = {**DRAFT["services"][1], "env": {"L": "${ZC_BUS_URL}"}}
    m = manifest({"bus": kafka}, services=[DRAFT["services"][0], api])
    env = env_of(compose.render_dev_compose(m), "api")
    assert env["L"] == "kafka-dev.internal:9093"


def test_unknown_placeholder_error_lists_the_new_family():
    api = {**DRAFT["services"][1], "env": {"X": "${ZC_NOPE_HOST}"}}
    m = manifest(services=[DRAFT["services"][0], api])
    with pytest.raises(DeployError) as ei:
        compose.render_dev_compose(m)
    msg = str(ei.value)
    assert "ZC_NOPE_HOST" in msg and "ZC_MQ_HOST" in msg, msg


def test_missing_side_is_reported_naming_component_and_side():
    m = manifest(comps={"mq": {"dev": dict(MQ["dev"])}})
    with pytest.raises(DeployError) as ei:
        compose.render_prod_compose(m)
    msg = str(ei.value)
    assert "mq" in msg and "prod" in msg, msg


# ---- 注入：Spring 标准键（JVM 服务；声明优先；非 JVM 不注） ----

def test_rabbitmq_auto_keys_are_injected_for_jvm_services_only():
    m = manifest()
    env = env_of(compose.render_dev_compose(m), "api")
    assert env["SPRING_RABBITMQ_HOST"] == "mq-dev.internal"
    assert env["SPRING_RABBITMQ_PORT"] == "5673"
    assert env["SPRING_RABBITMQ_USERNAME"] == "app"
    assert env["SPRING_RABBITMQ_PASSWORD"] == "${ZC_COMP_MQ_DEV_PASSWORD}"
    assert env_of(compose.render_prod_compose(m), "api")["SPRING_RABBITMQ_HOST"] == "mq-prod.internal"

    web = env_of(compose.render_dev_compose(m), "web")
    assert not [k for k in web if k.startswith("SPRING_")], web


def test_declared_env_wins_over_auto_component_keys():
    api = {**DRAFT["services"][1], "env": {"SPRING_RABBITMQ_HOST": "my-rabbit"}}
    m = manifest(services=[DRAFT["services"][0], api])
    env = env_of(compose.render_dev_compose(m), "api")
    # 声明值走 .env 字面量行（与其它清单 env 同一条路），不采用自动注入的值
    assert env["SPRING_RABBITMQ_HOST"] == "${ZC_SVC_API_SPRING_RABBITMQ_HOST}"
    assert "mq-dev.internal" not in str(env)
    lines = compose_imported.env_lines(m)
    assert "ZC_SVC_API_SPRING_RABBITMQ_HOST=my-rabbit" in lines


def test_elasticsearch_injects_both_boot_key_sets_with_optional_user():
    es = {"dev": {"engine": "elasticsearch", "host": "10.0.0.6", "port": 9200,
                  "container_host": "es-dev.internal"},
          "prod": {"engine": "elasticsearch", "host": "10.0.1.6", "port": 9200,
                   "container_host": "es-prod.internal"}}
    m = manifest(comps={"search": es})
    env = env_of(compose.render_dev_compose(m), "api")
    assert env["SPRING_ELASTICSEARCH_URIS"] == "http://es-dev.internal:9200"
    assert env["SPRING_ELASTICSEARCH_REST_URIS"] == "http://es-dev.internal:9200"
    # 没声明账号就不注 USERNAME/PASSWORD（免得把免认证默认值覆盖成空串）
    assert "SPRING_ELASTICSEARCH_USERNAME" not in env
    assert "SPRING_ELASTICSEARCH_PASSWORD" not in env

    with_user = {"dev": {**es["dev"], "user": "elastic"},
                 "prod": {**es["prod"], "user": "elastic"}}
    env2 = env_of(compose.render_dev_compose(manifest(comps={"search": with_user})), "api")
    assert env2["SPRING_ELASTICSEARCH_USERNAME"] == "elastic"
    assert env2["SPRING_ELASTICSEARCH_PASSWORD"] == "${ZC_COMP_SEARCH_DEV_PASSWORD}"
    assert env2["SPRING_ELASTICSEARCH_REST_USERNAME"] == "elastic"
    assert env2["SPRING_ELASTICSEARCH_REST_PASSWORD"] == "${ZC_COMP_SEARCH_DEV_PASSWORD}"


def test_kafka_injects_bootstrap_servers_from_url_placeholder():
    kafka = {"dev": {"engine": "kafka", "host": "10.0.0.7", "port": 9092,
                     "container_host": "kafka-dev.internal"},
             "prod": {"engine": "kafka", "host": "10.0.1.7", "port": 9092,
                      "container_host": "kafka-prod.internal"}}
    m = manifest(comps={"bus": kafka})
    env = env_of(compose.render_dev_compose(m), "api")
    assert env["SPRING_KAFKA_BOOTSTRAPSERVERS"] == "kafka-dev.internal:9092"


def test_mongodb_injects_uri_with_database():
    mongo = {"dev": {"engine": "mongodb", "host": "10.0.0.8", "port": 27017, "user": "app",
                     "database": "orders_dev", "container_host": "mongo-dev.internal"},
             "prod": {"engine": "mongodb", "host": "10.0.1.8", "port": 27017, "user": "app",
                      "database": "orders_prod", "container_host": "mongo-prod.internal"}}
    m = manifest(comps={"mongo": mongo})
    env = env_of(compose.render_dev_compose(m), "api")
    assert env["SPRING_DATA_MONGODB_URI"] == (
        "mongodb://app:${ZC_COMP_MONGO_DEV_PASSWORD}@mongo-dev.internal:27017/orders_dev")


# ---- .env 落盘：口令行按组件与环境落，两侧不相串；缺口令 fail-closed ----

def _creds(dev_pw="devpw", prod_pw="prodpw"):
    return {**DB_CREDS, "comps": {"mq": {"dev": {"password": dev_pw},
                                         "prod": {"password": prod_pw}}}}


def test_render_env_writes_component_password_lines_per_side():
    m = manifest()
    text = compose.render_env(m, _creds())
    assert "ZC_COMP_MQ_DEV_PASSWORD=devpw" in text
    assert "ZC_COMP_MQ_PROD_PASSWORD=prodpw" in text


def test_missing_component_credential_fails_closed_naming_component_and_side():
    m = manifest()
    with pytest.raises(DeployError) as ei:
        compose.render_env(m, dict(DB_CREDS))
    msg = str(ei.value)
    assert "mq" in msg and "dev" in msg, msg


def test_empty_password_does_not_fall_back_to_the_other_side():
    m = manifest()
    creds = _creds(dev_pw="", prod_pw="prodpw")
    with pytest.raises(DeployError) as ei:
        compose.render_env(m, creds)
    msg = str(ei.value)
    assert "mq" in msg and "dev" in msg, msg
    assert "prodpw" not in msg, "报错文本不回显口令"


def test_rendered_compose_references_only_variables_the_env_provides():
    """US-08：compose 里每个 `${VAR}` 都要有出处（.env 或平台固定键）——漏写就是静默展空。"""
    import re
    m = manifest()
    env_text = compose.render_env(m, _creds())
    provided = {line.split("=", 1)[0] for line in env_text.splitlines() if "=" in line}
    provided |= {"PROD_VERSION"}
    for text in (compose.render_dev_compose(m), compose.render_prod_compose(m)):
        refs = set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)", text))
        assert refs <= provided, refs - provided
