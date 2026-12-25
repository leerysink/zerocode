# tests/test_store_packages.py
"""包 = 物理快照（不引用活目录）+ 只读 + 同 slug+version 不可覆盖。"""
import json
import pytest
from app.deploy.errors import DeployError
from app.store import packages


@pytest.fixture
def app_tree(tmp_path):
    """造一棵带地雷的应用目录：凭据、依赖、构建产物都不许进包。"""
    root = tmp_path / "apps" / "demo"
    for rel in ("backend/app/main.py", "backend/requirements.txt",
                "frontend/src/App.vue", "frontend/node_modules/dep/index.js",
                "frontend/dist/assets/a.js", "deploy/prod-compose.yml", "deploy/.env",
                "sqlchange/V20260920_01_init.sql", "sqlchange/V20260920_02_more.sql",
                # 数据轨环境段（ADR-0040）：锚点里是「dev/x.sql」这样的相对路径，出包要保住目录
                "sqlchange/dev/D20261104_01_demo.sql",
                "sqlchange/prod/D20261104_01_online.sql",
                # 大型栈 dev 预览就地跑 mvn 留下的：几百 MB 编译产物 + 一直在滚的日志
                "backend/target/classes/com/zerocode/app/BaseApplication.class",
                "backend/target/demo.jar", "backend/logs/spring.log",
                # 反向地雷：target / logs 都是业务通用词（目标管理、日志页面），不该被一起藏掉
                "frontend/src/views/target/Index.vue", "frontend/src/views/logs/Index.vue",
                # 裁定（B1c 后）：上传件算运行时数据，不进包也不进指纹
                "backend/uploads/2026/09/avatar.png",
                # HBuilderX 的打包产物：可重新生成，不该进包或参与 source_hash
                "frontend/mobile/unpackage/dist/build/app-plus/app.apk",
                # 工作区版本线（ADR-0099）：对象库既不该进包，也不该参与指纹
                ".git/HEAD", ".git/config", ".git/index", ".git/objects/ab/cdef1234567890",
                ".git/logs/HEAD", ".git/refs/heads/master"):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# {rel}\n", encoding="utf-8", newline="")
    (root / "app.json").write_text(json.dumps({"slug": "demo", "stack": "vue3-fastapi"}),
                                   encoding="utf-8")
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    return root


def _anchor():
    return [{"filename": "V20260920_01_init.sql", "checksum": None}]


def test_write_package_excludes_secrets_and_artifacts(tmp_path, app_tree):
    a = _anchor()
    a[0]["checksum"] = _md5(app_tree / "sqlchange" / "V20260920_01_init.sql")
    pkg = packages.write_package(
        out_root=tmp_path / "store", slug="demo", version="b1", app_root=app_tree,
        anchor=a, manifest_extra={"title": "演示", "stack": "vue3-fastapi"})
    files = {p.relative_to(pkg).as_posix() for p in pkg.rglob("*") if p.is_file()}
    assert "manifest.json" in files
    assert "sqlchange/V20260920_01_init.sql" in files
    assert "src/backend/app/main.py" in files
    assert not any(f.endswith(".env") for f in files), "凭据外泄：包里有 .env"
    assert not any("/deploy/" in f or f.startswith("deploy/") for f in files), "包里有 deploy/"
    assert not any("node_modules" in f for f in files)
    assert not any("/dist/" in f for f in files)
    # 两条都锚到 backend/ 下：写成 `"/target/" in f` 会连业务目录一起要（见下两条 in 断言）
    assert not any(f.startswith("src/backend/target/") for f in files), "包里有 maven 编译产物"
    assert not any(f.startswith("src/backend/logs/") for f in files), "包里有运行时日志"
    assert not any(f.startswith("src/backend/uploads/") for f in files), "上传件是运行时数据，不进包"
    assert not any("unpackage" in f for f in files), "HBuilderX 打包产物是生成物，不进包"
    assert "src/frontend/src/views/target/Index.vue" in files, "业务目录不该被裸名屏蔽"
    assert "src/frontend/src/views/logs/Index.vue" in files
    assert "sqlchange/V20260920_02_more.sql" not in files, "未应用的迁移不得进包"


def test_write_package_keeps_env_segment_paths(tmp_path, app_tree):
    """环境段锚点（ADR-0040）：filename 是相对路径 `dev/x.sql`，出包必须落进同名子目录。

    shutil.copy2 不建父目录——漏一次 mkdir 就是上架时「锚点文件缺失」这种看不出所以然的失败。
    """
    a = [{"filename": "dev/D20261104_01_demo.sql",
          "checksum": _md5(app_tree / "sqlchange" / "dev" / "D20261104_01_demo.sql")},
         {"filename": "prod/D20261104_01_online.sql",
          "checksum": _md5(app_tree / "sqlchange" / "prod" / "D20261104_01_online.sql")}]
    pkg = packages.write_package(
        out_root=tmp_path / "store", slug="demo", version="b1", app_root=app_tree,
        anchor=a, manifest_extra={"title": "演示", "stack": "vue3-fastapi"})
    files = {p.relative_to(pkg).as_posix() for p in pkg.rglob("*") if p.is_file()}
    assert {"sqlchange/dev/D20261104_01_demo.sql",
            "sqlchange/prod/D20261104_01_online.sql"} <= files
    assert json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))["anchor"] == a


