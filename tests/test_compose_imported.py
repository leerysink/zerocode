# tests/test_compose_imported.py
"""导入应用的 compose 渲染（票 003 / ADR-0078）。

与 v1 的分界只有一条：v1 按**栈键**选一份写死的模板，导入应用按**清单**逐个服务生成。
所以这里钉的是「清单里说什么就渲染出什么」，以及两条不变式——
只有入口服务对外发布端口、平台托管档才有迁移闸门。
"""
import yaml

from app.deploy import compose
from app.deploy import compose_imported
from app.deploy.errors import DeployError
from app.deploy.manifest import IMPORTED_STACK, SCHEMA_V2, manifest_from_v2

import pytest

CREDS = {"dev": {"db": "order_dev", "user": "order_dev", "password": "pwdev"},
         "prod": {"db": "order_prod", "user": "order_prod", "password": "pwprod"}}

DRAFT = {
    "schema": SCHEMA_V2, "name": "订单中心", "slug": "order", "stack": IMPORTED_STACK,
    "ports": {"prod": 8210, "dev": 8211}, "db_mode": None,
    "services": [
        {"name": "frontend", "context": "frontend", "expose": True, "runtime": "node",
         "container_port": 80, "dev_port": 5173, "dev_mode": "mount",
         "command": "npm install && npm run dev", "health": ["/"], "env": {}},
        {"name": "backend", "context": "backend", "expose": False, "runtime": "python",
         "container_port": 8000, "dev_port": 8000, "dev_mode": "mount",
         "command": "uvicorn app.main:app --reload --host 0.0.0.0 --port 8000",
         "health": ["/api/health"],
         "env": {"DATABASE_URL": "${ZC_DB_URL}", "APP_NAME": "订单中心"}},
    ],
    "infra": [{"name": "appredis", "image": "redis:7-alpine",
               "command": 'redis-server --requirepass "${REDIS_PASSWORD}"',
               "env": {"REDIS_PASSWORD": "dev-only-redis-pw"}, "volumes": []}],
}


# 外部直连的登记（票 010-B）：容器视角地址 + 各自的库名，缺一都被渲染器拒。
EXT_DBS = {
    "dev": {"host": "10.0.0.5", "port": 5433, "database": "cust_dev", "user": "cust_ro",
            "engine": "postgres", "container_host": "host.docker.internal"},
    "prod": {"host": "10.0.0.9", "port": 5433, "database": "cust_prod", "user": "cust_rw",
             "engine": "postgres", "container_host": "192.168.65.254"},
}


def manifest(**over):
    return manifest_from_v2({**DRAFT, **over})


@pytest.fixture(autouse=True)
def _neutralize_host_mirror_env(monkeypatch):
    """每个用例起手清掉宿主上的镜像源变量。

    test_compose_render.py 里那条同名夹具的理由在这里同样成立：打包机上 setx 过一次镜像源，
    v1 的 golden 逐字节比对就会莫名变红（换台机器又绿）。本文件有跨 v1 的回归钉子，必须同源处理。
    """
    for name in ("ZEROCODE_PYPI_MIRROR", "ZEROCODE_NPM_REGISTRY", "ZEROCODE_MAVEN_MIRROR"):
        monkeypatch.delenv(name, raising=False)


def test_runtime_table_matches_the_declared_vocabulary():
    """两张表必须同键：清单校验认得的名字，渲染器得真有对应的基座镜像与依赖卷。"""
    from app.deploy.manifest import RUNTIME_NAMES
    assert set(compose_imported.RUNTIMES) == set(RUNTIME_NAMES)


def test_undefined_compose_variable_fails_loudly():
    """compose 对未定义变量是**静默展开成空串**，不是报错：Redis 口令变空不会红，
    只会让应用连不上一个没有口令的 Redis。渲染期就得拦下来。"""
    m = manifest(infra=[{"name": "appredis", "image": "redis:7-alpine",
                         "command": 'redis-server --requirepass "${REDIS_PASSWORD}"'}])
    with pytest.raises(DeployError) as ei:
        compose.render_dev_compose(m)
    assert "REDIS_PASSWORD" in str(ei.value)


