# tests/test_git_remote_create_api.py
"""代建仓（票 007）：平台请求形状、默认私有、失败不落配置、令牌与权限。"""
import json

import httpx
import pytest

from app.services import git_remote

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _isolated_key(tmp_path, monkeypatch):
    monkeypatch.delenv("ZEROCODE_GIT_TOKEN_KEY", raising=False)
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path / "datadir"))


async def _ws(client, tmp_path, name="ws"):
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    return (await client.post("/api/workspaces", json={"root_path": str(d)})).json()["id"]


async def _save_token(client, monkeypatch, provider="gitee", token="gitee-token-1234"):
    async def fake_verify(p, t, *, transport=None):
        return "gitee-user"

    monkeypatch.setattr(git_remote, "verify_token", fake_verify)
    r = await client.put("/api/git/tokens", json={"provider": provider, "token": token})
    assert r.status_code == 200, r.text


async def test_create_repo_request_shapes_and_failure_mapping():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        seen.append((str(request.url), dict(request.headers), body))
        if "api.github.com" in str(request.url) and body.get("name") == "exists":
            return httpx.Response(422, json={"message": "name already exists"})
        if "api.github.com" in str(request.url) and body.get("name") == "denied":
            return httpx.Response(403, json={"message": "forbidden"})
        if "api.github.com" in str(request.url):
            return httpx.Response(201, json={
                "clone_url": "https://github.com/u1/my-app.git", "full_name": "u1/my-app"})
        return httpx.Response(201, json={"full_name": "u1/my-app"})

    transport = httpx.MockTransport(handler)
    url_g = await git_remote.create_repo("gitee", "tok-g", "my-app", private=True, transport=transport)
    assert url_g == "https://gitee.com/u1/my-app.git"
    url_h = await git_remote.create_repo("github", "tok-h", "my-app", private=False, transport=transport)
    assert url_h == "https://github.com/u1/my-app.git"

    gh_req = [x for x in seen if "api.github.com" in x[0]][0]
    assert gh_req[1]["authorization"] == "Bearer tok-h"
    assert gh_req[2] == {"name": "my-app", "private": False, "auto_init": False}
    g_req = [x for x in seen if "gitee.com" in x[0]][0]
    assert "access_token" not in g_req[0], "令牌不得进查询串"
    assert g_req[1]["authorization"] == "Bearer tok-g"
    assert g_req[2] == {"name": "my-app", "private": True, "auto_init": False}

    with pytest.raises(git_remote.GitRemoteError) as ei:
        await git_remote.create_repo("github", "tok", "exists", transport=transport)
    assert ei.value.code == "invalid"
    with pytest.raises(git_remote.GitRemoteError) as ei2:
        await git_remote.create_repo("github", "tok", "denied", transport=transport)
    assert ei2.value.code == "auth"
    for bad in ("", "a", "bad name!", "-dash", ".dot", "x" * 101):
        with pytest.raises(git_remote.GitRemoteError) as eib:
            await git_remote.create_repo("gitee", "tok", bad, transport=transport)
        assert eib.value.code == "invalid", bad

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(git_remote.GitRemoteError) as eio:
        await git_remote.create_repo("gitee", "tok", "my-app",
                                     transport=httpx.MockTransport(boom))
    assert eio.value.code == "network"


