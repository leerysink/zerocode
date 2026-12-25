import os
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from fastapi import APIRouter, Request, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from app.agent.tools import BINARY_EXTS, MAX_READ_BYTES, resolve_in_workspace
from app.deploy.errors import DeployError
from app.workspace_ignore import IGNORE_DIRS, IGNORE_PATH_TAILS  # noqa: F401  re-export 给既有调用点
from app.workspace_ignore import is_ignored_dir as _is_ignored_dir

router = APIRouter(prefix="/api")

async def _root_of(request: Request, ws_id: int, *, owner_only: bool = False) -> Path:
    """工作区根目录统一接缝（fs_tree/fs_ls/download/read/save/open-folder 共用）：
    判权走 `app_service.workspace_role` 单点（Ticket 000）——不属于自己的工作区、不存在、
    无主遗留行同一 404，不给探测留差异。

    被共享者（Ticket 005）读面放行；写端点传 `owner_only=True`——已可见但无权是 403，
    与规格 §5.6 同口径。`deploy/` 的服务端围栏在下面各端点另行执行，不因共享放宽。
    """
    from sqlalchemy import text
    from app.services import app_service
    sf = request.app.state.session_factory
    role = await app_service.workspace_role(sf, ws_id, request.state.actor["id"])
    if role is None:
        raise HTTPException(404, "工作区不存在")
    if owner_only:
        try:
            app_service.require_owner(role)
        except DeployError as e:
            raise HTTPException(e.status, str(e))
    async with sf() as s:
        root = (await s.execute(text(
            "SELECT root_path FROM workspace WHERE id=:i"), {"i": ws_id})).scalar()
    return Path(root)

@router.get("/fs/tree")
async def fs_tree(request: Request, workspace_id: int):
    root = await _root_of(request, workspace_id)
    from app.deploy.guard import is_secret_read  # 应用工作区隐藏平台保留区（终审 M-3），普通工作区恒 False 零影响

    def build(d: Path, depth: int) -> list:
        if depth > 8:
            return []
        out = []
        try:
            children = sorted(d.iterdir(), key=lambda x: (x.is_file(), x.name.lower()))
        except (PermissionError, OSError):
            return []
        for child in children[:500]:
            if child.is_dir():
                if _is_ignored_dir(child.relative_to(root).parts) or is_secret_read(root, str(child.relative_to(root))):
                    continue
                out.append({"name": child.name, "path": str(child.relative_to(root)),
                            "type": "dir", "children": build(child, depth + 1)})
            else:
                out.append({"name": child.name, "path": str(child.relative_to(root)), "type": "file"})
        return out

    return build(root, 0)


def _rel_of(p: Path, root: Path) -> str:
    """相对工作区根的 posix 路径（根自身为空串）。前端面包屑按 / 逐级切，不吃 Windows 反斜杠。"""
    return "" if p == root else p.relative_to(root).as_posix()


@router.get("/fs/ls")
async def fs_ls(request: Request, workspace_id: int, path: str = ""):
    """内置「类桌面」文件管理器的数据源：只列单层（不递归、不拉全树），目录优先 + 名称升序。

    忽略判据与 /fs/tree 共用 `_is_ignored_dir`；path 必须是工作区内相对路径，越界/绝对路径 400。
    """
    root = await _root_of(request, workspace_id)
    from app.deploy.guard import is_secret_read
    if is_secret_read(root, path):
        raise HTTPException(403, "deploy/ 由平台管理，凭据不可读取")
    try:
        d = resolve_in_workspace(root, path)
    except Exception as e:
        raise HTTPException(400, str(e))
    if not d.exists():
        raise HTTPException(404, "目录不存在")
    if not d.is_dir():
        raise HTTPException(400, "不是目录")
    try:
        children = sorted(d.iterdir(), key=lambda x: (x.is_file(), x.name.lower()))
    except (PermissionError, OSError):
        children = []  # 无权读时给空列表，与 /fs/tree 同口径（不抛 500）
    entries = []
    for child in children:
        is_dir = child.is_dir()
        if is_dir and (_is_ignored_dir(child.relative_to(root).parts)
                       or is_secret_read(root, _rel_of(child, root))):
            continue
        try:
            st = child.stat()
        except OSError:
            continue  # 悬空软链等读不到元信息的条目直接跳过，不让一行坏数据打挂整页
        entries.append({"name": child.name, "path": _rel_of(child, root), "is_dir": is_dir,
                        "size": 0 if is_dir else st.st_size, "mtime": st.st_mtime})
    return {"path": _rel_of(d, root), "parent": None if d == root else _rel_of(d.parent, root),
            "entries": entries}


