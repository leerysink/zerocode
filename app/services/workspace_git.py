# app/services/workspace_git.py
"""应用工作区版本线（ADR-0099）：一个应用一个 git 仓库，git 是版本历史的单一真相源。

三条硬口径，都有用例钉着：

- 排除规则写 `.git/info/exclude`，**不往工作区新建 `.gitignore`**——对导入应用那等于平台写它的
  文件（ADR-0079），而且这个文件本身会进上架包并计入 `source_hash`。
- 仓库级配置钉作者与 `core.autocrlf=false`：容器里没有全局 `user.name` 时 commit 会直接失败，
  而 autocrlf 一开，「回滚后逐字节还原」就不成立了（平台写盘走 `newline=''` 保真）。
- 所有对外函数只返回 `{"ok": ..., "detail": ...}`，不抛异常——版本线是旁路安全网，
  它挂了不许把建应用、写文件、发对话打成失败。

提交与回滚的语义分别在 004/007 里补，本模块先保证「仓库立得住」。
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import stat
import subprocess
from pathlib import Path

from app import workspace_ignore

logger = logging.getLogger(__name__)

GIT_BIN = "git"
# 单次 git 调用的兜底上限。run 收口路径上的阻塞会拖住 status 帧（客户端靠它停转圈），
# 所以宁可超时降级也不能无限等。
GIT_TIMEOUT = 60
# 远端操作走网络：fetch / 状态查询给短上限，推送给宽上限（大仓库首推可能传不少对象）。
FETCH_TIMEOUT = 30
PUSH_TIMEOUT = 120
_AUTHOR_NAME = "zerocode"
_AUTHOR_EMAIL = "zerocode@localhost"
_BASELINE_SUBJECT = "基线：纳入版本管理"

_EXCLUDE_BEGIN = "# >>> zerocode version line（平台维护，手改会被覆盖）>>>"
_EXCLUDE_END = "# <<< zerocode version line <<<"


def _run(root: Path, *args: str, timeout: float = GIT_TIMEOUT,
         env: dict | None = None) -> tuple[int, str, str]:
    """跑一条 git 命令，返回 (退出码, stdout, stderr)。永远不抛——降级由调用方决定。

    `env` 只用于给单个子进程附加环境（远端凭据经此注入：不进 argv、不进 `.git/config`）。
    """
    cmd = [GIT_BIN, "-c", f"safe.directory={Path(root).as_posix()}", *args]
    full_env = {**os.environ, **env} if env else None
    try:
        p = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, env=full_env)
        return p.returncode, p.stdout, p.stderr.strip()
    except FileNotFoundError as e:
        return 127, "", f"git 不可用：{e}"
    except subprocess.TimeoutExpired:
        return 124, "", f"git 超时（{timeout}s）：{' '.join(args[:2])}"
    except OSError as e:
        return 125, "", f"git 调用失败：{e}"


def exclude_patterns() -> list[str]:
    """版本线不收的东西。目录名沿用工作区忽略名单（同一份事实源，避免四处漂移），
    再补两类：平台保留区 `deploy/`（凭据明文）与运行期上传件（与商店打包同一裁定）。
    """
    pats = [f"{name}/" for name in sorted(workspace_ignore.IGNORE_DIRS) if name != ".git"]
    pats += [f"/{'/'.join(tail)}/" for tail in workspace_ignore.IGNORE_PATH_TAILS]
    pats += ["/deploy/", "/backend/uploads/", "/app.json"]
    return pats


def _write_exclude(root: Path) -> None:
    """把排除规则写进 `.git/info/exclude` 的一段受平台管理的区间，区间外的用户手写内容保留。"""
    path = root / ".git" / "info" / "exclude"
    path.parent.mkdir(parents=True, exist_ok=True)
    block = "\n".join([_EXCLUDE_BEGIN, *exclude_patterns(), _EXCLUDE_END, ""])
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    if _EXCLUDE_BEGIN in old and _EXCLUDE_END in old:
        head, rest = old.split(_EXCLUDE_BEGIN, 1)
        _, tail = rest.split(_EXCLUDE_END, 1)
        new = head + block + tail.lstrip("\n")
    else:
        new = (old.rstrip("\n") + "\n\n" if old.strip() else "") + block
    if new != old:
        path.write_text(new, encoding="utf-8", newline="\n")


def _pin_config(root: Path) -> None:
    """仓库级配置：缺了它们 commit 会在容器里静默失败或写出与磁盘不一致的换行。

    `safe.directory` 不写在这里——git 只认 system/global 两级，仓库自己声明无效，
    所以每次调用用 `-c` 带进去（见 `_run`）。
    """
    for key, value in (("user.name", _AUTHOR_NAME), ("user.email", _AUTHOR_EMAIL),
                       ("core.autocrlf", "false"), ("core.safecrlf", "false"),
                       ("core.quotepath", "false"), ("commit.gpgsign", "false")):
        _run(root, "config", key, value)


def _make_git_writable(root: Path) -> None:
    """把 `.git` 里的只读位清掉：Git for Windows 把松散对象写成只读（0o444）。

    不清的后果在 Windows 上很真实：`shutil.rmtree(..., ignore_errors=True)`（建应用失败回滚、
    测试清理都这么写）删到对象文件时静默失败，整个 `.git` 残留，下一次建应用直接 409
    「目录已存在且非空」。所以每次 git 写完都把只读位收回，删工作区对调用方仍是一次 rmtree。
    """
    git_dir = Path(root) / ".git"
    if not git_dir.is_dir():
        return
    for dirpath, _dirs, files in os.walk(git_dir):
        for name in files:
            try:
                os.chmod(os.path.join(dirpath, name), stat.S_IREAD | stat.S_IWRITE)
            except OSError:
                pass


def _commit(root: Path, subject: str, body: str | None = None, *,
            stage: bool = True, author: str | None = None) -> tuple[int, str, str]:
    """提交一条；`stage=False` 时沿用调用方已筛过的暂存区（凭据扫描拦完文件后走这条路）。"""
    if stage:
        code, _, err = _run(root, "add", "-A")
        if code != 0:
            return code, "", err
    args: list[str] = []
    if author:
        args += ["-c", f"user.name={author}", "-c", f"user.email={_AUTHOR_EMAIL}"]
    args += ["commit", "-q", "--no-verify", "-m", subject]
    if body:
        args += ["-m", body]
    return _run(root, *args)


def has_staged(root: Path) -> bool:
    """暂存区是否有内容（`--diff-cached` 无输出即视为没有）。"""
    code, out, _ = _run(root, "diff", "--cached", "--name-only")
    return code == 0 and bool(out.strip())


def has_repo(root: Path) -> bool:
    return (Path(root) / ".git" / "HEAD").is_file()


_MANAGED_MARKER = "zerocode-managed"


def _ensure_repo(root: Path) -> dict:
    root = Path(root)
    if not root.is_dir():
        return {"ok": False, "created": False, "detail": f"工作区目录不存在: {root}"}
    fresh = not has_repo(root)
    # 快路径：每个写盘入口都会调一次 ensure_repo（012），已托管的仓库不再重复跑 git 子进程。
    # 标记文件比「读 exclude 里有没有 marker」省一次解析，也顺带记录这是平台托管过的仓库。
    if not fresh and (root / ".git" / _MANAGED_MARKER).is_file():
        return {"ok": True, "created": False, "fast": True, "detail": None}
    if fresh:
        code, _, err = _run(root, "init", "-q")
        if code != 0:
            return {"ok": False, "created": False, "detail": err or "git init 失败"}
    _pin_config(root)
    _write_exclude(root)
    if fresh:
        # 基线也带 trailer：历史面板据此标「基线」，而不是落进「外部提交」那一档
        code, _, err = _commit(root, _BASELINE_SUBJECT, "ZeroCode-Kind: baseline")
        if code != 0:
            return {"ok": False, "created": True,
                    "detail": err or "基线提交失败（仓库已建，提交未落）"}
        _make_git_writable(root)
    try:
        (root / ".git" / _MANAGED_MARKER).write_text("zerocode version line (ADR-0099)\n",
                                                      encoding="utf-8", newline="\n")
    except OSError:
        pass
    return {"ok": True, "created": fresh, "detail": None}


async def ensure_repo(root: Path) -> dict:
    """幂等建仓库 + 钉配置 + 写排除规则；仅在全新建库时落一条基线提交。

    线程池执行：git 是子进程，直接 await 会占住事件循环（zip 导出也是这么处理的）。
    """
    async with lock_for(root):
        return await asyncio.to_thread(_ensure_repo, Path(root))


# ---------- 提交 ----------

_KIND_SUBJECTS = {"run": "对话收口", "save": "手动保存", "model": "模型存版", "revert": "回滚",
                  "push": "推送前快照", "pull": "拉取前快照", "baseline": _BASELINE_SUBJECT}
_OUTCOME_TAGS = {"cancelled": "中断收口", "error": "异常收口"}
_locks: dict[str, asyncio.Lock] = {}


def lock_for(root: Path) -> asyncio.Lock:
    """一个工作区一把锁：聊天 run 与 IM run 可同指一个工作区，并发 git 会撞 `index.lock`。"""
    key = Path(root).resolve().as_posix()
    lock = _locks.get(key)
    if lock is None:
        lock = _locks[key] = asyncio.Lock()
    return lock


def _snapshot(root: Path, *, kind: str, session_id, message_id, label, outcome,
              author: str | None = None) -> dict:
    root = Path(root)
    if not has_repo(root):
        # 收口时才想起没仓库：此刻改动已落盘，建库会把「改坏的样子」当基线，回滚点直接作废。
        # 补建是写面入口（012）的职责，这里只如实跳过。
        return {"ok": False, "committed": False, "reason": "no-repo",
                "detail": "工作区尚未纳入版本线"}
    code, dirty, err = _run(root, "status", "--porcelain")
    if code != 0:
        return {"ok": False, "committed": False, "detail": err or "读取工作区状态失败"}
    if not dirty.strip():
        return {"ok": True, "committed": False, "reason": "clean", "blocked": []}
    code, _, err = _run(root, "add", "-A")
    if code != 0:
        return {"ok": False, "committed": False, "detail": err or "暂存失败", "blocked": []}
    # 基线不扫：模板里本来就可能有示例口令，把开库那条拦掉等于让整个仓库开成空壳。
    blocked = [] if kind == "baseline" else _scan_staged(root)
    for rel in blocked:
        _run(root, "restore", "--staged", "--", rel)
    if blocked:
        # 只记路径，不记命中的原文——日志不能变成第二个泄露面
        logger.warning("提交前扫描拦下 %d 个文件（疑似凭据，未入版本线）：%s",
                       len(blocked), "、".join(blocked))
    if not has_staged(root):
        return {"ok": True, "committed": False,
                "reason": "blocked" if blocked else "clean", "blocked": blocked}
    parts = [x for x in (_KIND_SUBJECTS.get(kind, kind), label, _OUTCOME_TAGS.get(outcome or "")) if x]
    subject = "：".join(parts)
    trailers = [f"ZeroCode-Kind: {kind}"]
    if session_id is not None:
        trailers.append(f"ZeroCode-Session: {session_id}")
    if message_id is not None:
        # 大整数 id 全程按字符串（仓库全局口径），这里刻意不做任何数值转换
        trailers.append(f"ZeroCode-Message: {message_id}")
    if author:
        trailers.append(f"ZeroCode-Actor: {author}")
    code, _, err = _commit(root, subject, "\n".join(trailers), stage=False, author=author)
    if code != 0:
        return {"ok": False, "committed": False, "detail": err or "提交失败", "blocked": blocked}
    _make_git_writable(root)
    _, sha, _ = _run(root, "rev-parse", "--short", "HEAD")
    return {"ok": True, "committed": True, "sha": sha.strip(), "blocked": blocked}


# ---------- 提交前凭据扫描（006） ----------
# 规则表复用 memory_service.SENSITIVE_RULES（同一张表，不另抄正则），但它是给「记忆正文」这类
# 自由文本调的：原样套到业务源码上，`token = get_token(req)` 也会命中。所以规则命中之后还要过一道
# 「像不像字面量凭据」的收敛——这正是 spec §9.3 预留的调参口，误报用例见 test_workspace_git_service。
_MAX_SCAN_BYTES = 200 * 1024
_CODE_PUNCT = set("()[]{},;:<>=+*/\\|&^%~`?.")


def _looks_like_literal_secret(value: str) -> bool:
    v = value.strip().strip("\"'")
    if len(v) < 8:
        return False
    if v.startswith(("$", "{", "<", "process.env", "os.environ", "import.meta")):
        return False
    return not any(ch in _CODE_PUNCT for ch in v)


def _secret_kinds(text: str) -> list[str]:
    from app.services.memory_service import SENSITIVE_RULES
    kinds: list[str] = []
    for kind, pat in SENSITIVE_RULES:
        for m in pat.finditer(text):
            if kind == "private_key":
                kinds.append(kind)
                break
            keep = m.groupdict().get("keep") or ""
            if _looks_like_literal_secret(m.group(0)[len(keep):]):
                kinds.append(kind)
                break
    return kinds


def _scan_staged(root: Path) -> list[str]:
    """扫本次暂存的文件；二进制、超 200KB、读不动的按「不扫但照常提交」处理。"""
    code, out, _ = _run(root, "diff", "--cached", "--name-only", "-z")
    if code != 0:
        return []
    blocked: list[str] = []
    for rel in [x for x in out.split("\0") if x.strip()]:
        f = root / rel
        try:
            if not f.is_file() or f.stat().st_size > _MAX_SCAN_BYTES:
                continue
            raw = f.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        if _secret_kinds(raw.decode("utf-8", errors="ignore")):
            blocked.append(rel)
    return blocked


async def snapshot(root: Path, *, kind: str = "run", session_id=None, message_id=None,
                   label: str | None = None, outcome: str | None = None,
                   author: str | None = None) -> dict:
    """把当前工作区状态提交一条；无仓库或无变化都不抛异常（版本线是旁路安全网）。"""
    async with lock_for(root):
        return await asyncio.to_thread(_snapshot, Path(root), kind=kind, session_id=session_id,
                                       message_id=message_id, label=label, outcome=outcome,
                                       author=author)


# ---------- 历史 / diff / 回滚（007） ----------
_SHA_RE = re.compile(r"^[0-9a-fA-F]{4,40}$")
_DIFF_MAX_BYTES = 200 * 1024


def _parse_trailers(body: str) -> dict:
    out: dict[str, str] = {}
    for line in body.splitlines():
        for key in ("ZeroCode-Session", "ZeroCode-Message", "ZeroCode-Kind"):
            if line.startswith(key + ":"):
                out[key] = line.split(":", 1)[1].strip()
    return out


def _history(root: Path, limit: int, offset: int) -> dict:
    root = Path(root)
    if not has_repo(root):
        return {"ok": False, "detail": "工作区尚未纳入版本线", "commits": [],
                "pending": False, "blocked": []}
    limit = max(1, min(int(limit or 50), 200))
    offset = max(0, int(offset or 0))
    code, out, err = _run(root, "log", f"--max-count={limit}", f"--skip={offset}",
                          "--format=%H%x1f%h%x1f%an%x1f%aI%x1f%s%x1f%p%x1f%b%x1e")
    if code != 0 and "does not have any commits" not in (err or "").lower():
        # 空仓库（还没有提交）时 git log 会报错，按空历史处理而不是把面板打成错误
        if code != 0 and "bad default revision" not in (err or "").lower():
            return {"ok": False, "detail": err or "读取历史失败", "commits": [],
                    "pending": False, "blocked": []}
        out = ""
    commits = []
    for rec in [r for r in out.split("\x1e") if r.strip()]:
        fields = rec.strip("\n").split("\x1f")
        if len(fields) < 7:
            continue
        sha, short, author, date, subject, parents, body = (
            fields[0], fields[1], fields[2], fields[3], fields[4], fields[5], fields[6])
        tr = _parse_trailers(body)
        commits.append({
            "sha": sha, "short": short, "author": author, "date": date, "subject": subject,
            # 第一父提交：对话流「回到本轮之前」= 回滚到该轮提交的父状态
            "parent": (parents.split(" ")[0] if parents.strip() else None),
            "origin": tr.get("ZeroCode-Kind", "external"),
            "session_id": tr.get("ZeroCode-Session"),
            "message_id": tr.get("ZeroCode-Message"),
        })
    # 读路径（历史轮询）不在 lock_for 里：`GIT_OPTIONAL_LOCKS=0` 让 status 不去刷新索引、
    # 不抢 index.lock——否则面板轮询与 debounce 快照的 `add -A` 会撞锁（真机走查复现过
    # 「无法落版本线：Unable to create index.lock」）。
    _, dirty, _ = _run(root, "status", "--porcelain", env={"GIT_OPTIONAL_LOCKS": "0"})
    pending = bool(dirty.strip())
    blocked: list[str] = []
    if pending:
        # 未提交改动里疑似凭据的文件：给面板的「被拦下」告警用。
        # 与提交时同一张规则表；这里只做展示，不改变任何状态。
        for line in dirty.splitlines():
            rel = line[3:].strip() if len(line) > 3 else ""
            if " -> " in rel:
                rel = rel.split(" -> ", 1)[1]
            rel = rel.strip('"')
            f = root / rel
            try:
                if f.is_file() and f.stat().st_size <= _MAX_SCAN_BYTES:
                    raw = f.read_bytes()
                    if b"\x00" not in raw[:4096] and _secret_kinds(raw.decode("utf-8", errors="ignore")):
                        blocked.append(rel)
            except OSError:
                continue
    return {"ok": True, "commits": commits, "pending": pending, "blocked": blocked}


async def history(root: Path, *, limit: int = 50, offset: int = 0) -> dict:
    return await asyncio.to_thread(_history, Path(root), limit, offset)


def _inside(root: Path, rel: str) -> bool:
    """相对路径且落在工作区内。绝对路径一律拒——`Path(root) / abs` 会直接返回 abs，
    靠 resolve 比对也能「在区内」，但 git 的 pathspec 只认相对路径。"""
    p = Path(rel)
    if p.is_absolute():
        return False
    try:
        (Path(root) / p).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def _diff(root: Path, sha: str, path: str | None) -> dict:
    root = Path(root)
    if not has_repo(root):
        return {"ok": False, "detail": "工作区尚未纳入版本线"}
    if not sha or not _SHA_RE.match(sha):
        return {"ok": False, "detail": "非法的提交号"}
    if path and not _inside(root, path):
        return {"ok": False, "detail": "路径越界"}
    args = ["show", "--no-color", "--format=", "--patch", "--no-renames", sha]
    if path:
        args += ["--", path]
    code, out, err = _run(root, *args)
    if code != 0:
        return {"ok": False, "detail": err or "读取 diff 失败"}
    raw = out.encode("utf-8", errors="replace")
    if len(raw) > _DIFF_MAX_BYTES:
        return {"ok": True, "sha": sha, "diff": raw[:_DIFF_MAX_BYTES].decode("utf-8", errors="ignore"),
                "truncated": True}
    return {"ok": True, "sha": sha, "diff": out, "truncated": False}


async def diff(root: Path, sha: str, path: str | None = None) -> dict:
    return await asyncio.to_thread(_diff, Path(root), sha, path)


def _revert(root: Path, sha: str, path: str | None, session_id, message_id) -> dict:
    root = Path(root)
    if not has_repo(root):
        return {"ok": False, "detail": "工作区尚未纳入版本线"}
    if not sha or not _SHA_RE.match(sha):
        return {"ok": False, "detail": "非法的提交号"}
    if path and not _inside(root, path):
        return {"ok": False, "detail": "路径越界"}
    code, full, err = _run(root, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}")
    if code != 0 or not full.strip():
        return {"ok": False, "detail": "提交不存在"}
    full = full.strip()
    if path:
        code, out, _ = _run(root, "ls-tree", "-r", "--name-only", full, "--", path)
        if code != 0 or not out.strip():
            return {"ok": False, "detail": "该提交里没有这个文件"}
    _, dirty, _ = _run(root, "status", "--porcelain")
    if dirty.strip():
        # 有未提交改动先自动快照：回滚不能顺手吞掉用户正在写的半成品
        snap = _snapshot(root, kind="revert", session_id=session_id, message_id=None,
                         label="回滚前快照", outcome=None)
        if not snap.get("ok"):
            return {"ok": False, "detail": snap.get("detail") or "回滚前快照失败"}
    if path:
        code, _, err = _run(root, "restore", "--source", full, "--worktree", "--staged", "--", path)
        if code != 0:
            return {"ok": False, "detail": err or "恢复文件失败"}
    else:
        # 整树回滚：read-tree 会把「目标提交里不存在、现在受控的文件」一并删掉，
        # 未受控（未跟踪）文件保持不动。checkout <sha> -- . 做不到这一点。
        code, _, err = _run(root, "read-tree", "--reset", "-u", full)
        if code != 0:
            return {"ok": False, "detail": err or "恢复整棵树失败"}
    short = full[:7]
    label = f"回到 {short}" + (f" 的 {path}" if path else "")
    res = _snapshot(root, kind="revert", session_id=session_id, message_id=message_id,
                    label=label, outcome=None)
    if res.get("committed"):
        return {"ok": True, "committed": True, "sha": res["sha"]}
    if res.get("ok") and res.get("reason") == "clean":
        return {"ok": True, "committed": False, "reason": "already-at-that-state"}
    return {"ok": False, "detail": res.get("detail") or "回滚未能落提交"}


async def revert(root: Path, sha: str, path: str | None = None, *,
                 session_id=None, message_id=None) -> dict:
    async with lock_for(root):
        return await asyncio.to_thread(_revert, Path(root), sha, path, session_id, message_id)


# ---------- 工作台保存的 debounce 提交（005） ----------
# 同一工作区的连续保存合并成一条提交：窗口内最后那次保存落盘后才提交。
# 调度故意做得可注入——测试直接调 flush_pending_save，不真等窗口，也不留悬挂任务。
SAVE_DEBOUNCE_SECONDS = 2.0
_save_timers: dict[str, asyncio.Task] = {}


def _timer_key(root: Path) -> str:
    return Path(root).resolve().as_posix()


def mark_save(root: Path, *, actor: str | None = None) -> None:
    """登记一次工作台保存；窗口到点落一条「手动保存」提交。永不抛异常。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    key = _timer_key(root)
    old = _save_timers.pop(key, None)
    if old is not None and not old.done():
        old.cancel()
    _save_timers[key] = loop.create_task(_delayed_save_commit(Path(root), actor))