def test_reserved_env_key_is_rejected():
    """清单不许占用平台键名：DEV_DB 在 .env 里已经指平台分库，被覆盖就是连错库。"""
    m = manifest(services=[{"name": "backend", "context": "backend", "expose": True,
                            "env": {"DEV_DB": "别的库"}}])
    with pytest.raises(DeployError) as ei:
        compose.render_dev_compose(m)
    assert "保留键" in str(ei.value)


def dev(**over):
    return yaml.safe_load(compose.render_dev_compose(manifest(**over)))


def prod(**over):
    return yaml.safe_load(compose.render_prod_compose(manifest(**over)))


def test_every_imported_service_carries_json_file_logging():
    """导入栈（任意服务清单）每个服务都带轮转——包括清单里显式声明的 infra 容器。

    判据同样是「服务数 == 带 logging 的服务数」：只断言「含 logging」对漏掉 infra 的
    实现完全免疫，而 infra 正是拼装路径里最容易被跳过的那一类。
    """
    m = manifest(infra=[{"name": "appredis", "image": "redis:7-alpine"}],
                 services=[{"name": "backend", "context": "backend", "expose": True},
                           {"name": "frontend", "context": "frontend"}])
    for render in (compose.render_dev_compose, compose.render_prod_compose):
        doc = yaml.safe_load(render(m))
        assert doc["x-logging"] == {"driver": "json-file",
                                    "options": {"max-size": "10m", "max-file": "3"}}
        assert set(doc["services"]) >= {"appredis", "backend", "frontend"}
        for name, svc in doc["services"].items():
            assert svc.get("logging") == doc["x-logging"], name


def test_dev_only_the_entry_service_publishes_a_port():
    doc = dev()
    publishing = [n for n, s in doc["services"].items() if s.get("ports")]
    assert publishing == ["frontend"]
    assert doc["services"]["frontend"]["ports"] == ["8211:5173"]


def test_prod_maps_the_prod_port_to_the_container_port():
    doc = prod()
    publishing = [n for n, s in doc["services"].items() if s.get("ports")]
    assert publishing == ["frontend"]
    assert doc["services"]["frontend"]["ports"] == ["8210:80"]


def test_mount_services_mount_source_and_cache_the_dependencies():
    """挂卷跑法的两件事：源码挂进去（改代码即时生效）、依赖卷留着（否则每次重下）。"""
    doc = dev()
    be = doc["services"]["backend"]
    assert "../backend:/src" in be["volumes"]
    assert any(":/root/.cache/pip" in v for v in be["volumes"]), be["volumes"]
    fe = doc["services"]["frontend"]
    assert any(":/src/node_modules" in v for v in fe["volumes"]), fe["volumes"]
    assert doc["name"] == "zc-order-dev"


def test_build_services_have_no_source_volume():
    """构建跑法就是「跑镜像」：挂源码进去等于把 dev 与 prod 的产物混成一件。"""
    m = manifest(services=[{**DRAFT["services"][0], "dev_mode": "build"}])
    doc = yaml.safe_load(compose.render_dev_compose(m))
    assert not any(str(v).startswith("../") for v in doc["services"]["frontend"].get("volumes", []))


def test_prod_is_always_image_based_and_tags_every_service():
    doc = prod()
    for name in ("frontend", "backend"):
        svc = doc["services"][name]
        assert svc["image"] == f"zc-order-{name}:prod-${{PROD_VERSION}}"
        assert svc["build"] == f"../{name}"
        assert svc["restart"] == "unless-stopped"
        assert not any(str(v).startswith("../") for v in svc.get("volumes", []))


def test_prod_never_overrides_the_image_entrypoint():
    """清单的 command 只属于挂卷预览；prod 的入口归镜像自己的 CMD/ENTRYPOINT。

    渲进 prod 的后果不是「不生效」而是「覆盖」：nginx 镜像被套上 `npm run dev`、JRE
    镜像被套上 `mvn spring-boot:run`，起栈即崩，而 build 步全是绿的。
    """
    doc = prod()
    assert "command" not in doc["services"]["backend"]    # DRAFT 里 backend 带挂卷命令
    assert "command" not in doc["services"]["frontend"]
    assert dev()["services"]["backend"]["command"] == ["sh", "-c", DRAFT["services"][1]["command"]]