@router.get("/fs/download")
async def fs_download(request: Request, workspace_id: int, path: str, inline: bool = False):
    """单文件下载。与预览不同：这里不限二进制、不限 200KB——那两条限制只服务于文本查看。

    inline=1 是 Markdown 渲染视图的图片通道：不传 filename 就不产生
    Content-Disposition: attachment，浏览器按 <img> 内联渲染而不是弹下载。
    """
    root = await _root_of(request, workspace_id)
    from app.deploy.guard import is_secret_read
    if is_secret_read(root, path):
        raise HTTPException(403, "deploy/ 由平台管理，凭据不可下载")
    try:
        f = resolve_in_workspace(root, path)
    except Exception as e:
        raise HTTPException(400, str(e))
    if not f.is_file():  # 目录与不存在统一 404，不给探测留差异
        raise HTTPException(404, "文件不存在")
    if inline:
        return FileResponse(f)
    return FileResponse(f, filename=f.name)


def _safe_unlink(path: str | Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _zip_filename(name: str | None, workspace_id: int) -> str:
    """工作区名-YYYYMMDD-HHmm.zip（服务器本地时区）：非法文件名字符换 _，清洗后为空回退 workspace-<id>。"""
    base = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(name or "")).strip().rstrip(" .")
    return f"{base or f'workspace-{workspace_id}'}-{time.strftime('%Y%m%d-%H%M')}.zip"


def _is_link(p: Path) -> bool:
    """符号链接或 Windows junction（junction 在 pathlib 里不算 is_symlink）。"""
    return p.is_symlink() or getattr(p, "is_junction", lambda: False)()


def _add_tree(root: Path, p: Path, zf: zipfile.ZipFile) -> None:
    """递归收集一项：排除口径跟随文件树可见性（忽略名单 + deploy 保留区），逐文件复检读禁。"""
    from app.deploy.guard import is_secret_read
    parts = p.relative_to(root).parts
    rel = p.relative_to(root).as_posix()
    if _is_link(p):
        # 逃出工作区根的链接不跟随（fail-closed，含 junction）；指回根内的目录链接
        # 同样跳过——目录递归不跟链接，防环
        try:
            p.resolve().relative_to(root)
        except ValueError:
            return
        if p.is_dir():
            return
    if p.is_dir():
        if _is_ignored_dir(parts) or is_secret_read(root, rel):
            return
        try:
            p.resolve().relative_to(root)  # 未识别链接类型的兜底：目录逃逸一律不跟
        except ValueError:
            return
        if rel:  # 工作区根自身不写条目（path="" 合法，表示整包）
            zf.writestr(rel + "/", b"")
        for child in sorted(p.iterdir(), key=lambda x: x.name):
            _add_tree(root, child, zf)
    else:
        if not p.is_file():  # 断链、设备文件等读不到内容的条目跳过
            return
        if is_secret_read(root, rel):
            return
        zf.write(p, arcname=rel)