async def _delayed_save_commit(root: Path, actor: str | None) -> None:
    try:
        await asyncio.sleep(SAVE_DEBOUNCE_SECONDS)
    except asyncio.CancelledError:
        return
    finally:
        key = _timer_key(root)
        if _save_timers.get(key) is asyncio.current_task():
            _save_timers.pop(key, None)
    res = await snapshot(root, kind="save", label=None, author=actor)
    if not res.get("ok"):
        logger.warning("保存未落版本线：%s", res.get("detail") or res.get("reason"))


async def flush_pending_save(root: Path) -> dict:
    """立刻落掉挂起的保存提交（测试与进程收尾用）。没有挂起也照样按现状提交一条。"""
    key = _timer_key(root)
    task = _save_timers.pop(key, None)
    if task is not None and not task.done():
        task.cancel()
    return await snapshot(root, kind="save", label=None)


# ---------- 远端同步（ADR-0103 / 票 004）：状态、推送、仅快进拉取 ----------
# 只收显式 url / cred 参数，不碰平台库、不写 `.git/config`（平台库是远端配置的唯一事实源）；
# 凭据只在 git 子进程的环境里出现（Basic 认证头 + 禁交互提示），不进 argv、不进日志。

def _auth_env(cred: dict | None) -> dict[str, str]:
    env = {"GIT_TERMINAL_PROMPT": "0"}
    if cred and cred.get("token"):
        raw = f"{cred.get('username') or ''}:{cred['token']}".encode("utf-8")
        header = "Authorization: Basic " + base64.b64encode(raw).decode("ascii")
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
        env["GIT_CONFIG_VALUE_0"] = header
    return env


