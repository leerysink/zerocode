# tests/test_workspace_git_remote_service.py
"""版本线远端同步的服务接缝（票 004）：真 git + 本地 bare 仓当远端，不依赖外网 / DB / 容器。

覆盖：推送（首推/再推/非快进拒绝/推前快照/不写 .git/config/凭据只经环境注入）、推前扫描与二次确认、
同步状态（领先/落后/空远端/不可达）、仅快进拉取（快进/已最新/本地领先/分叉/脏工作区先快照/被拦凭据
拒绝）与错误分类。
"""
import base64
import subprocess

import pytest

from app.services import workspace_git as git


def _sh(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          encoding="utf-8", check=True).stdout.strip()


def _bare(tmp_path, name="remote.git"):
    p = tmp_path / name
    subprocess.run(["git", "init", "--bare", "-q", str(p)], check=True)
    return p


def _worktree(tmp_path, name="ws"):
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    (root / "app.json").write_text('{"slug": "demo"}', encoding="utf-8")
    (root / "src.txt").write_text("hello\n", encoding="utf-8", newline="")
    return root


def _external_push(remote, tmp_path, name="other", path="remote_new.txt", content="remote\n"):
    """另一份 clone 往远端推一条外部提交（模拟平台外改动）。"""
    clone = tmp_path / name
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    _sh(clone, "config", "user.email", "ext@example.com")
    _sh(clone, "config", "user.name", "external")
    (clone / path).write_text(content, encoding="utf-8", newline="")
    _sh(clone, "add", "-A")
    _sh(clone, "commit", "-q", "-m", f"external: {path}")
    _sh(clone, "push", "-q", "origin", "HEAD")
    return clone


def _refs(remote):
    return _sh(remote, "show-ref") if _has_refs(remote) else ""


def _has_refs(remote):
    return subprocess.run(["git", "-C", str(remote), "show-ref"],
                          capture_output=True).returncode == 0


async def test_push_creates_remote_branch_and_never_writes_local_remote_config(tmp_path):
    root = _worktree(tmp_path)
    remote = _bare(tmp_path)
    await git.ensure_repo(root)
    (root / "src.txt").write_text("v2\n", encoding="utf-8", newline="")
    await git.snapshot(root, kind="run", label="改一下")

    res = await git.push(root, remote.as_posix())
    assert res["ok"] is True and res["pushed"] is True
    branch = git._branch(root)
    assert branch
    assert _sh(remote, "rev-parse", "--verify", f"refs/heads/{branch}")
    assert "推送前快照" not in _sh(remote, "log", "-1", "--format=%s", branch)

    # 本地 .git/config 不写 remote（平台库才是唯一事实源）
    assert _sh(root, "remote", "-v") == ""
    assert "remote." not in _sh(root, "config", "--local", "--list")

    again = await git.push(root, remote.as_posix())
    assert again["ok"] is True and again.get("pushed") is False and again.get("reason") == "up-to-date"


async def test_push_non_fast_forward_rejected_and_remote_unchanged(tmp_path):
    root = _worktree(tmp_path)
    remote = _bare(tmp_path)
    await git.ensure_repo(root)
    assert (await git.push(root, remote.as_posix()))["ok"] is True

    _external_push(remote, tmp_path)
    before = _refs(remote)

    (root / "src.txt").write_text("local-change\n", encoding="utf-8", newline="")
    await git.snapshot(root, kind="run", label="本地改")
    res = await git.push(root, remote.as_posix())
    assert res["ok"] is False and res["code"] == "non_fast_forward"
    assert _refs(remote) == before, "绝不 force：被拒后远端 refs 一字不变"


async def test_push_snapshots_dirty_worktree_first(tmp_path):
    root = _worktree(tmp_path)
    remote = _bare(tmp_path)
    await git.ensure_repo(root)
    (root / "extra.txt").write_text("new\n", encoding="utf-8", newline="")

    res = await git.push(root, remote.as_posix())
    assert res["ok"] is True and res["pushed"] is True
    hist = await git.history(root)
    assert hist["commits"][0]["origin"] == "push"
    assert "推送前快照" in hist["commits"][0]["subject"]
    assert _sh(root, "status", "--porcelain") == ""
    assert "推送前快照" in _sh(remote, "log", "-1", "--format=%s", git._branch(root))


