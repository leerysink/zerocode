# tests/test_zipguard.py
"""导入包守卫（票 002 / 规格 US-02）。

两类处置的**共同不变式是「都不静默丢弃」**：拒收要列名，跳过也要在报告里列名。
`.env` 被悄悄丢掉会交付一个连不上库的应用，`node_modules` 被当成越界而拒收整包是把
清理成本推给用户——两件事都必须可见，但只有前者值得拒收。
"""
import io
import os
import stat
import zipfile

import pytest

from app.deploy.errors import DeployError
from app.importer import zipguard


def make_zip(entries, *, symlink_names=(), dirs=()):
    """entries: {路径: 字节}；symlink_names 走 external_attr 造符号链接条目。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in entries.items():
            zi = zipfile.ZipInfo(name)
            zi.external_attr = 0o644 << 16
            z.writestr(zi, data)
        for name in symlink_names:
            zi = zipfile.ZipInfo(name)
            zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(zi, "../etc/passwd")
        for name in dirs:
            z.writestr(zipfile.ZipInfo(name), b"")
    buf.seek(0)
    return buf


def test_extracts_a_normal_tree(tmp_path):
    dest = tmp_path / "out"
    report = zipguard.extract(make_zip({"frontend/package.json": b"{}", "backend/main.py": b"x"}),
                              dest)
    assert (dest / "frontend" / "package.json").is_file()
    assert (dest / "backend" / "main.py").is_file()
    assert report["files"] == 2
    assert report["skipped"] == []


@pytest.mark.parametrize("bad", ["/etc/passwd", "../escape.txt", "a/../../b.txt",
                                 "C:/Windows/win.ini", "a/\\..\\b.txt"])
def test_rejects_path_traversal(tmp_path, bad):
    """越界一律拒收，且消息里要点名是哪一条。

    比对前先归一分隔符：zipfile 在 Windows 上写条目时就把 `\\` 存成了 `/`，
    拿 Python 字面量逐字符比会测到 zipfile 的规范化行为，而不是守卫本身。
    """
    with pytest.raises(DeployError) as ei:
        zipguard.extract(make_zip({bad: b"x"}), tmp_path / "out")
    assert bad.replace("\\", "/") in str(ei.value).replace("\\", "/")
    assert not (tmp_path / "out" / "out.txt").exists()


def test_rejects_symlink_entry(tmp_path):
    with pytest.raises(DeployError) as ei:
        zipguard.extract(make_zip({"app/main.py": b"x"}, symlink_names=("app/link",)),
                         tmp_path / "out")
    assert "app/link" in str(ei.value)
    assert "符号链接" in str(ei.value)


@pytest.mark.parametrize("path", ["deploy/prod-compose.yml", "deploy/.env", "app.json",
                                  "releases/b1/schema.sql"])
def test_reserved_platform_names_are_skipped_and_reported(tmp_path, path):
    """顶层 app.json / deploy/ / releases/ 是平台保留名：不落地，但必须报出来。

    拒收整包与静默丢掉都不对——外部项目里带 `app.json`（Electron）或 `deploy/`（运维脚本）
    很常见，拒收是把改名成本推给用户；不报就是交付一个少了文件的工程。
    """
    report = zipguard.extract(make_zip({"backend/main.py": b"x", path: b"{}"}),
                              tmp_path / "out")
    assert not (tmp_path / "out" / path).exists()
    hit = [s for s in report["skipped"] if s["path"] == path]
    assert hit and hit[0]["kind"] == "reserved", report["skipped"]


def test_nested_deploy_is_not_the_reserved_one(tmp_path):
    """只有顶层 deploy/ 才是平台保留区；frontend/deploy/ 是项目自己的目录。"""
    zipguard.extract(make_zip({"frontend/deploy/nginx.conf": b"x"}), tmp_path / "out")
    assert (tmp_path / "out" / "frontend" / "deploy" / "nginx.conf").is_file()


def test_rejects_declared_total_over_limit(tmp_path, monkeypatch):
    """按**解压后体积**拦，不是按压缩包大小——zip 炸弹的压缩比能到三个数量级。"""
    monkeypatch.setattr(zipguard, "MAX_TOTAL_BYTES", 1024)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        zi = zipfile.ZipInfo("big.bin")
        zi.external_attr = 0o644 << 16
        z.writestr(zi, b"0" * 4096)
    buf.seek(0)
    with pytest.raises(DeployError) as ei:
        zipguard.extract(buf, tmp_path / "out")
    assert "体积" in str(ei.value)


def test_rejected_zip_leaves_no_partial_files(tmp_path):
    """半途拒收不许留下一棵残树：探测用临时目录，但残树会让「修好再传一次」看到脏状态。"""
    with pytest.raises(DeployError):
        zipguard.extract(make_zip({"backend/main.py": b"x", "../escape.txt": b"y"}),
                         tmp_path / "out")
    out = tmp_path / "out"
    assert not out.exists() or not list(out.rglob("*"))


def test_rejects_too_many_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(zipguard, "MAX_FILE_COUNT", 3)
    entries = {f"d{i}.txt": b"x" for i in range(4)}
    with pytest.raises(DeployError) as ei:
        zipguard.extract(make_zip(entries), tmp_path / "out")
    assert "数量" in str(ei.value)


@pytest.mark.parametrize("path", ["node_modules/left-pad/index.js", "app/.git/config",
                                  "backend/target/classes/A.class", "frontend/dist/index.js",
                                  "app/__pycache__/main.cpython-312.pyc", "app/.venv/pyvenv.cfg",
                                  "frontend/.next/build-manifest.json", "__MACOSX/._main.py"])
def test_skips_build_artifacts_and_reports_them(tmp_path, path):
    """构建产物跳过而非拒收，但必须**出现在报告里**——否则用户不知道少导了什么。"""
    report = zipguard.extract(make_zip({"backend/main.py": b"x", path: b"junk"}),
                              tmp_path / "out")
    assert not (tmp_path / "out" / path).exists()
    assert [s["path"] for s in report["skipped"]] == [path]
    assert report["skipped"][0]["kind"] == "artifact"
    assert report["files"] == 1


@pytest.mark.parametrize("path", [".env", "backend/.env", "app/.env.production",
                                  "secrets/id_ed25519", "certs/server.pem", "app/secrets.key",
                                  ".npmrc"])
def test_skips_credentials_and_says_where_to_put_them(tmp_path, path):
    report = zipguard.extract(make_zip({"backend/main.py": b"x", path: b"SECRET=1"}),
                              tmp_path / "out")
    assert not (tmp_path / "out" / path).exists()
    hit = [s for s in report["skipped"] if s["path"] == path]
    assert hit and hit[0]["kind"] == "secret", report["skipped"]
    assert "环境变量" in hit[0]["reason"]


@pytest.mark.parametrize("path", [".env.example", "backend/.env.sample", "app/.env.template",
                                  "deploy.md", "public/env.js"])
def test_env_templates_are_not_credentials(tmp_path, path):
    """.env.example 是要给人看的模板，当凭据丢掉会让用户不知道该填什么。"""
    zipguard.extract(make_zip({path: b"DB_HOST="}), tmp_path / "out")
    assert (tmp_path / "out" / path).is_file()


def test_empty_zip_is_not_an_error(tmp_path):
    report = zipguard.extract(make_zip({}), tmp_path / "out")
    assert report["files"] == 0 and report["skipped"] == []


def test_directory_entries_create_dirs_without_counting_as_files(tmp_path):
    """zip 里目录是「名字以 / 结尾」的条目：要建目录，但不算进文件数与体积。"""
    report = zipguard.extract(make_zip({"src/": b"", "src/main.py": b"x"}), tmp_path / "out")
    assert (tmp_path / "out" / "src").is_dir()
    assert (tmp_path / "out" / "src" / "main.py").is_file()
    assert report["files"] == 1


def test_single_root_prefix_detection():
    """单层包裹：Windows 右键压缩 / GitHub 下载都长这样；根上有散文件就不算包裹。"""
    assert zipguard.single_root_prefix(
        make_zip({"proj/a.txt": b"1", "proj/sub/b.txt": b"2"})) == "proj/"
    assert zipguard.single_root_prefix(
        make_zip({"proj/": b"", "proj/a.txt": b"1"})) == "proj/"
    assert zipguard.single_root_prefix(make_zip({"README.md": b"x", "src/a.py": b"y"})) == ""
    assert zipguard.single_root_prefix(make_zip({"a/x.txt": b"1", "b/y.txt": b"2"})) == ""
    assert zipguard.single_root_prefix(make_zip({})) == ""


def test_strip_prefix_keeps_reserved_names_out_of_project_root(tmp_path):
    """剥掉包裹层后，包内工程根的 app.json / deploy/ 仍按平台保留名跳过并报告。

    不剥的话它们会落进工程根、覆盖平台生成的清单与 compose——导入的「能落地」问题，
    而不仅是路径好不好看。
    """
    buf = make_zip({"proj/app.json": b"{}", "proj/deploy/prod-compose.yml": b"x",
                    "proj/backend/main.py": b"y"})
    report = zipguard.extract(buf, tmp_path / "out", strip_prefix="proj/")
    assert (tmp_path / "out" / "backend" / "main.py").is_file()
    assert not (tmp_path / "out" / "app.json").exists()
    assert not (tmp_path / "out" / "deploy").exists()
    kinds = {s["path"]: s["kind"] for s in report["skipped"]}
    assert kinds == {"app.json": "reserved", "deploy/prod-compose.yml": "reserved"}