def build_zip(root: Path, rels: list[str], dest: Path) -> None:
    """把勾选的相对路径递归收集进 dest zip；arcname 恒为工作区相对 posix 路径。

    校验失败抛 HTTPException（400 越界 / 403 deploy 保留区 / 404 不存在或忽略名单），
    不产出缺文件的残包。path="" 表示整个工作区。
    """
    from app.deploy.guard import is_secret_read
    root_r = root.resolve()
    items: list[tuple[tuple[str, ...], Path]] = []
    for rel in rels:
        if is_secret_read(root_r, rel):
            raise HTTPException(403, "deploy/ 由平台管理，凭据不可下载")
        try:
            p = resolve_in_workspace(root_r, rel)
        except Exception as e:
            raise HTTPException(400, str(e))
        parts = p.relative_to(root_r).parts if p != root_r else ()
        # 忽略名单路径与树不可见同口径：本项或任一祖先命中即 404
        if any(_is_ignored_dir(parts[:i]) for i in range(1, len(parts) + 1)):
            raise HTTPException(404, f"路径不存在: {rel}")
        if not p.exists():
            raise HTTPException(404, f"路径不存在: {rel}")
        items.append((parts, p))
    # 嵌套压缩：被已保留祖先覆盖的子路径丢弃（与前端 compactSelection 同判，防手拼请求重复条目）
    items.sort(key=lambda it: len(it[0]))
    kept: list[tuple[tuple[str, ...], Path]] = []
    for parts, p in items:
        if any(parts[:len(k)] == k for k, _ in kept):
            continue
        kept.append((parts, p))
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        for _, p in kept:
            _add_tree(root_r, p, zf)


@router.get("/fs/zip")
async def fs_zip(request: Request, workspace_id: int, path: list[str] = Query(...)):
    """工作区打包下载（spec 2026-12-01）：勾选文件/目录 → zip。读面判权，被共享者可导出。

    同步 zipfile 写临时文件、线程池执行；identity 头让 GZip 中间件直通（不二次压缩已压缩流）。
    """
    root = await _root_of(request, workspace_id)
    from sqlalchemy import text
    sf = request.app.state.session_factory
    async with sf() as s:
        name = (await s.execute(text(
            "SELECT name FROM workspace WHERE id=:i"), {"i": workspace_id})).scalar()
    fd, tmp = tempfile.mkstemp(prefix="zc-export-", suffix=".zip")
    os.close(fd)
    try:
        await run_in_threadpool(build_zip, root, path, Path(tmp))
    except BaseException:
        _safe_unlink(tmp)
        raise
    return FileResponse(tmp, media_type="application/zip",
                        filename=_zip_filename(name, workspace_id),
                        headers={"Content-Encoding": "identity"},
                        background=BackgroundTask(_safe_unlink, tmp))


def open_in_file_manager(target: Path) -> None:
    """分平台调起本机文件管理器。

    刻意用 Popen 且不等退出码：explorer.exe 即便打开成功也返回非 0，等退出码只会把成功判成失败。
    单独成函数是为了让端点测试可替换（见 tests/test_files_api.py），不必真开窗口。
    """
    if sys.platform.startswith("win"):
        subprocess.Popen(["explorer", str(target)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])


class OpenFolderIn(BaseModel):
    workspace_id: int


@router.post("/fs/open-folder")
async def fs_open_folder(request: Request, body: OpenFolderIn):
    """在后端本机的文件管理器里打开工作区根目录。

    只认 workspace_id（不接受任意路径入参），能打开的目录限于平台已登记的工作区根。
    前提是浏览器与后端同机——这点由前端判定（frontend/src/utils/openFolder.js），
    判错或本机没有图形会话时，前端据本端点的非 2xx 降级到内置文件管理器。
    """
    root = await _root_of(request, body.workspace_id, owner_only=True)
    if not root.is_dir():
        raise HTTPException(400, "工作区目录不存在或已被移除")
    try:
        open_in_file_manager(root)
    except OSError as e:
        raise HTTPException(500, f"打开文件夹失败：{e}")
    return {"ok": True, "path": str(root)}

@router.get("/files/read")
async def files_read(request: Request, workspace_id: int, path: str):
    root = await _root_of(request, workspace_id)
    from app.deploy.guard import is_secret_read
    if is_secret_read(root, path):
        raise HTTPException(403, "deploy/ 由平台管理，凭据不可读取")
    try:
        f = resolve_in_workspace(root, path)
    except Exception as e:
        raise HTTPException(400, str(e))
    if not f.is_file():
        raise HTTPException(404, "文件不存在")
    st = f.stat()
    if f.suffix.lower() in BINARY_EXTS or st.st_size > MAX_READ_BYTES:
        raise HTTPException(400, "不支持读取的文件（二进制或超过200KB）")
    # mtime_ns 以十进制字符串出 JSON：纳秒戳约 1.79e18，超过 JS Number 的 2^53 安全整数范围，
    # 走数字会被浏览器舍入（Windows 上约 256ns 一格），回传的 base_mtime_ns 永远对不上磁盘。
    return {"path": path, "content": f.read_text(encoding="utf-8", errors="replace"),
            "mtime_ns": str(st.st_mtime_ns)}

