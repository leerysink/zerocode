# tests/test_import_components_regression.py
"""外部组件回归钉子（票 008）：没声明 `comps` 的存量导入应用渲染产物不留任何组件痕迹。"""
import json

import yaml

from app.deploy import compose
from app.deploy.manifest import load_manifest, validate

NO_COMPS = {
    "schema": "zc-app/2", "name": "存量导入应用", "slug": "legacyimp", "stack": "imported",
    "ports": {"prod": 8210, "dev": 8211}, "db_mode": None,
    "services": [
        {"name": "frontend", "context": "frontend", "expose": True, "runtime": "node",
         "container_port": 80, "dev_port": 5173, "dev_mode": "mount",
         "command": "npm install && npm run dev", "health": ["/"], "env": {}},
        {"name": "backend", "context": "backend", "expose": False, "runtime": "jvm",
         "container_port": 8080, "dev_mode": "build", "health": ["/"], "env": {}},
    ],
    "infra": [{"name": "appredis", "image": "redis:7-alpine"}],
    "database": {"dev": {"name": "legacyimp_dev", "user": "legacyimp_dev"},
                 "prod": {"name": "legacyimp_prod", "user": "legacyimp_prod"}},
}


def test_legacy_manifest_without_comps_has_empty_comps_and_passes_validation(tmp_path):
    (tmp_path / "app.json").write_text(json.dumps(NO_COMPS, ensure_ascii=False),
                                       encoding="utf-8")
    m = load_manifest(tmp_path)
    assert m.comps == {}
    assert validate(m) == []


def test_legacy_manifest_renders_without_any_component_traces(tmp_path):
    (tmp_path / "app.json").write_text(json.dumps(NO_COMPS, ensure_ascii=False),
                                       encoding="utf-8")
    m = load_manifest(tmp_path)
    dev = compose.render_dev_compose(m)
    prod = compose.render_prod_compose(m)
    env = compose.render_env(m, {
        "dev": {"db": "legacyimp_dev", "user": "u", "password": "p"},
        "prod": {"db": "legacyimp_prod", "user": "u", "password": "p"},
    })
    for text in (dev, prod, env):
        assert "ZC_COMP_" not in text
        for engine_key in ("SPRING_RABBITMQ", "SPRING_KAFKA", "SPRING_DATA_MONGODB",
                           "SPRING_ELASTICSEARCH"):
            assert engine_key not in text, engine_key
    doc = yaml.safe_load(dev)
    assert set(doc["services"]) == {"migrate", "appredis", "frontend", "backend"}
    assert doc["services"]["frontend"]["ports"] == ["8211:5173"]