def _branch(root: Path) -> str | None:
    code, out, _ = _run(root, "symbolic-ref", "--short", "HEAD")
    return out.strip() if code == 0 and out.strip() else None


def _classify_git_error(stderr: str) -> tuple[str, str]:
    """把 git 的 stderr 归到可读类别：(code, 人话摘要)。绝不回传原始 stderr（可能带地址/凭据痕迹）。"""
    low = (stderr or "").lower()
    if any(x in low for x in ("authentication failed", "invalid username or password",
                              "could not read username", "could not read password",
                              "permission denied", "full authentication is required",
                              "401", "403")):
        return "auth", "远端鉴权失败：令牌无效、过期或没有该仓库权限"
    if any(x in low for x in ("repository not found", "does not appear to be a git repository",
                              "repository does not exist", "not found", "404")):
        return "not_found", "远端仓库不存在，或当前令牌无权访问"
    if any(x in low for x in ("non-fast-forward", "updates were rejected", "fetch first",
                              "rejected", "not possible to fast-forward")):
        return "non_fast_forward", "远端有本地没有的提交（非快进被拒）：请先拉取，或到托管平台处理"
    if any(x in low for x in ("could not resolve host", "failed to connect", "timed out",
                              "timeout", "unable to access", "ssl", "connection refused",
                              "network is unreachable", "early eof")):
        return "network", "连不上远端：请检查网络或仓库地址"
    return "unknown", "git 操作失败"


