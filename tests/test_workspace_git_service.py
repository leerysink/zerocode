# tests/test_workspace_git_service.py
"""工作区版本线的服务接缝（ADR-0099）：真 git + 临时目录，不碰数据库与容器。

选这条接缝的理由：init/提交/历史/回滚全部收在这一个模块里，触发点（run 收口、工作台保存、
HTTP 端点）只是薄壳。测试打这里，底层换成别的 git 调用方式也不用改断言。
"""
import asyncio
import subprocess
import types
import pytest

from app.agent import loop as loop_mod
from app.services import workspace_git as git


def _sh(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          encoding="utf-8", check=True).stdout.strip()


def _worktree(tmp_path):
    """造一棵最小应用工作区：模板产物 + 平台保留区 + 依赖与构建产物。"""
    root = tmp_path / "apps" / "demo"
    for rel in ("app.json", "README.md", "backend/app/main.py", "backend/requirements.txt",
                "frontend/src/App.vue", "frontend/package.json",
                "deploy/dev-compose.yml", "deploy/.env",
                "frontend/node_modules/dep/index.js",
                "backend/target/demo.jar", "backend/logs/spring.log",
                "backend/uploads/2026/09/avatar.png"):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# {rel}\n", encoding="utf-8", newline="")
    return root


@pytest.mark.asyncio
async def test_ensure_repo_creates_exactly_one_baseline(tmp_path):
    root = _worktree(tmp_path)
    res = await git.ensure_repo(root)
    assert res["ok"] is True and res["created"] is True
    assert (root / ".git" / "HEAD").is_file()
    assert _sh(root, "rev-list", "--count", "HEAD") == "1"
    assert "基线" in _sh(root, "log", "-1", "--format=%s")


@pytest.mark.asyncio
async def test_ensure_repo_is_idempotent(tmp_path):
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    again = await git.ensure_repo(root)
    assert again["created"] is False
    assert _sh(root, "rev-list", "--count", "HEAD") == "1", "重复调用不该再建一条基线"


@pytest.mark.asyncio
async def test_baseline_tracks_source_but_not_platform_runtime_dirs(tmp_path):
    """ tracked 名单是本票的真判据：凭据、依赖、编译产物、上传件都不能进版本线。"""
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    tracked = set(_sh(root, "ls-files").splitlines())
    assert {"backend/app/main.py", "frontend/src/App.vue"} <= tracked
    assert "app.json" not in tracked, "清单由平台管理（guard.is_protected），不进版本线"
    for leaked in ("deploy/.env", "deploy/dev-compose.yml",
                   "frontend/node_modules/dep/index.js",
                   "backend/target/demo.jar", "backend/logs/spring.log",
                   "backend/uploads/2026/09/avatar.png"):
        assert leaked not in tracked, f"不该进版本线：{leaked}"