async def test_create_endpoint_binds_remote_and_defaults_private(client, tmp_path, monkeypatch):
    wid = await _ws(client, tmp_path)
    r0 = await client.post("/api/fs/git/remote/create", json={
        "workspace_id": wid, "provider": "gitee", "name": "my-app"})
    assert r0.status_code == 400 and r0.json()["code"] == "no_token"

    await _save_token(client, monkeypatch)
    calls = []

    async def fake_create(provider, token, name, *, private=True, transport=None):
        calls.append({"provider": provider, "token": token, "name": name, "private": private})
        return "https://gitee.com/u1/my-app.git"

    monkeypatch.setattr(git_remote, "create_repo", fake_create)
    r1 = await client.post("/api/fs/git/remote/create", json={
        "workspace_id": wid, "provider": "gitee", "name": "my-app"})
    assert r1.status_code == 200, r1.text
    body = r1.json()
    assert body["configured"] is True and body["url"] == "https://gitee.com/u1/my-app.git"
    assert body["provider"] == "gitee" and body["auth_provider"] == "gitee"
    assert body["auto_push"] is False and body["created"] is True
    assert calls[-1] == {"provider": "gitee", "token": "gitee-token-1234",
                         "name": "my-app", "private": True}
    assert "gitee-token-1234" not in r1.text
    got = (await client.get("/api/fs/git/remote", params={"workspace_id": wid})).json()
    assert got["configured"] is True and got["url"].endswith("/my-app.git")

    # 显式勾选公开 → private=False
    r2 = await client.post("/api/fs/git/remote/create", json={
        "workspace_id": wid, "provider": "gitee", "name": "my-app", "private": False})
    assert r2.status_code == 200 and calls[-1]["private"] is False


async def test_create_failure_does_not_write_config(client, tmp_path, monkeypatch):
    wid = await _ws(client, tmp_path)
    await _save_token(client, monkeypatch)

    async def deny(provider, token, name, *, private=True, transport=None):
        raise git_remote.GitRemoteError("invalid", "gitee 拒绝了建仓请求：仓库名可能已存在或不合规")

    monkeypatch.setattr(git_remote, "create_repo", deny)
    r = await client.post("/api/fs/git/remote/create", json={
        "workspace_id": wid, "provider": "gitee", "name": "dup"})
    assert r.status_code == 400 and r.json()["code"] == "invalid"
    assert "已存在" in r.json()["detail"]
    got = (await client.get("/api/fs/git/remote", params={"workspace_id": wid})).json()
    assert got["configured"] is False

    r2 = await client.post("/api/fs/git/remote/create", json={
        "workspace_id": wid, "provider": "bitbucket", "name": "x-app"})
    assert r2.status_code == 400 and r2.json()["code"] == "invalid"


async def test_gitlab_create_repo_request_shapes_fallback_and_errors():
    seen = []
    base = "https://example.com/gitlab/api/v4/projects"

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        seen.append((str(request.url), dict(request.headers), body))
        if str(request.url) == base and body.get("name") == "web-only":
            return httpx.Response(201, json={"web_url": "https://example.com/gitlab/team/web-only"})
        if str(request.url) == base and body.get("name") == "taken":
            return httpx.Response(400, json={"message": {"name": ["has already been taken"]}})
        if str(request.url) == base and body.get("name") == "denied":
            return httpx.Response(403, json={"message": "403 Forbidden"})
        if str(request.url) == base:
            return httpx.Response(201, json={
                "http_url_to_repo": "https://example.com/gitlab/team/my-app.git"})
        return httpx.Response(404, json={"message": "404 Project Not Found"})

    transport = httpx.MockTransport(handler)
    inst = "https://example.com/gitlab"
    url = await git_remote.create_repo(
        "gitlab", "glpat-tok", "my-app", instance=inst, private=True, transport=transport)
    assert url == "https://example.com/gitlab/team/my-app.git"
    req = seen[0]
    assert req[0] == base
    assert req[1]["private-token"] == "glpat-tok"
    assert "glpat-tok" not in req[0], "令牌不得进查询串"
    assert req[2] == {"name": "my-app", "visibility": "private", "initialize_with_readme": False}
    assert "namespace_id" not in req[2], "落个人命名空间，不带 namespace_id"

    url2 = await git_remote.create_repo(
        "gitlab", "glpat-tok", "web-only", instance=inst, private=False, transport=transport)
    assert url2 == "https://example.com/gitlab/team/web-only.git"
    assert seen[1][2]["visibility"] == "public"

    with pytest.raises(git_remote.GitRemoteError) as ei:
        await git_remote.create_repo(
            "gitlab", "tok", "taken", instance=inst, transport=transport)
    assert ei.value.code == "invalid"
    with pytest.raises(git_remote.GitRemoteError) as ei2:
        await git_remote.create_repo(
            "gitlab", "tok", "denied", instance=inst, transport=transport)
    assert ei2.value.code == "auth"
    with pytest.raises(git_remote.GitRemoteError) as ei3:
        await git_remote.create_repo("gitlab", "tok", "my-app", transport=transport)
    assert ei3.value.code == "invalid"

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(git_remote.GitRemoteError) as ei4:
        await git_remote.create_repo(
            "gitlab", "tok", "my-app", instance=inst, transport=httpx.MockTransport(boom))
    assert ei4.value.code == "network"


