# app/agent/git_tools.py
"""版本线的模型侧写工具（ADR-0099 / 票 010）：只给语义，不给 argv。

模型能说的只有「存一版」和「回到某一版」；命令怎么拼、暂存怎么筛、回滚怎么落提交，
全在 `app/services/workspace_git.py`。确认档由注册表的 `CONFIRM_WRITE` 决定，
本模块不重复判——与 write_file 一族同口径。
"""
from pathlib import Path

from app.agent.tools import ToolError, resolve_in_workspace
from app.services import workspace_git

_MAX_LABEL_CHARS = 80


async def git_checkpoint_tool(ctx, args: dict, *, confirmed: bool = False) -> dict:
    """把当前工作区状态存成一版（大改之前的保险）。"""
    args = args if isinstance(args, dict) else {}
    label = str(args.get("label") or "").strip()[:_MAX_LABEL_CHARS]
    res = await workspace_git.snapshot(Path(ctx.root), kind="model",
                                       label=label or None, session_id=ctx.session_id)
    if not res.get("ok"):
        raise ToolError(f"存版失败：{res.get('detail') or res.get('reason')}")
    if not res.get("committed"):
        return {"ok": True, "committed": False, "notice": "工作区没有待提交的改动，未产生新提交"}
    out = {"ok": True, "committed": True, "sha": res["sha"]}
    if res.get("blocked"):
        out["notice"] = f"已存版，但 {len(res['blocked'])} 个疑似含凭据的文件未入版本线"
        out["blocked"] = res["blocked"]
    return out


async def git_revert_tool(ctx, args: dict, *, confirmed: bool = False) -> dict:
    """回滚到指定提交（整仓或单文件）；生成新提交，不删历史，不碰数据库。"""
    args = args if isinstance(args, dict) else {}
    sha = str(args.get("sha") or "").strip()
    if not sha:
        raise ToolError("sha 必填：git log 里的提交号（可用 run_shell 跑只读命令查历史）")
    path = args.get("path")
    if path is not None and str(path).strip():
        from app.deploy.guard import is_protected
        if is_protected(Path(ctx.root), path):
            raise ToolError("app.json 与 deploy/ 由平台管理，AI 不可回滚")
        resolve_in_workspace(ctx.root, path)   # 越界一律拒，与写面同一道 resolve
        path = str(path)
    else:
        path = None
    res = await workspace_git.revert(Path(ctx.root), sha, path, session_id=ctx.session_id)
    if not res.get("ok"):
        raise ToolError(f"回滚失败：{res.get('detail') or res.get('reason')}")
    if not res.get("committed"):
        return {"ok": True, "committed": False, "notice": "工作区已经处于该版本，未产生新提交"}
    return {"ok": True, "committed": True, "sha": res["sha"], "scope": path or "整仓",
            "notice": "已回滚并生成一条新提交；数据库未受影响，prod 需重新发布才变化"}