@pytest.mark.asyncio
async def test_excludes_stay_inside_the_repo_not_the_workspace(tmp_path):
    """排除规则写 `.git/info/exclude`：往工作区新建 .gitignore 对导入应用等于平台写它的文件
    （ADR-0079），而且那个文件本身会进上架包与 source_hash。
    """
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    assert not (root / ".gitignore").exists(), "不许往用户工作区写 .gitignore"
    exclude = (root / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert "/deploy/" in exclude and "node_modules/" in exclude


@pytest.mark.asyncio
async def test_repo_level_config_is_pinned(tmp_path):
    """身份与换行必须钉在仓库级：容器里没有全局 user.name 时 commit 会直接失败，
    而 core.autocrlf=true 会让「回滚后逐字节还原」不成立（平台写盘是 newline='' 保真）。
    """
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    assert _sh(root, "config", "user.name")
    assert _sh(root, "config", "user.email")
    assert _sh(root, "config", "core.autocrlf") == "false"


@pytest.mark.asyncio
async def test_missing_repository_before_first_write_is_backfilled(tmp_path):
    """存量应用（含随包种到另一台机器的预置应用）首次写盘前要能补建。"""
    root = _worktree(tmp_path)
    assert not (root / ".git").exists()
    res = await git.ensure_repo(root)
    assert res["ok"] is True
    assert _sh(root, "rev-list", "--count", "HEAD") == "1"


@pytest.mark.asyncio
async def test_ensure_repo_degrades_instead_of_raising(tmp_path, monkeypatch):
    """git 不可用（镜像漏装 / 仓库损坏）时只返回失败，绝不把异常抛给建应用与写文件的主流程。"""
    root = _worktree(tmp_path)
    monkeypatch.setattr(git, "GIT_BIN", "definitely-not-a-git-binary")
    res = await git.ensure_repo(root)
    assert res["ok"] is False and res["detail"]
    assert not (root / ".git").exists()


# ---------- 004：run 收口自动提交 ----------


@pytest.mark.asyncio
async def test_snapshot_commits_with_trailers(tmp_path):
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    (root / "backend" / "app" / "svc.py").write_text("# new\n", encoding="utf-8", newline="")
    res = await git.snapshot(root, kind="run", session_id=42, message_id=9007199254740993)
    assert res["ok"] is True and res["committed"] is True
    body = _sh(root, "log", "-1", "--format=%B")
    assert "ZeroCode-Session: 42" in body
    # 大整数 id 全程按字符串（仓库全局口径），断言里出现科学计数法就说明中间被 float 过
    assert "ZeroCode-Message: 9007199254740993" in body, body
    assert "ZeroCode-Kind: run" in body
    assert "backend/app/svc.py" in _sh(root, "show", "--name-only", "--format=", "HEAD")


@pytest.mark.asyncio
async def test_snapshot_skips_when_nothing_changed(tmp_path):
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    res = await git.snapshot(root, kind="run", session_id=1)
    assert res["ok"] is True and res["committed"] is False
    assert _sh(root, "rev-list", "--count", "HEAD") == "1", "空提交不该进历史"


@pytest.mark.asyncio
async def test_snapshot_never_creates_a_repo(tmp_path):
    """建仓库是写面入口（012）的职责：收口时才发现没仓库，说明改动已经落盘，
    此刻建库会把「改坏的样子」当基线，回滚点因此作废——必须跳过而不是将就。
    """
    root = _worktree(tmp_path)
    (root / "backend" / "app" / "svc.py").write_text("# new\n", encoding="utf-8", newline="")
    res = await git.snapshot(root, kind="run", session_id=1)
    assert res["ok"] is False and res["committed"] is False
    assert not (root / ".git").exists()


@pytest.mark.asyncio
async def test_snapshot_swallows_git_failure(tmp_path, monkeypatch):
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    (root / "backend" / "app" / "svc.py").write_text("# new\n", encoding="utf-8", newline="")
    monkeypatch.setattr(git, "GIT_BIN", "definitely-not-a-git-binary")
    res = await git.snapshot(root, kind="run", session_id=1)
    assert res["ok"] is False and res["detail"]


@pytest.mark.asyncio
async def test_concurrent_snapshots_do_not_race_the_index(tmp_path):
    """聊天 run 与 IM run 可同指一个工作区（app/im/service.py:363）：并发提交不许撞 index.lock。"""
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    for i in range(4):
        (root / "backend" / "app" / f"f{i}.py").write_text(f"# {i}\n", encoding="utf-8", newline="")
    results = await asyncio.gather(*[git.snapshot(root, kind="run", session_id=i) for i in range(4)])
    assert all(r["ok"] is True for r in results), results
    commits = int(_sh(root, "rev-list", "--count", "HEAD"))
    assert 2 <= commits <= 5, f"提交数异常：{commits}"
    assert len(list((root / ".git").glob("index.lock"))) == 0


# ---------- 004b：loop 侧的收口粘合 ----------


def _ctx(root, *, written, session_id=7):
    return types.SimpleNamespace(root=root, session_id=session_id,
                                 run_state={"ws_written": written})


@pytest.mark.asyncio
async def test_run_close_hook_snapshots_only_when_worked(tmp_path):
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    (root / "backend" / "app" / "svc.py").write_text("# new\n", encoding="utf-8", newline="")
    res = await loop_mod.snapshot_on_run_close(_ctx(root, written=False), outcome="cancelled")
    assert res is None, "没写过工作区就不该提交（纯读轮不留版本点）"
    assert _sh(root, "status", "--porcelain"), "写过的文件此时仍未提交，正是下一问要收的"
    res = await loop_mod.snapshot_on_run_close(_ctx(root, written=True), outcome="cancelled")
    assert res["committed"] is True
    assert "ZeroCode-Kind: run" in _sh(root, "log", "-1", "--format=%B")
    assert "中断收口" in _sh(root, "log", "-1", "--format=%s"), "停止/报错的快照要能在历史里认出来"


@pytest.mark.asyncio
async def test_run_close_hook_never_raises(tmp_path, monkeypatch):
    """版本线故障不许把 run 打成失败：客户端等的是 status 帧，不是我们的异常。"""
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    monkeypatch.setattr(git, "snapshot", lambda *a, **k: (_ for _ in ()).throw(TimeoutError("x")))
    res = await loop_mod.snapshot_on_run_close(_ctx(root, written=True), outcome="completed")
    assert res is None


@pytest.mark.asyncio
async def test_foreign_repo_keeps_its_own_history(tmp_path):
    """用户在本机自己 git init 过的仓库：平台接管排除规则与配置，但伪造不出第二条基线。"""
    root = _worktree(tmp_path)
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "author"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "a@b.c"], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "mine"], check=True)
    res = await git.ensure_repo(root)
    assert res["created"] is False
    assert _sh(root, "log", "-1", "--format=%s") == "mine", "不许改写用户已有的提交"
    assert "node_modules/" in (root / ".git" / "info" / "exclude").read_text(encoding="utf-8")