def test_package_carries_dev_segment_even_though_anchor_is_prod_only(tmp_path, app_tree):
    """dev 段必须随包，但锚点取自 prod 库历史——它永远不会记 `dev/x.sql`，所以不能靠锚点带出去。

    ADR-0040 让买家 dev 库有和作者一样的示例数据（好上手），代价就是这段无锚点把关、原样进包；
    prod 段与公共段仍逐个校验存在性与 checksum，未应用的顶层文件照旧不进包。
    """
    a = _anchor_real(app_tree)      # 只有公共段的 V20260920_01_init.sql
    pkg = packages.write_package(
        out_root=tmp_path / "store", slug="demo", version="b1", app_root=app_tree,
        anchor=a, manifest_extra={"title": "演示", "stack": "vue3-fastapi"})
    files = {p.relative_to(pkg).as_posix() for p in pkg.rglob("*") if p.is_file()}
    assert "sqlchange/dev/D20261104_01_demo.sql" in files, "dev 段没随包：买家 dev 库拿不到示例数据"
    assert "sqlchange/prod/D20261104_01_online.sql" not in files   # 未进锚点的 prod 段仍被挡
    assert json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))["anchor"] == a


def test_package_is_immutable(tmp_path, app_tree):
    args = dict(out_root=tmp_path / "store", slug="demo", version="b1", app_root=app_tree,
                anchor=_anchor_real(app_tree), manifest_extra={"title": "演示", "stack": "vue3-fastapi"})
    first = packages.write_package(**args)
    (first / "sqlchange" / "V20260920_01_init.sql").write_text("-- 改了\n", encoding="utf-8")
    with pytest.raises(DeployError) as e:
        packages.write_package(**args)
    assert "已存在" in str(e.value)
    # 失败的第二趟不许把第一趟的包目录连带删掉
    assert first.is_dir()


def test_manifest_round_trip(tmp_path, app_tree):
    a = _anchor_real(app_tree)
    pkg = packages.write_package(
        out_root=tmp_path / "store", slug="demo", version="b1", app_root=app_tree,
        anchor=a, manifest_extra={"title": "演示", "stack": "vue3-fastapi"})
    m = packages.read_manifest(pkg)
    assert m["schema"] == "zc-release/1"
    assert m["slug"] == "demo" and m["version"] == "b1"
    assert m["anchor"] == a
    assert m["fingerprint"] == packages.manifest_fingerprint(a)
    assert pkg.is_dir() and not any(p.name.startswith("b1.tmp") for p in pkg.parent.iterdir()), \
        "临时目录必须被 rename 收掉"


def test_source_hash_sensitive_to_src_only(tmp_path, app_tree):
    h1 = packages.source_hash(app_tree)
    (app_tree / "backend" / "app" / "main.py").write_text("# changed\n", encoding="utf-8")
    assert packages.source_hash(app_tree) != h1
    h2 = packages.source_hash(app_tree)
    (app_tree / "deploy" / ".env").write_text("SECRET=x\n", encoding="utf-8")
    assert packages.source_hash(app_tree) == h2, "平台生成物变化不该算作分叉"


def test_source_hash_ignores_maven_build_churn(tmp_path, app_tree):
    """预览一次就重写一遍 target/：若算进 source_hash，分叉判定会每次预览后误报。"""
    h = packages.source_hash(app_tree)
    t = app_tree / "backend" / "target"
    (t / "new-classes").mkdir(parents=True)
    (t / "new-classes" / "More.class").write_text("# rebuilt\n", encoding="utf-8", newline="")
    (t / "demo.jar").write_text("# rebuilt jar\n", encoding="utf-8", newline="")
    (app_tree / "backend" / "logs" / "spring.log").write_text("# rolled\n", encoding="utf-8", newline="")
    assert packages.source_hash(app_tree) == h
    # 但真源码要算数：同一颗 target 旁的 backend 下改一个文件就必须变
    java = app_tree / "backend" / "src" / "main" / "java"
    java.mkdir(parents=True)
    (java / "App.java").write_text("// new\n", encoding="utf-8", newline="")
    assert packages.source_hash(app_tree) != h