def test_migrate_gate_only_for_platform_managed_db():
    """平台托管档才有双轨：迁移闸门是它的一部分，外部实例上没有可跑的迁移。

    外部那份必须带**完整登记**：票 010-B 之后 `db_mode='external'` 不再是个占位分支，
    渲染器对缺地址的登记是 fail-loud（compose 会把未定义变量静默展成空串）。
    """
    ext = manifest(db_mode="external", dbs=EXT_DBS)
    assert "migrate" in dev()["services"]
    assert "migrate" in prod()["services"]
    assert "migrate" not in yaml.safe_load(compose.render_dev_compose(ext))["services"]
    assert "migrate" not in yaml.safe_load(compose.render_prod_compose(ext))["services"]


def test_db_using_services_reach_the_platform_db_and_others_do_not():
    doc = dev()
    assert "zcnet" in doc["services"]["backend"]["networks"]
    assert "zcnet" not in doc["services"]["frontend"]["networks"]
    assert "zcnet" not in doc["services"]["appredis"]["networks"]


def test_db_services_wait_for_migration_before_starting():
    doc = dev()
    assert doc["services"]["backend"]["depends_on"]["migrate"]["condition"] == \
        "service_completed_successfully"
    assert "depends_on" not in doc["services"]["appredis"]


def test_infra_containers_are_rendered_and_get_no_host_port():
    doc = dev()
    assert doc["services"]["appredis"]["image"] == "redis:7-alpine"
    assert "ports" not in doc["services"]["appredis"]
    assert "ports" not in prod()["services"]["appredis"]
    assert prod()["services"]["appredis"]["restart"] == "unless-stopped"


def test_platform_placeholders_resolve_per_environment():
    dev_env = dev()["services"]["backend"]["environment"]
    prod_env = prod()["services"]["backend"]["environment"]
    assert dev_env["DATABASE_URL"].startswith("postgresql://${DEV_USER}:${DEV_PASSWORD}@")
    assert prod_env["DATABASE_URL"].startswith("postgresql://${PROD_USER}:${PROD_PASSWORD}@")
    assert "${ZC_DB_URL}" not in dev_env["DATABASE_URL"]


def test_unknown_platform_placeholder_fails_loudly():
    """未知占位符必须响：原样透传会让 compose 在起栈时报一句看不懂的英文变量未定义。"""
    bad = {"name": "backend", "context": "backend", "expose": True,
           "env": {"X": "${ZC_NOT_A_THING}"}}
    with pytest.raises(DeployError) as ei:
        compose.render_dev_compose(manifest(services=[bad]))
    assert "ZC_NOT_A_THING" in str(ei.value)


def test_literal_env_values_go_to_dotenv_not_into_compose(tmp_path):
    """清单里的字面量值不进 compose：compose 会随工作区被看到，.env 是凭据的既有落点。"""
    compose.ensure_deploy_files(tmp_path, manifest(), CREDS)
    y = (tmp_path / "deploy" / "dev-compose.yml").read_text(encoding="utf-8")
    env = (tmp_path / "deploy" / ".env").read_text(encoding="utf-8")
    assert "订单中心" not in y
    assert "订单中心" in env
    assert "${ZC_SVC_BACKEND_APP_NAME}" in y


def test_ensure_deploy_files_writes_both_compose_files_and_the_cred_keys(tmp_path):
    compose.ensure_deploy_files(tmp_path, manifest(), CREDS, version="b20261209010000")
    d = tmp_path / "deploy"
    assert (d / "dev-compose.yml").is_file() and (d / "prod-compose.yml").is_file()
    env = (d / ".env").read_text(encoding="utf-8")
    for key in ("DEV_DB=order_dev", "PROD_DB=order_prod", "DEV_PORT=8211", "PROD_PORT=8210",
                "PROD_VERSION=b20261209010000"):
        assert key in env, key


def test_two_env_namespaces_do_not_collide(tmp_path):
    """两个服务各自定义同名变量时必须互不覆盖——同一个 .env 里塞不下两个 APP_NAME。"""
    m = manifest(services=[
        {"name": "api", "context": "api", "expose": True, "env": {"APP_NAME": "甲"}},
        {"name": "worker", "context": "worker", "env": {"APP_NAME": "乙"}},
    ])
    compose.ensure_deploy_files(tmp_path, m, CREDS)
    env = (tmp_path / "deploy" / ".env").read_text(encoding="utf-8")
    assert "ZC_SVC_API_APP_NAME=甲" in env
    assert "ZC_SVC_WORKER_APP_NAME=乙" in env


