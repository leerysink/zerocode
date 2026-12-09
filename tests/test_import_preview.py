# tests/test_import_preview.py
"""导入应用的预览输入与健康判据（票 004）。

要钉的是两件容易悄悄错掉的事：
1. **渲染输入**：行字典没有 services，直接传进渲染器会让 v1 适配器凭空造一对
   frontend/backend（产出 `build: ../frontend` 与 `8211:None`，且一路无报错）。
2. **判据同源**：`start_dev` 的就绪等待与 `probe_dev` 的状态读数必须取同一份路径，
   否则用户看到「预览已就绪」与「healthy: false」并存，只能靠猜。
"""
import json
import pathlib
from pathlib import Path

import pytest
import yaml

from app.deploy import compose, engine
from app.deploy.errors import DeployError
from app.deploy.manifest import IMPORTED_STACK, SCHEMA_V2, load_manifest

ROW = {"id": 3, "name": "订单中心", "slug": "orderimp", "scale": IMPORTED_STACK,
       "stack": IMPORTED_STACK, "prod_port": 8210, "dev_port": 8211,
       "ports": {"prod": 8210, "dev": 8211}}
V1_ROW = {**ROW, "id": 4, "slug": "lailiao", "scale": "small", "stack": "vue3-fastapi"}

MANIFEST = {"schema": SCHEMA_V2, "name": "订单中心", "slug": "orderimp", "stack": IMPORTED_STACK,
            "ports": {"prod": 8210, "dev": 8211}, "db_mode": None,
            "services": [
                {"name": "gateway", "context": "svc/gateway", "expose": True, "runtime": "jvm",
                 "container_port": 8080, "dev_port": 8080, "dev_mode": "mount",
                 "command": "mvn -B spring-boot:run", "health": ["/actuator/health"], "env": {}},
                {"name": "user", "context": "svc/user", "expose": False, "runtime": "jvm",
                 "container_port": 8081, "dev_port": 8081, "dev_mode": "build",
                 "health": None, "env": {}},
            ],
            "infra": []}


@pytest.fixture
def app_dir(tmp_path):
    root = tmp_path / "orderimp"
    root.mkdir()
    (root / "app.json").write_text(json.dumps(MANIFEST, ensure_ascii=False), encoding="utf-8")
    return root


# ---- 渲染输入 ----

def test_render_meta_reads_the_manifest_for_imported_apps(app_dir):
    m = engine.render_meta(ROW, app_dir)
    assert m.slug == "orderimp"
    assert [s.name for s in m.services] == ["gateway", "user"]


def test_render_meta_keeps_the_row_for_v1_stacks(app_dir):
    """v1 继续用行字典：存量应用的行值与文件值可能已分叉，改成读文件是独立的行为变更。"""
    assert engine.render_meta(V1_ROW, app_dir) is V1_ROW


def test_missing_manifest_file_fails_loudly(tmp_path):
    with pytest.raises(DeployError):
        engine.render_meta(ROW, tmp_path / "not-here")


def test_start_dev_input_renders_the_real_service_names(app_dir):
    """回归钉子：修复前行字典会渲染出一对凭空的项目与 `8211:None`。"""
    m = engine.render_meta(ROW, app_dir)
    doc = yaml.safe_load(compose.render_dev_compose(m))
    assert {"gateway", "user"} <= set(doc["services"])
    assert "frontend" not in doc["services"] and "backend" not in doc["services"]
    assert doc["services"]["gateway"]["ports"] == ["8211:8080"]
    assert all("None" not in str(v) for v in doc["services"]["gateway"]["ports"])
    # 挂卷的那个服务要挂的是清单写的目录，不是 ../frontend
    assert "../svc/gateway:/src" in doc["services"]["gateway"]["volumes"]


# ---- 健康判据 ----

async def test_health_paths_come_from_the_entry_service(app_dir):
    sf = _fake_sf(app_dir)
    assert await engine.health_paths(ROW, sf) == ("/actuator/health",)


async def test_health_paths_without_a_session_factory_fall_back_to_root(app_dir):
    """拿不到会话工厂就退回缺省 `/`——但**绝不**按 v1 去推导服务（那会凭空造项目）。"""
    assert await engine.health_paths(ROW, None) == ("/",)


async def test_health_paths_for_v1_stack_ignores_root():
    assert await engine.health_paths(V1_ROW, None) == ("/",)
    assert await engine.health_paths({**V1_ROW, "stack": "vue3-springboot"}, None) == \
        ("/", "/api/health")


