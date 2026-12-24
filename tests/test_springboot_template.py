# tests/test_springboot_template.py
"""大型应用栈模板的渲染体检：整棵目录树必须能被 scaffold 渲染成可运行的应用工程。

与 tests/test_scaffold.py 的分工：那边管「渲染器 + 单栈接线」的行为细节（含 A6 的双轨内容断言），
这边管整棵树的形状与端到产物契约——模板缺文件、混进构建产物、占位符没被替换，都在这里红。
"""
import hashlib
import json
import re
from pathlib import Path
import pytest
from app.deploy import scaffold

TEMPLATE = Path(__file__).resolve().parents[1] / "app" / "templates" / "vue3-springboot"
MAPPING = {"SLUG": "bigapp", "APP_NAME": "大型应用", "DEV_PORT": "8211", "PROD_PORT": "8210",
           "DEV_DB": "bigapp_dev", "PROD_DB": "bigapp_prod", "TODAY": "20260922"}
PKG = Path("com") / "zerocode" / "app"

# 参考工程基线的 favicon（frontend/public/favicon.ico）指纹。
# 刻意 pin 哈希而不是去读 D:/.../base-pro：平台测试不能依赖仓库之外的目录，
# 否则换台机器就静默 skip，而「二进制有没有被当文本重新编码」这件事恰恰只在 CI 上才容易暴露。
FAVICON = Path("frontend") / "public" / "favicon.ico"
FAVICON_SHA256 = "e7773a393ad260e7d434e37dc57501207880984e8e313a1afa8e73c77c6f3821"

# 平台占位符形态：大写字母开头的键名（与 scaffold.RESIDUE 同口径）。
# 不能简单断言 `b"{{" not in ...`：Vue 插值 `{{ appTitle }}` 本来就该活到产物里（见 Task A3b），
# 那样写会把产品形态判成残留。字节版（不是 str 版）才能连着二进制文件一起扫。
RESIDUE = re.compile(rb"\{\{\s*[A-Z][A-Z0-9_]*\s*\}\}")

# 杂物清单：构建产物与本机残留会随**每一个**生成的应用一起分发，藏在任意一层都同样有害，
# 所以判据是「整棵树 rglob」而不是钉 backend/、frontend/ 两个固定子路径（钉法会漏掉
# backend/src/main/java/... /target 这类深层命中）。刻意不收 .mvn——maven wrapper 是合法件。
JUNK_DIRS = {"target", "node_modules", "dist", "logs", ".idea", ".vscode", ".scratch"}
JUNK_FILES = {".env", ".DS_Store", "Thumbs.db"}     # .env：密钥只能由平台注入，模板里留一份即泄漏
JUNK_SUFFIXES = {".tsbuildinfo", ".pyc"}             # vue-tsc / python 增量构建缓存


def _junk(tree: Path):
    bad = []
    for p in sorted(tree.rglob("*")):
        rel = str(p.relative_to(tree))
        if p.is_dir() and p.name in JUNK_DIRS:
            bad.append(rel)
        elif p.is_file() and (p.name in JUNK_FILES or p.suffix in JUNK_SUFFIXES):
            bad.append(rel)
    return bad


# 作者用户名 / 参考工程名。尾词边界按各自的误伤风险分别定，不一刀切：
#   · base-pro 不收尾会误伤 base-production、base-prod 这类正常词；
#   · leerysink 不会与合法标识符共前缀，反倒 `leerysink123` 这种带后缀的写法是真会漏的，
#     给它加 \b 等于放水。
FOREIGN = (r"\bleerysink", r"\bbase-pro\b")


def _render(tmp_path):
    out = tmp_path / "app"
    scaffold.render(TEMPLATE, out, MAPPING)
    return out


def test_template_shape():
    """模板里不许有构建产物与临时物：它们会随每个生成的应用一起分发。"""
    assert (TEMPLATE / "backend" / "pom.xml").is_file()
    assert (TEMPLATE / "frontend" / "src" / "main.ts").is_file()
    assert (TEMPLATE / "schema" / "schema.sql").is_file()
    assert (TEMPLATE / "sqlchange").is_dir()
    assert _junk(TEMPLATE) == []
    assert not (TEMPLATE / "frontend" / "vite.config.js").exists()      # vue-tsc 产物不带（A5b）
    # 环境差异走平台注入的环境变量，不留第二份 profile 文件
    assert not (TEMPLATE / "backend" / "src" / "main" / "resources" / "application-dev.yml").exists()