async def test_push_scan_warns_then_allows_confirm(tmp_path):
    root = _worktree(tmp_path)
    remote = _bare(tmp_path)
    # 基线不扫：把疑似凭据放进工作区再建仓库 → 它进了历史，由推前扫描兜底
    (root / "cfg.py").write_text('password = "SuperSecretValue123"\n', encoding="utf-8", newline="")
    await git.ensure_repo(root)

    res = await git.push(root, remote.as_posix())
    assert res["ok"] is False and res["code"] == "needs_confirm"
    assert res["blocked"] == ["cfg.py"]
    assert "SuperSecretValue123" not in str(res), "告警只给路径，不回传原文"
    assert _has_refs(remote) is False, "未确认前不得向外发任何数据"

    ok = await git.push(root, remote.as_posix(), confirm=True)
    assert ok["ok"] is True and ok["pushed"] is True
    assert _sh(remote, "rev-parse", "--verify", f"refs/heads/{git._branch(root)}")


async def test_remote_status_ahead_behind_and_empty_remote(tmp_path):
    root = _worktree(tmp_path)
    remote = _bare(tmp_path)
    await git.ensure_repo(root)

    st0 = await git.remote_status(root, remote.as_posix())
    assert st0["ok"] and st0["known"] and st0["remote_has_branch"] is False
    assert st0["ahead"] == 1 and st0["behind"] == 0

    await git.push(root, remote.as_posix())
    st1 = await git.remote_status(root, remote.as_posix())
    assert st1["ok"] and st1["known"] and st1["remote_has_branch"] is True
    assert st1["ahead"] == 0 and st1["behind"] == 0

    _external_push(remote, tmp_path)
    st2 = await git.remote_status(root, remote.as_posix())
    assert st2["ahead"] == 0 and st2["behind"] == 1

    (root / "src.txt").write_text("x\n", encoding="utf-8", newline="")
    await git.snapshot(root, kind="run", label="本地")
    st3 = await git.remote_status(root, remote.as_posix())
    assert st3["ahead"] == 1 and st3["behind"] == 1

    st_bad = await git.remote_status(root, (tmp_path / "no-such-repo").as_posix())
    assert st_bad["ok"] is False and st_bad["known"] is False
    assert st_bad["code"] in ("not_found", "network")


async def test_pull_fast_forward_and_up_to_date(tmp_path):
    root = _worktree(tmp_path)
    remote = _bare(tmp_path)
    await git.ensure_repo(root)
    await git.push(root, remote.as_posix())
    _external_push(remote, tmp_path)

    res = await git.pull(root, remote.as_posix())
    assert res["ok"] is True and res["pulled"] is True and res["commits"] == 1
    assert (root / "remote_new.txt").read_text(encoding="utf-8") == "remote\n"
    hist = await git.history(root)
    assert hist["commits"][0]["origin"] == "external"
    assert "外部提交" not in hist["commits"][0]["origin"]  # 原样 external 由前端映射

    again = await git.pull(root, remote.as_posix())
    assert again["ok"] is True and again["pulled"] is False and again["reason"] == "up-to-date"


async def test_pull_rejects_ahead_and_diverged_without_merge_commit(tmp_path):
    root = _worktree(tmp_path)
    remote = _bare(tmp_path)
    await git.ensure_repo(root)
    await git.push(root, remote.as_posix())

    # 本地领先（远端无新提交）
    (root / "local.txt").write_text("l\n", encoding="utf-8", newline="")
    await git.snapshot(root, kind="run", label="本地")
    st = await git.pull(root, remote.as_posix())
    assert st["ok"] is False and st["code"] == "ahead"
    assert st["ahead"] == 1 and st["behind"] == 0

    # 再让远端也前进 → 分叉
    _external_push(remote, tmp_path)
    st2 = await git.pull(root, remote.as_posix())
    assert st2["ok"] is False and st2["code"] == "diverged"
    assert st2["ahead"] == 1 and st2["behind"] == 1
    assert not (root / "remote_new.txt").exists(), "分叉被拒不得写入任何远端内容"
    assert _sh(root, "rev-list", "--merges", "--count", "HEAD") == "0"