# ---------- 006：提交前的凭据扫描 ----------


@pytest.mark.asyncio
async def test_secret_file_is_blocked_but_other_changes_still_commit(tmp_path):
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    (root / "backend" / "app" / "bad.py").write_text('DB_PASSWORD = "S3cr3tVal!"\n',
                                                      encoding="utf-8", newline="")
    (root / "backend" / "app" / "good.py").write_text("def f():\n    return 1\n",
                                                       encoding="utf-8", newline="")
    res = await git.snapshot(root, kind="run", session_id=1)
    assert res["committed"] is True
    assert res["blocked"] == ["backend/app/bad.py"]
    names = _sh(root, "show", "--name-only", "--format=", "HEAD")
    assert "backend/app/bad.py" not in names
    assert "backend/app/good.py" in names
    # 拦截只作用于提交环节：磁盘上的明文一字不改（工作区是用户的域）
    assert (root / "backend" / "app" / "bad.py").read_text(encoding="utf-8") == 'DB_PASSWORD = "S3cr3tVal!"\n'
    assert "bad.py" in _sh(root, "status", "--porcelain"), "被拦下的文件仍是未提交改动（面板据此告警）"


@pytest.mark.asyncio
async def test_only_blocked_changes_produce_no_commit(tmp_path):
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    (root / "backend" / "app" / "bad.py").write_text('api_key = "A1b2C3d4E5f6G7h8"\n',
                                                      encoding="utf-8", newline="")
    res = await git.snapshot(root, kind="run", session_id=1)
    assert res["ok"] is True and res["committed"] is False
    assert res["blocked"] == ["backend/app/bad.py"]
    assert _sh(root, "rev-list", "--count", "HEAD") == "1"


@pytest.mark.asyncio
async def test_scan_does_not_block_ordinary_code_and_prose(tmp_path):
    """误报下限：代码里的变量引用与中文说明不是凭据。

    规则表本来是给「记忆正文」调的自由文本正则——原样套到代码上，
    `token = get_token()` 这种就会被当成凭据。所以命中后还要过一道
    「像不像字面量凭据」的收敛（见 workspace_git._looks_like_literal_secret）。
    """
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    (root / "backend" / "app" / "auth.py").write_text(
        "token = get_token(req)\n"
        "password = request.json.get('password')\n"
        "// 密码校验规则：不少于 8 位，见 docs\n"
        "const sec = `Bearer ${accessToken}`\n",
        encoding="utf-8", newline="")
    (root / "README.md").write_text("配置项 password: 必填\n", encoding="utf-8", newline="")
    res = await git.snapshot(root, kind="run", session_id=1)
    assert res["committed"] is True
    assert not res.get("blocked"), res.get("blocked")
    names = _sh(root, "show", "--name-only", "--format=", "HEAD")
    assert "backend/app/auth.py" in names and "README.md" in names