def test_template_prod_build_has_no_typecheck_gate():
    """大型栈的 prod 构建不做类型检查（ADR-0036）：与 vue3-fastapi 栈对齐。

    这里曾是 `vue-tsc -b && vite build`，于是类型错误第一次暴露就在整条链最贵的那一步——
    dev 是裸 vite 全程不检查，一到发布就整次镜像构建作废。把断言装回来等于重新上那道闸门。
    `vue-tsc` 仍留在 devDependencies：想自查随时 `npx vue-tsc -b`，从 package.json 删依赖会
    让它与 package-lock.json 失配，`npm ci` 当场红。
    """
    pkg = json.loads((TEMPLATE / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert pkg["scripts"]["build"] == "vite build"
    assert pkg["scripts"]["dev"] == "vite"
    assert "vue-tsc" in pkg["devDependencies"]


def test_render_has_no_residue_and_no_foreign_brand(tmp_path):
    out = _render(tmp_path)
    for p in out.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(out)
        assert not RESIDUE.search(p.read_bytes()), rel                  # 字节扫，二进制文件也不放过
        text = p.read_text(encoding="utf-8", errors="replace")
        for foreign in FOREIGN:
            assert re.search(foreign, text) is None, (rel, foreign)


def test_guards_are_not_vacuous(tmp_path):
    """自证：把每类杂物各种一个在深层目录里，扫描必须全数报出来。

    没有这条，`_junk(TEMPLATE) == []` 与 FOREIGN 判据都可能悄悄退化成永真（清单写错、
    正则不匹配），而模板干净时它们本来就该是绿的——绿得没有信息量。
    """
    (tmp_path / "backend" / "src" / "main" / "java" / "target").mkdir(parents=True)
    (tmp_path / "backend" / "Dockerfile.tsbuildinfo").write_text("x", encoding="utf-8")
    (tmp_path / ".env").write_text("JWT_SECRET=leaked", encoding="utf-8")
    (tmp_path / "frontend" / "public" / ".DS_Store").parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "frontend" / "public" / ".DS_Store").write_text("x", encoding="utf-8")
    caught = _junk(tmp_path)
    assert len(caught) == 4, caught
    # 同时确认它不误伤：正常文件与 base-production 这种词都得放行
    (tmp_path / "frontend" / "src" / "main.ts").parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "frontend" / "src" / "main.ts").write_text("// base-production registry\n", encoding="utf-8")
    assert len(_junk(tmp_path)) == 4
    text = (tmp_path / "frontend" / "src" / "main.ts").read_text(encoding="utf-8")
    assert [f for f in FOREIGN if re.search(f, text)] == []
    assert re.search(FOREIGN[0], "user leerysink123 did it") is not None


def test_render_replaces_coordicates_and_title(tmp_path):
    out = _render(tmp_path)
    pom = (out / "backend" / "pom.xml").read_text(encoding="utf-8")
    assert "<artifactId>bigapp</artifactId>" in pom and "<name>大型应用</name>" in pom
    assert "spring-boot-starter-actuator" in pom and "3.2.5" in pom     # 探针依赖 + 版本锁定
    assert "com.zerocode.app" in (out / "backend" / "src" / "main" / "java" / PKG /
                                  "BaseApplication.java").read_text(encoding="utf-8")
    assert "大型应用" in (out / "frontend" / "index.html").read_text(encoding="utf-8")
    readme = (out / "README.md").read_text(encoding="utf-8")
    assert "http://localhost:8211" in readme and "bigapp_dev" in readme
    assert "大型应用" in readme and "bigapp" in readme                  # 三处占位都要落地


def test_render_keeps_favicon_byte_identical(tmp_path):
    """二进制资源走字节 copy（Task A1）：既不能与基线指纹漂移，也不能在渲染时被重新编码。"""
    raw = (TEMPLATE / FAVICON).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == FAVICON_SHA256, "模板图标与参考基线已非同一文件"
    out = _render(tmp_path)
    assert (out / FAVICON).read_bytes() == raw


