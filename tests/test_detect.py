# tests/test_detect.py
"""导入清单自动探测（票 002）。

探测输出刻意与 `zc-app/2` 清单**同键名**：草稿经用户确认后要原样喂给 `manifest_from_v2`，
中间隔一层键名翻译就会变成「探测说的和清单记的不是一回事」那种最难查的漂移。
"""
import json
from pathlib import Path

import pytest

from app.deploy.manifest import manifest_from_v2, validate
from app.importer import detect

# 前端探测的最小事实：vite + 一个 index.html + scripts.dev
VITE_PKG = {"name": "ui", "scripts": {"dev": "vite --port 5173", "build": "vite build"},
            "dependencies": {"vue": "^3.5.0", "ant-design-vue": "^4.2.0"},
            "devDependencies": {"vite": "^8.0.0"}}
FASTAPI_REQ = "fastapi==0.115.0\nuvicorn[standard]==0.30.0\nSQLAlchemy==2.0.30\n"
SPRING_POM = """<project>
  <artifactId>user-service</artifactId>
  <dependencies><dependency>
    <groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId>
  </dependency></dependencies>
  <build><plugins><plugin>
    <groupId>org.springframework.boot</groupId><artifactId>spring-boot-maven-plugin</artifactId>
  </plugin></plugins></build>
</project>
"""


def w(root: Path, rel: str, content: str = ""):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, dict):
        p.write_text(json.dumps(content), encoding="utf-8")
    else:
        p.write_text(content, encoding="utf-8")
    return p


@pytest.fixture
def fe_be(tmp_path):
    """最常见的形状：一个 Vue 前端 + 一个 FastAPI 后端。"""
    w(tmp_path, "frontend/package.json", VITE_PKG)
    w(tmp_path, "frontend/index.html", "<html></html>")
    w(tmp_path, "frontend/src/main.js", "console.log(1)")
    w(tmp_path, "backend/requirements.txt", FASTAPI_REQ)
    w(tmp_path, "backend/app/main.py", "from fastapi import FastAPI")
    return tmp_path


def test_detects_two_services_and_picks_the_frontend_as_entry(fe_be):
    draft = detect.detect(fe_be)
    names = [s["name"] for s in draft["services"]]
    assert set(names) == {"frontend", "backend"}
    exposed = [s["name"] for s in draft["services"] if s["expose"]]
    assert exposed == ["frontend"]


def test_draft_uses_manifest_key_names(fe_be):
    """键名必须与清单一致：`name/context/expose/build/container_port/dev_mode/health/env`。"""
    draft = detect.detect(fe_be)
    assert set(draft) == {"services", "infra", "sql", "notes"}
    for s in draft["services"]:
        assert "name" in s and "context" in s and "dev_mode" in s


def test_draft_is_directly_validatable(fe_be):
    """探测产物要能直接过 001 的清单校验——否则「确认草稿」这一步没有意义。"""
    draft = detect.detect(fe_be)
    m = manifest_from_v2({"schema": "zc-app/2", "slug": "demo", "name": "演示",
                          "ports": {"prod": 8210, "dev": 8211}, "services": draft["services"],
                          "infra": draft["infra"]})
    assert validate(m) == []


def test_python_backend_gets_mount_dev_and_its_default_port(fe_be):
    be = next(s for s in detect.detect(fe_be)["services"] if s["name"] == "backend")
    assert be["container_port"] == 8000
    assert be["dev_mode"] == "mount"
    # 后端入口文件与 ASGI 变量名无法可靠推断：必须标出来让人确认，不许假装知道
    assert "command" in be["needs_confirm"]


def test_spring_boot_backend_is_detected(tmp_path):
    w(tmp_path, "backend/pom.xml", SPRING_POM)
    w(tmp_path, "backend/src/main/java/App.java", "class App {}")
    be = next(s for s in detect.detect(tmp_path)["services"] if s["name"] == "backend")
    assert be["container_port"] == 8080
    assert be["dev_mode"] == "mount"
    assert "mvn" in be["command"]


def test_dockerfile_expose_beats_framework_default(tmp_path):
    w(tmp_path, "server/Dockerfile", "FROM openjdk:17\nEXPOSE 9090\nCMD [\"java\", \"-jar\", \"a.jar\"]\n")
    s = next(x for x in detect.detect(tmp_path)["services"] if x["name"] == "server")
    assert s["container_port"] == 9090
    assert "container_port" not in s["needs_confirm"]
    # 有 Dockerfile 却认不出语言：构建方式确定，运行细节仍要确认
    assert s["build"] == "dockerfile"


def test_multi_module_maven_becomes_several_services(tmp_path):
    """Spring Cloud 的形状：父 pom 列 modules，每个模块各自一个服务（ADR-0078）。"""
    w(tmp_path, "pom.xml", "<project><modules>"
                          "<module>gateway</module><module>user</module><module>common</module>"
                          "</modules></project>")
    for m, port in (("gateway", "8080"), ("user", "8081")):
        w(tmp_path, f"{m}/pom.xml", SPRING_POM)
        w(tmp_path, f"{m}/src/main/java/A.java", "class A {}")
    w(tmp_path, "common/pom.xml", "<project><artifactId>common</artifactId></project>")
    w(tmp_path, "common/src/main/java/B.java", "class B {}")

    draft = detect.detect(tmp_path)
    names = {s["name"] for s in draft["services"]}
    assert {"gateway", "user"} <= names
    assert "common" not in names          # 没有可运行标志的纯依赖模块不当服务
    assert len([s for s in draft["services"] if s["expose"]]) == 1