async def test_pull_snapshots_dirty_then_refuses_without_losing_work(tmp_path):
    root = _worktree(tmp_path)
    remote = _bare(tmp_path)
    await git.ensure_repo(root)
    await git.push(root, remote.as_posix())
    _external_push(remote, tmp_path)

    # 脏工作区（未提交改动）：先快照保留，再因本地前进而拒绝快进（不丢工作、不合并）
    (root / "dirty.txt").write_text("d\n", encoding="utf-8", newline="")
    res = await git.pull(root, remote.as_posix())
    assert res["ok"] is False and res["code"] == "diverged" and res["ahead"] == 1
    hist = await git.history(root)
    snap = [c for c in hist["commits"] if c["origin"] == "pull"]
    assert snap and "拉取前快照" in snap[0]["subject"]
    assert _sh(root, "show", f"{snap[0]['sha']}:dirty.txt") == "d"
    assert _sh(root, "status", "--porcelain") == ""
    assert not (root / "remote_new.txt").exists()


async def test_pull_refuses_when_only_blocked_secret_left_dirty(tmp_path):
    root = _worktree(tmp_path)
    remote = _bare(tmp_path)
    (root / "cfg.py").write_text('password = "SuperSecretValue123"\n', encoding="utf-8", newline="")
    await git.ensure_repo(root)
    await git.push(root, remote.as_posix(), confirm=True)
    _external_push(remote, tmp_path)
    (root / "cfg.py").write_text('password = "SuperSecretValue999"\n', encoding="utf-8", newline="")

    res = await git.pull(root, remote.as_posix())
    assert res["ok"] is False and res["code"] == "dirty"
    assert not (root / "remote_new.txt").exists()
    assert "SuperSecretValue999" in (root / "cfg.py").read_text(encoding="utf-8")


async def test_auth_env_carries_basic_header_without_leaking_token_into_argv(tmp_path, monkeypatch):
    root = _worktree(tmp_path)
    remote = _bare(tmp_path)
    await git.ensure_repo(root)
    captured = []
    real_run = subprocess.run

    def spy_run(cmd, **kwargs):
        captured.append((list(cmd), dict(kwargs.get("env") or {})))
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy_run)
    token = "tok-SECRET-123456"
    res = await git.push(root, remote.as_posix(), cred={"username": "u1", "token": token})
    assert res["ok"] is True
    for cmd, _env in captured:
        assert token not in " ".join(cmd), "令牌不得进 argv"
    auth_envs = [env for cmd, env in captured
                 if env.get("GIT_CONFIG_KEY_0") == "http.extraHeader"]
    assert auth_envs, "fetch / push 必须带 Basic 认证头环境"
    expect = "Authorization: Basic " + base64.b64encode(f"u1:{token}".encode()).decode()
    assert any(env.get("GIT_CONFIG_VALUE_0") == expect for env in auth_envs)
    assert all(env.get("GIT_TERMINAL_PROMPT") == "0" for env in auth_envs)


def test_error_classification_samples():
    cases = {
        "fatal: Authentication failed for 'https://gitee.com/u/r.git/'": "auth",
        "remote: Repository not found.": "not_found",
        "! [rejected]        HEAD -> master (non-fast-forward)": "non_fast_forward",
        "fatal: unable to access 'https://github.com/u/r.git/': Could not resolve host: github.com": "network",
        "fatal: something odd": "unknown",
    }
    for stderr, expect in cases.items():
        assert git._classify_git_error(stderr)[0] == expect, stderr
