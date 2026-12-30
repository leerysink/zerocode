# tests/test_git_remote_config_api.py
"""应用级远端配置（票 003）：URL 校验、保存/局部更新/断开、权限、清理与配置不外显。"""
import pytest
from sqlalchemy import text

from app.deploy import gateway_routes
from app.services import app_service, git_remote

pytestmark = pytest.mark.asyncio


async def _ws(client, tmp_path):
    r = await client.post("/api/workspaces", json={"root_path": str(tmp_path)})
    assert r.status_code == 200, r.text
    return r.json()


async def _make_app(sf, slug, root, owner, prod_port, dev_port):
    async with sf() as s:
        wid = (await s.execute(text(
            "INSERT INTO workspace (name, root_path, owner_user_id) VALUES (:n, :r, :o) "
            "RETURNING id"), {"n": slug, "r": str(root), "o": owner})).scalar()
        aid = (await s.execute(text(
            "INSERT INTO app_project (workspace_id, name, slug, scale, stack, prod_port, "
            "dev_port, owner_user_id, status_prod) VALUES (:w, :n, :s, 'small', 'vue3-fastapi', "
            ":pp, :dp, :o, 'stopped') RETURNING id"),
            {"w": wid, "n": slug, "s": slug, "pp": prod_port, "dp": dev_port, "o": owner})).scalar()
        await s.commit()
    return aid, wid


async def test_remote_config_roundtrip_and_url_validation(client, tmp_path):
    ws = await _ws(client, tmp_path)
    wid = ws["id"]
    g = await client.get("/api/fs/git/remote", params={"workspace_id": wid})
    assert g.status_code == 200 and g.json()["configured"] is False

    for bad in ("http://gitee.com/u/r.git", "git@gitee.com:u/r.git",
                "ssh://git@github.com/u/r.git", "https://user:token@github.com/u/r.git",
                "https://gitee.com/u/r.git?x=1", "https://gitee.com/", ""):
        r = await client.put("/api/fs/git/remote", json={"workspace_id": wid, "url": bad})
        assert r.status_code == 400, bad
        assert r.json()["code"] == "invalid"

    r = await client.put("/api/fs/git/remote",
                         json={"workspace_id": wid, "url": "https://git.example.com/u/r.git"})
    assert r.status_code == 400 and "Gitee 或 GitHub" in r.json()["detail"]

    r = await client.put("/api/fs/git/remote",
                         json={"workspace_id": wid, "url": "https://gitee.com/u/r.git/"})
    assert r.status_code == 200, r.text
    cfg = r.json()
    assert cfg["configured"] is True and cfg["provider"] == "gitee"
    assert cfg["auth_provider"] == "gitee" and cfg["auto_push"] is False
    assert cfg["url"] == "https://gitee.com/u/r.git"

    r2 = await client.put("/api/fs/git/remote", json={"workspace_id": wid, "auto_push": True})
    assert r2.status_code == 200 and r2.json()["auto_push"] is True
    got = (await client.get("/api/fs/git/remote", params={"workspace_id": wid})).json()
    assert got["configured"] is True and got["auto_push"] is True and got["url"].endswith("/r.git")

    r3 = await client.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://git.example.com/u/r.git", "auth_provider": "github"})
    assert r3.status_code == 200
    c3 = r3.json()
    assert c3["provider"] == "custom" and c3["auth_provider"] == "github"
    assert c3["auto_push"] is False, "改绑新地址时自动推回到默认关"

    # 不进通用配置读取面（红线）
    assert f"gitremote.{wid}" not in (await client.get("/api/config")).json()

    assert (await client.delete("/api/fs/git/remote",
                                params={"workspace_id": wid})).status_code == 200
    assert (await client.get("/api/fs/git/remote",
                             params={"workspace_id": wid})).json()["configured"] is False
    r4 = await client.put("/api/fs/git/remote", json={"workspace_id": wid, "auto_push": True})
    assert r4.status_code == 400

    # 不存在的工作区与陌生人一样 404
    r5 = await client.get("/api/fs/git/remote", params={"workspace_id": 999999})
    assert r5.status_code == 404