def test_business_target_and_logs_dirs_stay_in_the_package(app_tree):
    """窄判据的对面：只钉死 backend/ 下那两个产物目录，不吃同名的业务目录。

    按裸名屏蔽会把作者的 src/views/target 静默排除出包与 source_hash——作者看到的是
    「包里没有这个页面」且改它不算分叉，比留几份编译产物进包严重得多。
    """
    rels = [rel for rel, _ in packages._iter_src(app_tree)]
    assert "frontend/src/views/target/Index.vue" in rels
    assert "frontend/src/views/logs/Index.vue" in rels
    assert not any(r.startswith("backend/target/") for r in rels)
    assert not any(r.startswith("backend/logs/") for r in rels)


def test_runtime_uploads_are_not_packaged_and_not_fingerprinted(app_tree):
    """用户裁定：backend/uploads/ 算运行时数据，不算应用内容。

    两个后果都要钉：不进包（安装者不被塞作者的示例图）与不进 source_hash（装完之后有人传一张图
    不该让下一次发布报成分叉）。但文件树照旧看得见它们（packages 与 files 两侧名单刻意不同形）。
    """
    rels = [rel for rel, _ in packages._iter_src(app_tree)]
    assert "backend/uploads/2026/09/avatar.png" not in rels
    h = packages.source_hash(app_tree)
    up = app_tree / "backend" / "uploads" / "2026" / "09"
    (up / "more.png").write_text("# new upload\n", encoding="utf-8", newline="")
    (up / "avatar.png").write_text("# replaced\n", encoding="utf-8", newline="")
    assert packages.source_hash(app_tree) == h, "上传不该让分叉判定误报"


def test_docs_are_process_artifacts_and_stay_out_of_the_package(app_tree):
    """ADR-0033：`docs/`（Agent 沉淀的需求决策与计划）是过程产物，与 README.md 同类。

    打包是黑名单制——新顶层目录不显式交代就**默认进包**，所以这条断言守的是
    「别把内部讨论发给装机者」；指纹同理：补一份 ADR 不该让下一次发布报成分叉。
    """
    for rel in ("docs/adr/0001-gate.md", "docs/specs/plan.md"):
        p = app_tree / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# 决策\n", encoding="utf-8", newline="")
    rels = [rel for rel, _ in packages._iter_src(app_tree)]
    assert not any(r.startswith("docs/") for r in rels), "包里有应用过程文档"
    assert "backend/app/main.py" in rels, "其余内容照旧进包"
    h = packages.source_hash(app_tree)
    (app_tree / "docs" / "adr" / "0002-more.md").write_text("# 又一版\n", encoding="utf-8", newline="")
    assert packages.source_hash(app_tree) == h, "补一份文档不该被判成分叉"


def test_git_objects_never_enter_the_package(app_tree):
    """工作区版本线（ADR-0099）：`.git/` 整棵是平台写的版本对象，不是应用内容。

    漏掉它的后果不是「包大了点」：`_iter_src` 用 `rglob("*")` 逐文件判定，而每轮自动提交都会
    写新对象与 reflog，于是 `source_hash` 每轮都变——下一次发布平白报「源码分叉」。
    """
    rels = [rel for rel, _ in packages._iter_src(app_tree)]
    assert not any(r.startswith(".git/") for r in rels), "包里有版本线对象库"


def test_source_hash_ignores_git_churn(app_tree):
    """自动提交前后指纹逐字相等——这才是「不误报分叉」的真判据。"""
    h = packages.source_hash(app_tree)
    git = app_tree / ".git"
    (git / "objects" / "cd" / "e789").parent.mkdir(parents=True, exist_ok=True)
    (git / "objects" / "cd" / "e789").write_text("# new commit\n", encoding="utf-8", newline="")
    (git / "logs" / "HEAD").write_text("# appended reflog\n", encoding="utf-8", newline="")
    (git / "index").write_text("# rewritten index\n", encoding="utf-8", newline="")
    assert packages.source_hash(app_tree) == h, "版本线自身的变化不该算作源码分叉"
    # 反向锚：源码变化仍要算数，否则上面那条是被「整体不指纹」蒙过去的假绿
    (app_tree / "backend" / "app" / "main.py").write_text("# changed\n", encoding="utf-8", newline="")
    assert packages.source_hash(app_tree) != h


def test_dotgit_lookalikes_stay_in_the_package(app_tree):
    """按名屏蔽只吃恰好 `.git`：`.gitlab-ci.yml`、`.gitkeep` 是作者文件，不能顺手藏掉。"""
    for rel in (".gitlab-ci.yml", "frontend/.gitkeep"):
        (app_tree / rel).write_text("# author file\n", encoding="utf-8", newline="")
    rels = [rel for rel, _ in packages._iter_src(app_tree)]
    assert ".gitlab-ci.yml" in rels and "frontend/.gitkeep" in rels


def _md5(p):
    from app.store.anchor import file_md5
    return file_md5(p)


def _anchor_real(app_tree):
    return [{"filename": "V20260920_01_init.sql",
             "checksum": _md5(app_tree / "sqlchange" / "V20260920_01_init.sql")}]