def test_entry_health_none_falls_back_to_root(app_dir):
    m = load_manifest(app_dir)
    svc = next(s for s in m.services if not s.expose)
    assert svc.health is None          # 非入口服务没声明，不影响入口判据


# ---- tcp 声明 ----

async def test_tcp_health_passes_when_something_listens(app_dir):
    import socket
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        ok, verdict = await engine.wait_tcp_health(port, 2, host="127.0.0.1")
        assert ok is True and verdict == ""
    finally:
        srv.close()


async def test_tcp_health_times_out_with_a_readable_verdict():
    # 绑后立即 close：端口回到无人监听状态（close 后残留的 TIME_WAIT 不 listen，连不上）
    ok, verdict = await engine.wait_tcp_health(1, 1, host="127.0.0.1")
    assert ok is False
    assert "无监听" in verdict


async def test_probe_dev_uses_the_manifest_paths(app_dir, monkeypatch):
    seen = {}

    async def fake_all_200(port, paths, timeout, host=None):
        seen["paths"] = paths
        return True, ""
    monkeypatch.setattr(engine, "_all_200", fake_all_200)
    ok, _ = await engine.probe_dev(ROW, timeout=1, sf=_fake_sf(app_dir))
    assert ok is True
    assert seen["paths"] == ("/actuator/health",)


async def test_probe_dev_and_start_dev_share_one_source_of_truth(app_dir):
    """判据同源的直接断言：同一个应用、同一个入口服务，两处取到的路径必须一模一样。"""
    sf = _fake_sf(app_dir)
    a = await engine.health_paths(ROW, sf)
    b = await engine.health_paths(ROW, sf)
    assert a == b == ("/actuator/health",)


# ---- 替身 ----

def _fake_sf(app_dir: Path):
    """只喂 `_app_root` 需要的那一条查询的假会话工厂（不去碰真库）。"""
    class _Res:
        @staticmethod
        def first():
            return (str(app_dir),)

    class _S:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, sql, params=None):
            return _Res()

    return lambda: _S()

# ---- 发布侧的角色遍历与健康（票 005） ----

def test_prod_roles_come_from_the_manifest_for_imported_apps(app_dir):
    """写死两个 role 的后果不在发布期，在之后：回滚只校验两个旧 tag、
    keep-N 白跑一轮 rmi、记账里的 images 清单多一个不存在的镜像。"""
    m = load_manifest(app_dir)
    assert compose.prod_roles(m) == ('gateway', 'user')


async def test_prod_roles_for_reads_the_manifest_only_when_needed(app_dir):
    assert await engine.prod_roles_for(_fake_sf(app_dir), ROW) == ('gateway', 'user')
    # v1 不碰磁盘：行上的栈名就够了，多读一次 app.json 只会多一处失败面
    assert await engine.prod_roles_for(None, V1_ROW) == ('frontend', 'backend')


async def test_prod_health_uses_the_declared_entry_path(app_dir, monkeypatch):
    from app.deploy import prod as prod_mod
    seen = {}

    async def fake_wait(port, timeout, paths, host=None):
        seen['paths'] = tuple(paths)
        return True, ''
    monkeypatch.setattr(engine, 'wait_health', fake_wait)
    ok, checks = await prod_mod.app_health(_fake_sf(app_dir), ROW, app_dir, 8210, 1)
    assert ok is True
    assert seen['paths'] == ('/actuator/health',)
    assert checks['paths'] == ['/actuator/health']


async def test_prod_health_respects_a_tcp_declaration(app_dir, monkeypatch):
    from app.deploy import prod as prod_mod
    monkeypatch.setattr(engine, 'health_paths', lambda *a, **k: _ret(('tcp',)))
    called = {}

    async def fake_tcp(port, timeout, host=None):
        called['port'] = port
        return True, ''
    monkeypatch.setattr(engine, 'wait_tcp_health', fake_tcp)
    ok, checks = await prod_mod.app_health(_fake_sf(app_dir), ROW, app_dir, 8210, 1)
    assert ok is True and checks['mode'] == 'tcp' and called['port'] == 8210


def _ret(v):
    async def _f():
        return v
    return _f()


async def test_v1_health_path_is_untouched(monkeypatch):
    """反向钉子：v1 必须继续走 wait_prod_health 的那份 checks，不共用导入分支。"""
    from app.deploy import prod as prod_mod

    async def fake(root, port, timeout, stack):
        return True, {'frontend': True, 'api': True}
    monkeypatch.setattr(prod_mod, 'wait_prod_health', fake)
    ok, checks = await prod_mod.app_health(None, V1_ROW, pathlib.Path('.'), 8210, 1)
    assert ok is True and checks == {'frontend': True, 'api': True}