def _fetch_remote(root: Path, url: str, branch: str, cred: dict | None) -> dict:
    """fetch 远端分支到 FETCH_HEAD（只进对象库与 FETCH_HEAD，不动工作区分支）。"""
    code, _out, err = _run(root, "fetch", "--no-tags", url, f"refs/heads/{branch}",
                           timeout=FETCH_TIMEOUT, env=_auth_env(cred))
    if code == 0:
        return {"ok": True, "remote_has_branch": True}
    low = (err or "").lower()
    if "couldn't find remote ref" in low or "could not find remote ref" in low:
        return {"ok": True, "remote_has_branch": False}
    c, d = _classify_git_error(err)
    return {"ok": False, "code": c, "detail": d, "remote_has_branch": False}


def _rev_counts(root: Path) -> tuple[int, int]:
    """(ahead, behind)：HEAD 相对 FETCH_HEAD 的领先 / 落后提交数。"""
    code, out, _ = _run(root, "rev-list", "--left-right", "--count", "HEAD...FETCH_HEAD")
    parts = out.split()
    if code != 0 or len(parts) < 2:
        return 0, 0
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return 0, 0


def _scan_outgoing(root: Path, range_spec: str) -> list[str]:
    """推前扫描（票 004）：扫「将外发的提交集合」里的全部 blob，按 blob 去重。

    命中只回**路径**（排序去重），不回原文；跳过二进制与超 200KB，与提交前扫描同一口径
    （`_secret_kinds` + `_looks_like_literal_secret`）。基线未扫、历史旧内容平台没有改写手段，
    所以命中只告警交人二次确认（由调用方决定）。
    """
    code, out, _ = _run(root, "rev-list", "--objects", range_spec)
    if code != 0:
        return []
    oid_paths: dict[str, set[str]] = {}
    for line in out.splitlines():
        parts = line.split(maxsplit=1)
        if len(parts) != 2:
            continue
        oid, rel = parts[0], parts[1].strip()
        if rel:
            oid_paths.setdefault(oid, set()).add(rel)
    if not oid_paths:
        return []
    query = ("\n".join(oid_paths.keys()) + "\n").encode("ascii")
    cmd = [GIT_BIN, "-c", f"safe.directory={Path(root).as_posix()}", "cat-file", "--batch"]
    try:
        proc = subprocess.run(cmd, cwd=str(root), input=query, capture_output=True,
                              timeout=GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    buf = proc.stdout
    pos = 0
    hits: set[str] = set()
    while pos < len(buf):
        nl = buf.find(b"\n", pos)
        if nl < 0:
            break
        header = buf[pos:nl].decode("utf-8", "replace").split()
        pos = nl + 1
        if len(header) < 3 or header[1] == "missing":
            continue
        oid, otype, osize = header[0], header[1], int(header[2])
        content = buf[pos:pos + osize]
        pos += osize + 1  # 内容后跟一个换行
        if otype != "blob" or osize > _MAX_SCAN_BYTES:
            continue
        if b"\x00" in content[:4096]:
            continue
        if _secret_kinds(content.decode("utf-8", errors="ignore")):
            hits.update(oid_paths.get(oid, ()))
    return sorted(hits)


def _remote_status(root: Path, url: str, cred: dict | None) -> dict:
    root = Path(root)
    if not has_repo(root):
        return {"ok": False, "known": False, "code": "no_repo", "detail": "工作区尚未纳入版本线"}
    branch = _branch(root)
    if not branch:
        return {"ok": False, "known": False, "code": "no_branch", "detail": "无法确定当前分支"}
    f = _fetch_remote(root, url, branch, cred)
    if not f["ok"]:
        return {"ok": False, "known": False, "code": f["code"], "detail": f["detail"],
                "branch": branch}
    if not f["remote_has_branch"]:
        code, out, _ = _run(root, "rev-list", "--count", "HEAD")
        ahead = int(out.strip()) if code == 0 and out.strip().isdigit() else 0
        return {"ok": True, "known": True, "ahead": ahead, "behind": 0,
                "branch": branch, "remote_has_branch": False}
    ahead, behind = _rev_counts(root)
    return {"ok": True, "known": True, "ahead": ahead, "behind": behind,
            "branch": branch, "remote_has_branch": True}


def _push(root: Path, url: str, cred: dict | None, confirm: bool) -> dict:
    root = Path(root)
    ensure = _ensure_repo(root)
    if not ensure.get("ok"):
        return {"ok": False, "code": "no_repo",
                "detail": ensure.get("detail") or "工作区尚未纳入版本线"}
    code, dirty, _ = _run(root, "status", "--porcelain")
    if code == 0 and dirty.strip():
        snap = _snapshot(root, kind="push", session_id=None, message_id=None,
                         label=None, outcome=None)
        if not snap.get("ok"):
            return {"ok": False, "code": "unknown", "detail": snap.get("detail") or "推送前快照失败"}
    branch = _branch(root)
    if not branch:
        return {"ok": False, "code": "no_branch", "detail": "无法确定当前分支"}
    f = _fetch_remote(root, url, branch, cred)
    if not f["ok"]:
        return {"ok": False, "code": f["code"], "detail": f["detail"]}
    ahead, behind = _rev_counts(root) if f["remote_has_branch"] else (None, 0)
    if f["remote_has_branch"] and ahead == 0 and behind == 0:
        _code, sha, _ = _run(root, "rev-parse", "--short", "HEAD")
        return {"ok": True, "pushed": False, "reason": "up-to-date", "sha": sha.strip()}
    scan_range = "FETCH_HEAD..HEAD" if f["remote_has_branch"] else "HEAD"
    blocked = _scan_outgoing(root, scan_range)
    if blocked and not confirm:
        return {"ok": False, "code": "needs_confirm", "blocked": blocked,
                "detail": f"历史中发现 {len(blocked)} 个疑似含凭据的文件，推送会把它们外发"}
    if blocked:
        logger.warning("推送前扫描命中 %d 个疑似凭据文件（用户已确认仍要推送）：%s",
                       len(blocked), "、".join(blocked))
    code, _out, err = _run(root, "push", url, f"HEAD:refs/heads/{branch}",
                           timeout=PUSH_TIMEOUT, env=_auth_env(cred))
    if code != 0:
        c, d = _classify_git_error(err)
        return {"ok": False, "code": c, "detail": d}
    _code, sha, _ = _run(root, "rev-parse", "--short", "HEAD")
    return {"ok": True, "pushed": True, "sha": sha.strip(), "branch": branch}


def _pull(root: Path, url: str, cred: dict | None) -> dict:
    root = Path(root)
    ensure = _ensure_repo(root)
    if not ensure.get("ok"):
        return {"ok": False, "code": "no_repo",
                "detail": ensure.get("detail") or "工作区尚未纳入版本线"}
    code, dirty, _ = _run(root, "status", "--porcelain")
    if code == 0 and dirty.strip():
        snap = _snapshot(root, kind="pull", session_id=None, message_id=None,
                         label=None, outcome=None)
        if not snap.get("ok"):
            return {"ok": False, "code": "unknown", "detail": snap.get("detail") or "拉取前快照失败"}
    # 快照后仍脏 = 有被凭据扫描拦下的文件留在工作区：不拉取（避免覆盖），明确拒绝
    code, dirty, _ = _run(root, "status", "--porcelain")
    if code == 0 and dirty.strip():
        return {"ok": False, "code": "dirty",
                "detail": "工作区有被凭据扫描拦下、未入版本线的改动，请先处理后重试"}
    branch = _branch(root)
    if not branch:
        return {"ok": False, "code": "no_branch", "detail": "无法确定当前分支"}
    f = _fetch_remote(root, url, branch, cred)
    if not f["ok"]:
        return {"ok": False, "code": f["code"], "detail": f["detail"]}
    if not f["remote_has_branch"]:
        return {"ok": False, "code": "no_remote_branch", "detail": "远端还没有可拉取的分支"}
    ahead, behind = _rev_counts(root)
    if ahead == 0 and behind == 0:
        _c, sha, _ = _run(root, "rev-parse", "--short", "HEAD")
        return {"ok": True, "pulled": False, "reason": "up-to-date", "sha": sha.strip()}
    anc = _run(root, "merge-base", "--is-ancestor", "HEAD", "FETCH_HEAD")[0]
    if anc != 0:
        if behind == 0:
            return {"ok": False, "code": "ahead", "ahead": ahead, "behind": behind,
                    "detail": "本地有未推送的提交：请先推送；分叉时请到托管平台处理（不自动合并）"}
        return {"ok": False, "code": "diverged", "ahead": ahead, "behind": behind,
                "detail": "本地与远端已分叉，需人工处理（不自动合并 / 变基）"}
    code, _out, err = _run(root, "merge", "--ff-only", "FETCH_HEAD")
    if code != 0:
        c, d = _classify_git_error(err)
        return {"ok": False, "code": c, "detail": d}
    _c, sha, _ = _run(root, "rev-parse", "--short", "HEAD")
    return {"ok": True, "pulled": True, "commits": behind, "sha": sha.strip(), "branch": branch}


def _cancel_pending_save(root: Path) -> None:
    """推 / 拉前取消挂起的保存 debounce：未提交改动由本操作的快照统一收口一次。"""
    key = _timer_key(root)
    task = _save_timers.pop(key, None)
    if task is not None and not task.done():
        task.cancel()


async def remote_status(root: Path, url: str, *, cred: dict | None = None) -> dict:
    async with lock_for(root):
        return await asyncio.to_thread(_remote_status, Path(root), url, cred)


async def push(root: Path, url: str, *, cred: dict | None = None, confirm: bool = False) -> dict:
    _cancel_pending_save(Path(root))
    async with lock_for(root):
        return await asyncio.to_thread(_push, Path(root), url, cred, confirm)


async def pull(root: Path, url: str, *, cred: dict | None = None) -> dict:
    _cancel_pending_save(Path(root))
    async with lock_for(root):
        return await asyncio.to_thread(_pull, Path(root), url, cred)