def test_render_ships_rbac_seed_and_no_demo_notes_seed(tmp_path):
    """Task A2 的实战面：本栈数据轨只有 RBAC 基线，平台不得追加 demo_notes 种子。

    双轨的内容细节由 test_scaffold.py 那边钉，这里只确认渲染管线的组合结果没走偏。
    """
    out = _render(tmp_path)
    assert sorted(p.name for p in (out / "sqlchange").glob("*.sql")) == ["D20260101_01_rbac_seed.sql"]
    seed = (out / "sqlchange" / "D20260101_01_rbac_seed.sql").read_text(encoding="utf-8")
    assert "INSERT INTO sys_menu" in seed and "setval(" in seed and "demo_notes" not in seed
    # 个人中心只从右上角头像进入：种子不得再生成侧栏菜单行，否则菜单树会多出一项
    assert "'/profile'" not in seed
    snap = (out / "schema" / "schema.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS sys_user" in snap
    assert "schema_history" not in snap and "INSERT" not in snap.upper()


def test_template_wiring_targets_compose_service_names(tmp_path):
    """接线必须指向 compose 服务名而不是 localhost：容器里两者含义完全不同。"""
    out = _render(tmp_path)
    vite = (out / "frontend" / "vite.config.ts").read_text(encoding="utf-8")
    assert "http://backend:8080" in vite and "port: 5173" in vite and "8082" not in vite
    ng = (out / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    assert "proxy_pass http://backend:8080" in ng and "try_files" in ng
    assert "client_max_body_size 50m" in ng                             # 与 multipart 上限对齐（A4）
    assert re.search(r"^COPY nginx\.conf /etc/nginx/conf\.d/default\.conf$",
                     (out / "frontend" / "Dockerfile").read_text(encoding="utf-8"), re.M)
    dk = (out / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "maven:3.9-eclipse-temurin-17" in dk and "--mount=type=cache,target=/root/.m2" in dk
    y = (out / "backend" / "src" / "main" / "resources" / "application.yml").read_text(encoding="utf-8")
    for env in ("SPRING_DATASOURCE_URL", "SPRING_DATASOURCE_USERNAME", "SPRING_DATASOURCE_PASSWORD",
                "SPRING_DATA_REDIS_HOST", "SPRING_DATA_REDIS_PASSWORD", "JWT_SECRET", "UPLOAD_DIR"):
        assert "${%s}" % env in y, env                                  # 一个都不许写死
    assert "base-path: /" in y and "include: health" in y               # 探针收敛成 /api/health
    sec = (out / "backend" / "src" / "main" / "java" / PKG / "config" /
           "SecurityConfig.java").read_text(encoding="utf-8")
    assert '"/health"' in sec                                            # 不放行则发布体检必挂


RESOURCE_SUFFIXES = {".ico", ".png", ".jpg", ".jpeg", ".gif", ".woff", ".woff2",
                     ".ttf", ".eot", ".jar"}


def test_template_files_are_strict_utf8_or_known_resource():
    """收口 A1 的盲区：渲染器对解不出 UTF-8 的文件只搬字节（A1），所以错编码的文本
    （GBK/UTF-16）会被静默原样复制、占位符永远不替换——模板侧只允许「严格 UTF-8 文本」
    与「已知资源扩展名」两类，第三条路直接红。（A1 的 `_render_file` docstring 指名依赖本测试）
    """
    offenders = []
    for p in sorted(TEMPLATE.rglob("*")):
        if not p.is_file():
            continue
        rel = str(p.relative_to(TEMPLATE))
        raw = p.read_bytes()
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            if p.suffix.lower() not in RESOURCE_SUFFIXES:
                offenders.append(f"{rel}：非 UTF-8 且不是已知资源件")
            elif b"{{" in raw:
                offenders.append(f"{rel}：资源件里含 {{{{ 字节，渲染器不会替换它")
    assert offenders == []


# ---------- 前端用例基建（run_check 的 frontend_test 档，规格 2026-12-24 / ADR-0098）----------

def test_springboot_frontend_ships_vitest_infra():
    """`frontend_test` 的三条前置随模板交付：test 脚本、vitest 2.x 依赖、一条真断言的样板。

    `frontend/Dockerfile` 用的是 `npm ci`，所以锁文件必须同步带上这几个 devDeps——否则 prod 镜像
    构建当场红在「package.json 与 package-lock.json 不匹配」，而自检档根本跑不到那一步。
    """
    pkg = json.loads((TEMPLATE / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert pkg["scripts"]["test"] == "vitest run"
    dev = pkg["devDependencies"]
    assert dev["vitest"].startswith("^2"), dev["vitest"]          # Node 20 装得上（ADR-0095 同条）
    assert dev["@vue/test-utils"].startswith("^2"), dev["@vue/test-utils"]
    assert "happy-dom" in dev, sorted(dev)
    lock = json.loads((TEMPLATE / "frontend" / "package-lock.json").read_text(encoding="utf-8"))
    for dep in ("vitest", "@vue/test-utils", "happy-dom"):
        assert f"node_modules/{dep}" in lock["packages"], dep
    vite = (TEMPLATE / "frontend" / "vite.config.ts").read_text(encoding="utf-8")
    assert "environment: 'happy-dom'" in vite


def test_springboot_ships_both_sample_specs():
    """TS 栈随模板交付两条样板，缺一不可，各钉一件事（spec §2.3 / US-04）。

    - `views/403/index.spec.ts`：真挂载 + mock `vue-router` + 断言跳转——证明 happy-dom 与
      `@vue/test-utils` 在本栈可用。本栈首页 `App.vue` 只有 `router-view`，拿它当样板只会
      产出一条空断言，所以样板钉在 403 页上。
    - `utils/menuPath.spec.ts`：纯逻辑红线（菜单路径拼接是侧边栏与守卫的同一口径），
      且被 `vue-tsc` 覆盖——类型必须是真类型，写 `any` 会让 frontend_typecheck 与
      frontend_test 给出互相矛盾的结论。

    判据刻意「两条都要」：只留逻辑那条，等于把「前端组件用例能不能跑」这件事重新变成未验。
    """
    fe = TEMPLATE / "frontend" / "src"

    comp = fe / "views" / "403" / "index.spec.ts"
    assert comp.is_file()
    csrc = comp.read_text(encoding="utf-8")
    for anchor in ("mount(Forbidden", "vi.mock('vue-router'", "expect(w.text()).toContain(",
                   "expect(push).toHaveBeenCalledWith('/dashboard')"):
        assert anchor in csrc, anchor

    logic = fe / "utils" / "menuPath.spec.ts"
    assert logic.is_file()
    lsrc = logic.read_text(encoding="utf-8")
    assert "import type { MenuItem } from '@/store/user'" in lsrc
    assert ": MenuItem" in lsrc and "any" not in lsrc
    assert "expect(" in lsrc and "not.toThrow" in lsrc