@pytest.mark.asyncio
async def test_scan_catches_sk_keys_and_private_keys(tmp_path):
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    (root / "backend" / "app" / "k1.py").write_text(
        'KEY = "sk-abcDEF123456789"\n', encoding="utf-8", newline="")
    (root / "backend" / "app" / "k2.py").write_text(
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----\n",
        encoding="utf-8", newline="")
    res = await git.snapshot(root, kind="run", session_id=1)
    assert sorted(res.get("blocked") or []) == ["backend/app/k1.py", "backend/app/k2.py"]
    assert res["committed"] is False


@pytest.mark.asyncio
async def test_baseline_commit_is_not_secret_scanned(tmp_path):
    """模板里本来就可能带示例口令：基线与手动/对话提交走同一套扫描会把仓库开成空壳。"""
    root = _worktree(tmp_path)
    (root / "backend" / "app" / "cfg.py").write_text('password = "changeme123"\n',
                                                      encoding="utf-8", newline="")
    res = await git.ensure_repo(root)
    assert res["ok"] is True
    assert _sh(root, "rev-list", "--count", "HEAD") == "1"


# ---------- 007：历史 / diff / revert ----------


async def _seeded(tmp_path):
    """基线 → 一轮改动 → 再一轮改动；返回 (root, 基线 sha, 第二轮 sha)。"""
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    sha0 = _sh(root, "rev-parse", "HEAD")
    (root / "backend" / "app" / "main.py").write_text("# v1\n", encoding="utf-8", newline="")
    r1 = await git.snapshot(root, kind="run", session_id=11, message_id=101)
    (root / "backend" / "app" / "main.py").write_text("# v2\n", encoding="utf-8", newline="")
    (root / "backend" / "app" / "extra.py").write_text("# new file\n", encoding="utf-8", newline="")
    r2 = await git.snapshot(root, kind="run", session_id=11, message_id=102)
    return root, sha0, r2["sha"], r1["sha"]


@pytest.mark.asyncio
async def test_history_parses_trailers_and_flags_external(tmp_path):
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    (root / "backend" / "app" / "main.py").write_text("# v1\n", encoding="utf-8", newline="")
    await git.snapshot(root, kind="run", session_id=11, message_id=101)
    # 本机手工提交：没有 trailer，面板要标「外部提交」而不是假装是平台的
    subprocess.run(["git", "-C", str(root), "config", "user.name", "me"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "me@x"], check=True)
    (root / "README.md").write_text("# hand\n", encoding="utf-8", newline="")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "手工改"], check=True)
    res = await git.history(root)
    rows = res["commits"]
    assert res["pending"] is False
    assert [r["origin"] for r in rows][:2] == ["external", "run"]
    run_row = rows[1]
    assert run_row["session_id"] == "11" and run_row["message_id"] == "101"
    assert rows[0]["subject"] == "手工改"


@pytest.mark.asyncio
async def test_history_reports_pending_when_worktree_dirty(tmp_path):
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    (root / "backend" / "app" / "pending.py").write_text("# x\n", encoding="utf-8", newline="")
    res = await git.history(root)
    assert res["pending"] is True


@pytest.mark.asyncio
async def test_diff_returns_patch_and_refuses_smuggled_sha(tmp_path):
    root, sha0, sha2, _ = await _seeded(tmp_path)
    d = await git.diff(root, sha2)
    assert d["ok"] is True and "+# v2" in d["diff"] and "+# new file" in d["diff"]
    bad = await git.diff(root, "--output=/tmp/pwn")
    assert bad["ok"] is False and "提交" in (bad.get("detail") or "")


@pytest.mark.asyncio
async def test_revert_whole_tree_is_a_new_commit(tmp_path):
    root, _sha0, _sha2, sha1 = await _seeded(tmp_path)   # sha1 = 「# v1」那一版
    res = await git.revert(root, sha1)
    assert res["ok"] is True and res.get("committed") is True
    # 回到基线的树：v1 回来、后加的文件消失
    assert (root / "backend" / "app" / "main.py").read_text(encoding="utf-8") == "# v1\n"
    assert not (root / "backend" / "app" / "extra.py").exists()
    # 历史只长不短：旧提交仍在，最新一条标成 revert
    log = _sh(root, "log", "--format=%s")
    assert "回滚" in log.splitlines()[0]
    assert _sh(root, "rev-list", "--count", "HEAD") == "4"