async def test_remote_config_permissions_collaborator_and_delete_app_cleanup(
        two_auth_clients, tmp_path, monkeypatch):
    alice, bob = two_auth_clients
    sf = alice.app.state.session_factory
    alice_uid = (await alice.get("/api/auth/me")).json()["id"]
    bob_uid = (await bob.get("/api/auth/me")).json()["id"]
    aid, wid = await _make_app(sf, "zcrem1", tmp_path / "a", alice_uid, 8390, 8391)

    assert (await bob.get("/api/fs/git/remote",
                          params={"workspace_id": wid})).status_code == 404
    assert (await bob.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://gitee.com/u/r.git"})).status_code == 404

    async with sf() as s:
        await s.execute(text(
            "INSERT INTO app_share (app_id, user_id, created_by) VALUES (:a, :u, :c)"),
            {"a": aid, "u": bob_uid, "c": alice_uid})
        await s.commit()
    r = await bob.put("/api/fs/git/remote",
                      json={"workspace_id": wid, "url": "https://github.com/u/r.git"})
    assert r.status_code == 200 and r.json()["provider"] == "github"
    assert (await bob.get("/api/fs/git/remote", params={"workspace_id": wid})).json()["configured"]

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(gateway_routes, "refresh", _noop)
    await app_service.delete_app(sf, aid)
    async with sf() as s:
        left = (await s.execute(text("SELECT 1 FROM app_config WHERE key = :k"),
                                {"k": f"gitremote.{wid}"})).first()
    assert left is None


async def test_gitlab_remote_provider_recognition_matrix(client, tmp_path, monkeypatch):
    async def fake_verify(provider, token, *, instance=None, transport=None):
        assert provider == "gitlab"
        return "gl-user"

    monkeypatch.setattr(git_remote, "verify_token", fake_verify)
    ws = await _ws(client, tmp_path)
    wid = ws["id"]

    # 未配置 GitLab 令牌：默认实例 https://gitlab.com
    r = await client.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://gitlab.com/u/r.git"})
    assert r.status_code == 200, r.text
    assert r.json()["provider"] == "gitlab" and r.json()["auth_provider"] == "gitlab"

    async def _save_gitlab(instance):
        r = await client.put("/api/git/tokens", json={
            "provider": "gitlab", "token": "glpat-token-1234", "instance": instance})
        assert r.status_code == 200, r.text

    # 子路径实例：主机 + 前缀匹配
    await _save_gitlab("https://example.com/gitlab")
    r = await client.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://example.com/gitlab/team/app.git/"})
    assert r.status_code == 200, r.text
    assert r.json()["provider"] == "gitlab" and r.json()["auth_provider"] == "gitlab"
    assert r.json()["url"] == "https://example.com/gitlab/team/app.git"

    # 同主机不同前缀：不匹配，仍走 custom（须二选一 Gitee/GitHub）
    r = await client.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://example.com/other/app.git"})
    assert r.status_code == 400 and "Gitee 或 GitHub" in r.json()["detail"]
    r = await client.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://example.com/other/app.git", "auth_provider": "github"})
    assert r.status_code == 200 and r.json()["provider"] == "custom"

    # custom 主机不接受 GitLab 令牌归属
    r = await client.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://git.example.com/u/r.git", "auth_provider": "gitlab"})
    assert r.status_code == 400 and r.json()["code"] == "invalid"
    r = await client.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://git.example.com/u/r.git", "auth_provider": "github"})
    assert r.status_code == 200
    r = await client.put("/api/fs/git/remote", json={"workspace_id": wid, "auth_provider": "gitlab"})
    assert r.status_code == 400 and r.json()["code"] == "invalid"

    # 单实例互斥：实例是自建时 gitlab.com 不再自动判 gitlab
    r = await client.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://gitlab.com/u/r.git"})
    assert r.status_code == 400 and "Gitee 或 GitHub" in r.json()["detail"]

    # 端口也属于实例身份（host+端口须一致）
    await _save_gitlab("https://gitlab.corp:8443")
    r = await client.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://gitlab.corp:8443/team/app.git"})
    assert r.status_code == 200 and r.json()["provider"] == "gitlab"
    r = await client.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://gitlab.corp/team/app.git", "auth_provider": "gitee"})
    assert r.status_code == 200 and r.json()["provider"] == "custom"

    # 实例改回默认：gitlab.com 恢复自动识别
    await _save_gitlab("https://gitlab.com")
    r = await client.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://gitlab.com/u/r.git"})
    assert r.status_code == 200 and r.json()["provider"] == "gitlab"


async def test_delete_workspace_cleans_remote_config(client, tmp_path):
    ws = await _ws(client, tmp_path)
    wid = ws["id"]
    assert (await client.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://gitee.com/u/r.git"})).status_code == 200
    assert (await client.delete(f"/api/workspaces/{wid}")).status_code == 200
    sf = client.app.state.session_factory
    async with sf() as s:
        left = (await s.execute(text("SELECT 1 FROM app_config WHERE key = :k"),
                                {"k": f"gitremote.{wid}"})).first()
    assert left is None
