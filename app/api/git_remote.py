# app/api/git_remote.py
"""工作区版本线远端仓库的 HTTP 端点（ADR-0103）：用户令牌、远端配置、推送与快进拉取。"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.files import _root_of
from app.services import git_remote

router = APIRouter(prefix="/api")


def _err(e: git_remote.GitRemoteError) -> JSONResponse:
    # detail 恒是给人看的字符串；code 给调用方/测试分流（绝不能把令牌拼进任一个）
    return JSONResponse(status_code=400, content={"detail": e.detail, "code": e.code})


class TokenIn(BaseModel):
    provider: str
    token: str
    instance: str | None = None


@router.get("/git/tokens")
async def git_tokens_list(request: Request):
    return await git_remote.list_tokens(request.app.state.session_factory,
                                        request.state.actor["id"])


@router.put("/git/tokens")
async def git_tokens_save(request: Request, body: TokenIn):
    try:
        return await git_remote.save_token(request.app.state.session_factory,
                                           request.state.actor["id"], body.provider, body.token,
                                           instance=body.instance)
    except git_remote.GitRemoteError as e:
        return _err(e)


@router.delete("/git/tokens")
async def git_tokens_delete(request: Request, provider: str):
    try:
        return await git_remote.delete_token(request.app.state.session_factory,
                                             request.state.actor["id"], provider)
    except git_remote.GitRemoteError as e:
        return _err(e)


# ---------- 应用级远端配置（工作区端点；判权复用 files._root_of，协作者同权） ----------


class RemoteIn(BaseModel):
    workspace_id: int
    url: str | None = None
    auth_provider: str | None = None
    auto_push: bool | None = None


@router.get("/fs/git/remote")
async def fs_git_remote_get(request: Request, workspace_id: int):
    await _root_of(request, workspace_id)
    cfg = await git_remote.get_remote_config(request.app.state.session_factory, workspace_id)
    return git_remote.public_remote(cfg)


@router.put("/fs/git/remote")
async def fs_git_remote_put(request: Request, body: RemoteIn):
    await _root_of(request, body.workspace_id)
    try:
        return await git_remote.put_remote_config(
            request.app.state.session_factory, body.workspace_id,
            request.state.actor["id"], url=body.url, auth_provider=body.auth_provider,
            auto_push=body.auto_push)
    except git_remote.GitRemoteError as e:
        return _err(e)


@router.delete("/fs/git/remote")
async def fs_git_remote_delete(request: Request, workspace_id: int):
    await _root_of(request, workspace_id)
    return await git_remote.delete_remote_config(request.app.state.session_factory, workspace_id)


# ---------- 推送 / 状态 / 拉取（票 005 / 006） ----------

class WorkspaceIn(BaseModel):
    workspace_id: int


class PushIn(BaseModel):
    workspace_id: int
    confirm: bool = False


@router.post("/fs/git/push")
async def fs_git_push(request: Request, body: PushIn):
    root = await _root_of(request, body.workspace_id)
    return await git_remote.workspace_push(
        request.app.state.session_factory, body.workspace_id, root,
        request.state.actor["id"], confirm=body.confirm)


@router.post("/fs/git/remote/status")
async def fs_git_remote_status(request: Request, body: WorkspaceIn):
    root = await _root_of(request, body.workspace_id)
    return await git_remote.workspace_status(
        request.app.state.session_factory, body.workspace_id, root,
        request.state.actor["id"])


@router.post("/fs/git/pull")
async def fs_git_pull(request: Request, body: WorkspaceIn):
    root = await _root_of(request, body.workspace_id)
    return await git_remote.workspace_pull(
        request.app.state.session_factory, body.workspace_id, root,
        request.state.actor["id"])


class CreateRepoIn(BaseModel):
    workspace_id: int
    provider: str
    name: str
    private: bool = True


@router.post("/fs/git/remote/create")
async def fs_git_remote_create(request: Request, body: CreateRepoIn):
    await _root_of(request, body.workspace_id)
    try:
        return await git_remote.create_and_bind(
            request.app.state.session_factory, body.workspace_id, request.state.actor["id"],
            body.provider, body.name, private=body.private)
    except git_remote.GitRemoteError as e:
        return _err(e)