@pytest.mark.asyncio
async def test_revert_single_file_only_touches_that_path(tmp_path):
    root, _sha0, _sha2, sha1 = await _seeded(tmp_path)
    res = await git.revert(root, sha1, path="backend/app/main.py")
    assert res["ok"] is True and res["committed"] is True
    assert (root / "backend" / "app" / "main.py").read_text(encoding="utf-8") == "# v1\n"
    assert (root / "backend" / "app" / "extra.py").exists(), "单文件回滚不得顺手删别的文件"


@pytest.mark.asyncio
async def test_revert_snapshots_uncommitted_work_first(tmp_path):
    root, _sha0, _sha2, sha1 = await _seeded(tmp_path)
    (root / "backend" / "app" / "main.py").write_text("# hand-edit\n", encoding="utf-8", newline="")
    res = await git.revert(root, sha1)
    assert res["ok"] is True
    assert (root / "backend" / "app" / "main.py").read_text(encoding="utf-8") == "# v1\n"
    # 那份未提交的手动编辑没有丢：能在历史里找回
    log = _sh(root, "log", "--format=%s")
    assert "回滚前快照" in log
    blob = _sh(root, "log", "--all", "--format=%H", "--", "backend/app/main.py")
    assert len(blob.splitlines()) >= 4


@pytest.mark.asyncio
async def test_revert_rejects_unknown_sha_and_escaping_path(tmp_path):
    root, _, _, _ = await _seeded(tmp_path)
    bad = await git.revert(root, "deadbeef")
    assert bad["ok"] is False
    esc = await git.revert(root, _sh(root, "rev-parse", "HEAD~1"), path="../app.json")
    assert esc["ok"] is False
    # 绝对路径即使指向工作区内部也拒：git pathspec 只认相对路径，放进去等于把异常交给 git 报错
    abs_path = await git.revert(root, _sh(root, "rev-parse", "HEAD~1"),
                                path=str(root / "backend" / "app" / "main.py"))
    assert abs_path["ok"] is False and "越界" in abs_path.get("detail", "")


@pytest.mark.asyncio
async def test_second_ensure_repo_takes_the_fast_path(tmp_path):
    """每个写盘入口都会调 ensure_repo（012）：已托管的仓库不得每次再跑一串 git 子进程。"""
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    res = await git.ensure_repo(root)
    assert res["ok"] is True and res.get("fast") is True and res["created"] is False


def test_workspace_can_be_removed_after_commits(tmp_path):
    """删工作区必须对调用方仍是一次 rmtree（建应用失败回滚、测试清理都这么写）。

    回归：Git for Windows 把松散对象写成只读，`shutil.rmtree(ignore_errors=True)` 会静默删到
    对象文件时失败、留下残 `.git`，下一次建应用直接 409「目录已存在且非空」。
    """
    import asyncio
    import shutil
    root = _worktree(tmp_path)
    asyncio.run(git.ensure_repo(root))
    (root / "backend" / "app" / "x.py").write_text("# x\n", encoding="utf-8", newline="")
    asyncio.run(git.snapshot(root, kind="run", session_id=1))
    shutil.rmtree(root)          # 不带 ignore_errors：删不掉就该红
    assert not root.exists()


@pytest.mark.asyncio
async def test_history_status_never_takes_optional_index_lock(tmp_path, monkeypatch):
    """真机走查复现：历史面板轮询（history 不在 lock_for 里）的 status 刷新索引会与写盘快照
    的 `add -A` 撞 index.lock，导致快照提交失败。读路径必须带 GIT_OPTIONAL_LOCKS=0。"""
    root = _worktree(tmp_path)
    await git.ensure_repo(root)
    (root / "src.txt").write_text("dirty\n", encoding="utf-8", newline="")
    captured = []
    real_run = subprocess.run

    def spy_run(cmd, **kwargs):
        captured.append((list(cmd), dict(kwargs.get("env") or {})))
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy_run)
    res = await git.history(root)
    assert res["pending"] is True
    status_calls = [(cmd, env) for cmd, env in captured
                    if "status" in cmd and "--porcelain" in cmd]
    assert status_calls, "history 必须查工作区状态"
    assert all(env.get("GIT_OPTIONAL_LOCKS") == "0" for _, env in status_calls), \
        "读路径 status 不得抢可选的 index.lock"