class SaveIn(BaseModel):
    workspace_id: int
    path: str
    content: str
    # 可选：工作台带上打开/上次保存时的版本戳做冲突检测；缺省保留旧的「无条件写」语义
    base_mtime_ns: int | None = None

@router.put("/files/save")
async def files_save(request: Request, body: SaveIn):
    root = await _root_of(request, body.workspace_id, owner_only=True)
    try:
        f = resolve_in_workspace(root, body.path)
    except Exception as e:
        raise HTTPException(400, str(e))
    from app.deploy.guard import is_protected
    if is_protected(root, body.path):
        raise HTTPException(403, "app.json 与 deploy/ 由平台管理，请在应用页操作")
    if body.base_mtime_ns is not None:
        if not f.is_file():
            return JSONResponse(status_code=409, content={
                "detail": "文件已被删除或移动", "mtime_ns": None})
        current = f.stat().st_mtime_ns
        if current != body.base_mtime_ns:
            return JSONResponse(status_code=409, content={
                "detail": "文件已被其他改动，请重新加载后再保存", "mtime_ns": str(current)})
    f.parent.mkdir(parents=True, exist_ok=True)
    # 工作区版本线（ADR-0099 / 票 012）：存量应用首次写盘前补建仓库与基线——
    # 必须在写盘**之前**建库，基线才能等于改动前的磁盘状态。旁路，失败不阻断保存。
    try:
        from app.services import workspace_git as _ws_git
        await _ws_git.ensure_repo(root)
    except Exception:
        pass
    # newline='' 字节保真，避免 Windows 行尾翻转污染目标文件
    f.write_text(body.content, encoding="utf-8", newline="")
    # 手动保存也进版本线，debounce 合并成一条「手动保存」提交。旁路：登记失败不许把保存打成 500。
    try:
        from app.services import workspace_git as _ws_git
        _ws_git.mark_save(root, actor=(request.state.actor or {}).get("nickname"))
    except Exception:
        pass
    return {"ok": True, "mtime_ns": str(f.stat().st_mtime_ns)}


class GitRevertIn(BaseModel):
    workspace_id: int
    sha: str
    path: str | None = None


@router.get("/fs/git/log")
async def fs_git_log(request: Request, workspace_id: int, limit: int = 50, offset: int = 0):
    """工作区版本线（ADR-0099）：读面放行被共享者（与文件浏览同口径）。"""
    from app.services import workspace_git as _ws_git
    root = await _root_of(request, workspace_id)
    return await _ws_git.history(root, limit=limit, offset=offset)


@router.get("/fs/git/diff")
async def fs_git_diff(request: Request, workspace_id: int, sha: str, path: str | None = None):
    from app.services import workspace_git as _ws_git
    root = await _root_of(request, workspace_id)
    res = await _ws_git.diff(root, sha, path)
    if not res.get("ok"):
        raise HTTPException(400, res.get("detail") or "读取 diff 失败")
    return res


@router.post("/fs/git/revert")
async def fs_git_revert(request: Request, body: GitRevertIn):
    """源码回滚 = revert 式新提交；不影响数据库，prod 需重新发布（ADR-0099）。"""
    from app.services import workspace_git as _ws_git
    root = await _root_of(request, body.workspace_id, owner_only=True)
    if body.path:
        from app.deploy.guard import is_protected
        if is_protected(root, body.path):
            raise HTTPException(403, "app.json 与 deploy/ 由平台管理，不可回滚")
    res = await _ws_git.revert(root, body.sha, body.path)
    if not res.get("ok"):
        raise HTTPException(400, res.get("detail") or "回滚失败")
    return res