def test_only_one_entry_when_two_backends_and_no_frontend(tmp_path):
    """认不出入口时仍要给出恰好一个，并把它标成待确认——校验要求入口唯一。"""
    w(tmp_path, "api/Dockerfile", "FROM node:20\nEXPOSE 3001\n")
    w(tmp_path, "worker/Dockerfile", "FROM python:3.12\nEXPOSE 3002\n")
    draft = detect.detect(tmp_path)
    exposed = [s["name"] for s in draft["services"] if s["expose"]]
    assert len(exposed) == 1
    assert any("入口" in n for n in draft["notes"]), draft["notes"]


def test_sql_files_are_listed_as_information_only(tmp_path):
    w(tmp_path, "backend/requirements.txt", FASTAPI_REQ)
    w(tmp_path, "db/init.sql", "CREATE TABLE t (id int);")
    w(tmp_path, "sql/seed.sql", "INSERT INTO t VALUES (1);")
    w(tmp_path, "node_modules/junk/x.sql", "DROP TABLE t;")     # 产物目录里的不算
    w(tmp_path, "backend/migrations/0001_x.sql", "ALTER TABLE t ADD COLUMN c int;")
    draft = detect.detect(tmp_path)
    found = draft["sql"]
    paths = {s["path"] for s in found}
    assert {"db/init.sql", "sql/seed.sql"} <= paths
    assert not any(p.startswith("node_modules/") for p in paths)
    assert all("bytes" in s for s in found)
    # 语义半边（ADR-0083）：只报「包里有哪些」，不给「选一个去执行」——
    # 让用户以为选了就会建表，比整段不列更糟。
    assert any("不会自动执行" in n for n in draft["notes"]), draft["notes"]
    assert not any("请选择" in n and ".sql" in n for n in draft["notes"]), draft["notes"]


def test_redis_usage_proposes_an_infra_container(tmp_path):
    w(tmp_path, "backend/requirements.txt", FASTAPI_REQ + "redis==5.0.0\n")
    draft = detect.detect(tmp_path)
    assert [i["name"] for i in draft["infra"]] == ["appredis"]
    assert draft["infra"][0]["image"] == "redis:7-alpine"
    assert draft["infra"][0]["needs_confirm"]


def test_empty_dir_reports_instead_of_crashing(tmp_path):
    draft = detect.detect(tmp_path)
    assert draft["services"] == []
    assert any("服务" in n for n in draft["notes"])


def test_ignored_dirs_are_not_service_candidates(tmp_path):
    w(tmp_path, "node_modules/left-pad/package.json", {"name": "left-pad"})
    w(tmp_path, "frontend/dist/package.json", {"name": "built"})
    draft = detect.detect(tmp_path)
    assert draft["services"] == []


def test_root_level_project_is_a_single_service(tmp_path):
    """单工程仓库（根目录就是应用），不是「找不到服务」。"""
    w(tmp_path, "package.json", {"name": "solo", "scripts": {"dev": "node server.js"},
                                 "dependencies": {"express": "^5.0.0"}})
    w(tmp_path, "server.js", "const e=require('express')")
    draft = detect.detect(tmp_path)
    assert [s["context"] for s in draft["services"]] == ["."]
    assert draft["services"][0]["container_port"] == 3000


def test_spring_server_port_is_read_from_application_yml(tmp_path):
    """后端真实监听端口写在 application.yml 里就按它来，而不是默认 8080：
    后续的 localhost 代理桥与 prod nginx 反代都靠这个数。"""
    w(tmp_path, "backend/pom.xml", SPRING_POM)
    w(tmp_path, "backend/src/main/resources/application.yml",
      "server:\n  port: 8381\n  servlet:\n    context-path: /api\n\n"
      "spring:\n  datasource:\n    url: jdbc:mysql://localhost/x\n")
    be = next(s for s in detect.detect(tmp_path)["services"] if s["name"] == "backend")
    assert be["container_port"] == 8381
    assert be["dev_port"] == 8381
    assert "container_port" not in be["needs_confirm"]


def test_properties_style_server_port_is_read(tmp_path):
    w(tmp_path, "backend/pom.xml", SPRING_POM)
    w(tmp_path, "backend/src/main/resources/application.properties", "server.port=9001\n")
    be = next(s for s in detect.detect(tmp_path)["services"] if s["name"] == "backend")
    assert be["container_port"] == 9001


def test_tooling_only_package_json_is_not_a_service(tmp_path):
    """纯工具脚本包（如 pptx 生成器）：没有 dev/start、没有服务框架、没有 Dockerfile，
    不是可运行服务——把它当服务会让发布背上一次必挂的构建。"""
    w(tmp_path, "slides/package.json", {"name": "slides", "scripts": {"test": "echo"},
                                        "dependencies": {"pptxgenjs": "^4.0.0"}})
    w(tmp_path, "frontend/package.json", VITE_PKG)
    w(tmp_path, "frontend/index.html", "<html></html>")
    draft = detect.detect(tmp_path)
    assert {s["name"] for s in draft["services"]} == {"frontend"}