def test_row_dict_is_refused_for_imported_apps():
    """`app_project` 行字典不是清单：它没有 services，v1 适配器会凭空造一对 frontend/backend，
    于是渲染出不存在的构建上下文和 `8211:None` 这种废端口映射，而且一路不报错——
    直到 docker compose up 才炸。所以在这里就响。"""
    row = {"id": 3, "name": "订单中心", "slug": "orderimp", "stack": IMPORTED_STACK,
           "prod_port": 8210, "dev_port": 8211, "ports": {"prod": 8210, "dev": 8211}}
    for render in (compose.render_dev_compose, compose.render_prod_compose):
        with pytest.raises(DeployError) as ei:
            render(row)
        assert "load_manifest" in str(ei.value)


def test_build_mode_services_get_an_explicit_dev_image_name():
    """dev 构建产物必须有个我们自己定的名字。

    不写 `image:` 时 compose 会按「项目名-服务名:latest」隐式命名，那个名字不由我们决定；
    删除链路要能指名 rmi，靠上游命名规则就等于把清理押在别人不改行为上。
    """
    m = manifest(services=[{**DRAFT["services"][0], "dev_mode": "build"}])
    doc = yaml.safe_load(compose.render_dev_compose(m))
    assert doc["services"]["frontend"]["image"] == "zc-order-frontend:dev"
    assert doc["services"]["frontend"]["build"] == "../frontend"


def test_v1_stacks_are_untouched_by_the_imported_branch(tmp_path):
    """反向钉子：加了 imported 分支之后，v1 的渲染产物仍逐字节等于 golden。"""
    from pathlib import Path
    golden = Path(__file__).parent / "golden"
    meta = {"schema": "zc-app/1", "name": "来料登记", "slug": "lailiao", "scale": "small",
            "stack": "vue3-fastapi", "ports": {"prod": 8210, "dev": 8211},
            "database": {"dev": {"name": "lailiao_dev", "user": "lailiao_dev"},
                         "prod": {"name": "lailiao_prod", "user": "lailiao_prod"}},
            "health": {"frontend": "/", "backend": "/api/health"}}
    assert compose.render_dev_compose(meta) == \
        (golden / "dev-compose.fastapi.yml").read_text(encoding="utf-8")
    assert compose.render_prod_compose(meta) == \
        (golden / "prod-compose.fastapi.yml").read_text(encoding="utf-8")


# ---- 不改工程文件的三处平台兜底（2026-12-11 现场：自上传的 zip 预览报错）----

def test_external_spring_services_get_datasource_env_automatically():
    """外部直连 + JVM 服务：平台按 Spring 约定注入连接键，清单 env 里声明过的值优先。"""
    svc = {**DRAFT["services"][1], "runtime": "jvm", "command": "mvn -B spring-boot:run",
           "env": {}}
    m = manifest(db_mode="external", dbs=EXT_DBS,
                 services=[DRAFT["services"][0], svc],
                 infra=[{"name": "appredis", "image": "redis:7-alpine"}])
    env = yaml.safe_load(compose.render_prod_compose(m))["services"]["backend"]["environment"]
    assert env["SPRING_DATASOURCE_URL"].startswith(
        "jdbc:postgresql://192.168.65.254:5433/${PROD_DB}")
    assert env["SPRING_DATASOURCE_USERNAME"] == "${PROD_USER}"
    assert env["SPRING_DATASOURCE_PASSWORD"] == "${PROD_PASSWORD}"
    lines = compose_imported.env_lines(m)
    assert "ZC_SVC_BACKEND_SPRING_DATA_REDIS_HOST=appredis" in lines
    assert "ZC_SVC_BACKEND_SPRING_DATA_REDIS_PORT=6379" in lines

    declared = {**svc, "env": {"SPRING_DATA_REDIS_HOST": "redis.example"}}
    lines2 = compose_imported.env_lines(manifest(
        db_mode="external", dbs=EXT_DBS,
        services=[DRAFT["services"][0], declared],
        infra=[{"name": "appredis", "image": "redis:7-alpine"}]))
    assert "ZC_SVC_BACKEND_SPRING_DATA_REDIS_HOST=redis.example" in lines2