async def test_gitlab_create_endpoint_uses_instance_and_binds(client, tmp_path, monkeypatch):
    wid = await _ws(client, tmp_path, name="gl-ws")
    r0 = await client.post("/api/fs/git/remote/create", json={
        "workspace_id": wid, "provider": "gitlab", "name": "my-app"})
    assert r0.status_code == 400 and r0.json()["code"] == "no_token"
    assert "GitLab 令牌" in r0.json()["detail"]
    assert (await client.get("/api/fs/git/remote",
                             params={"workspace_id": wid})).json()["configured"] is False

    async def fake_verify(provider, token, *, instance=None, transport=None):
        return "gl-user"

    monkeypatch.setattr(git_remote, "verify_token", fake_verify)
    r = await client.put("/api/git/tokens", json={
        "provider": "gitlab", "token": "glpat-token-1234",
        "instance": "https://example.com/gitlab"})
    assert r.status_code == 200, r.text

    calls = []

    async def fake_create(provider, token, name, *, instance=None, private=True, transport=None):
        calls.append({"provider": provider, "token": token, "name": name,
                      "instance": instance, "private": private})
        return "https://example.com/gitlab/team/my-app.git"

    monkeypatch.setattr(git_remote, "create_repo", fake_create)
    r1 = await client.post("/api/fs/git/remote/create", json={
        "workspace_id": wid, "provider": "gitlab", "name": "my-app"})
    assert r1.status_code == 200, r1.text
    body = r1.json()
    assert body["configured"] is True and body["created"] is True
    assert body["url"] == "https://example.com/gitlab/team/my-app.git"
    assert body["provider"] == "gitlab" and body["auth_provider"] == "gitlab"
    assert "glpat-token-1234" not in r1.text
    assert calls[-1] == {"provider": "gitlab", "token": "glpat-token-1234", "name": "my-app",
                         "instance": "https://example.com/gitlab", "private": True}
    got = (await client.get("/api/fs/git/remote", params={"workspace_id": wid})).json()
    assert got["configured"] is True and got["provider"] == "gitlab"

    wid2 = await _ws(client, tmp_path, name="gl-ws2")

    async def deny(provider, token, name, *, instance=None, private=True, transport=None):
        raise git_remote.GitRemoteError("invalid", "GitLab 拒绝了建仓请求：仓库名可能已存在或不合规")

    monkeypatch.setattr(git_remote, "create_repo", deny)
    r2 = await client.post("/api/fs/git/remote/create", json={
        "workspace_id": wid2, "provider": "gitlab", "name": "dup"})
    assert r2.status_code == 400 and r2.json()["code"] == "invalid"
    got2 = (await client.get("/api/fs/git/remote", params={"workspace_id": wid2})).json()
    assert got2["configured"] is False


async def test_create_endpoint_permissions(two_auth_clients, tmp_path):
    alice, bob = two_auth_clients
    wid = await _ws(alice, tmp_path, name="alice-ws")
    r = await bob.post("/api/fs/git/remote/create", json={
        "workspace_id": wid, "provider": "gitee", "name": "hijack"})
    assert r.status_code == 404