def test_external_mysql_url_leaves_a_sha2_auth_path():
    """MySQL 外部库的连接串必须留一条能完成 caching_sha2_password 完整认证的路。

    现场（2026-12-11，hdmx）：渲染出的串带 `useSSL=false` 又没开 `allowPublicKeyRetrieval`，
    外部库重启清空服务端认证缓存后，后端作为第一个连库的客户端直接撞
    `Public Key Retrieval is not allowed`，Spring 启动即退出。平台自己的 aiomysql
    会自动取公钥所以照常连得上，这条串只坑导入的 JVM 工程。
    """
    svc = {**DRAFT["services"][1], "runtime": "jvm", "command": "mvn -B spring-boot:run",
           "env": {}}
    dbs = {k: {**v, "engine": "mysql"} for k, v in EXT_DBS.items()}
    m = manifest(db_mode="external", dbs=dbs, services=[DRAFT["services"][0], svc])
    env = yaml.safe_load(compose.render_dev_compose(m))["services"]["backend"]["environment"]
    url = env["SPRING_DATASOURCE_URL"]
    assert url.startswith("jdbc:mysql://host.docker.internal:5433/${DEV_DB}")
    assert "useSSL=false" not in url
    assert "sslMode=PREFERRED" in url and "allowPublicKeyRetrieval=true" in url


def test_localhost_proxy_is_bridged_into_the_entry_netns(tmp_path):
    """工程把 /api 代理到 localhost:<后端端口>：平台把后端并进入口的网络命名空间，
    让这条约定在容器里继续成立——工程的 vite 配置一个字都不用改。"""
    root = tmp_path / "app"
    (root / "frontend").mkdir(parents=True)
    (root / "frontend" / "vite.config.ts").write_text(
        "export default { server: { proxy: { '/api': "
        "{ target: 'http://localhost:8000' } } } }", encoding="utf-8")
    doc = yaml.safe_load(compose.render_dev_compose(manifest(), root=root))
    be = doc["services"]["backend"]
    assert be["network_mode"] == "service:frontend"
    assert "networks" not in be
    assert doc["services"]["frontend"]["ports"] == ["8211:5173"]

    plain = yaml.safe_load(compose.render_dev_compose(manifest(), root=tmp_path / "empty"))
    assert "network_mode" not in plain["services"]["backend"]


def test_missing_dockerfiles_get_generated_build_assets(tmp_path):
    """工程没有 Dockerfile：平台在 deploy/ 生成构建件，prod 的 build 指向它。"""
    root = tmp_path
    (root / "backend").mkdir()
    (root / "backend" / "pom.xml").write_text("<project/>", encoding="utf-8")
    (root / "backend" / "src").mkdir()
    (root / "frontend").mkdir()
    (root / "frontend" / "package.json").write_text('{"dependencies": {"vite": "^5.2.0"}}',
                                                    encoding="utf-8")
    services = [DRAFT["services"][0],
                {**DRAFT["services"][1], "runtime": "jvm",
                 "command": "mvn -B spring-boot:run"}]
    m = manifest(services=services)
    compose_imported.write_build_assets(root, m)
    deploy = root / "deploy"
    assert (deploy / "Dockerfile.backend").is_file()
    assert (deploy / "Dockerfile.frontend").is_file()
    assert "proxy_pass http://backend:8000" in (deploy / "nginx.frontend.conf").read_text(
        encoding="utf-8")
    assert "maven.aliyun.com" in (deploy / "maven-settings.xml").read_text(encoding="utf-8")

    doc = yaml.safe_load(compose.render_prod_compose(m, root=root))
    assert doc["services"]["backend"]["build"] == {
        "context": "..", "dockerfile": "deploy/Dockerfile.backend"}
    assert doc["services"]["frontend"]["build"] == {
        "context": "..", "dockerfile": "deploy/Dockerfile.frontend"}
    dev = yaml.safe_load(compose.render_dev_compose(m, root=root))
    assert any("deploy/maven-settings.xml:/root/.m2/settings.xml:ro" in v
               for v in dev["services"]["backend"]["volumes"])
