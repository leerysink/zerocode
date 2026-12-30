# tests/test_git_remote_push_api.py
"""推送与同步状态端点（票 005）：编排、令牌缺失、needs_confirm 往返、权限与不回显。"""
import pytest
from sqlalchemy import text

from app.services import git_remote, workspace_git

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _isolated_key(tmp_path, monkeypatch):
    monkeypatch.delenv("ZEROCODE_GIT_TOKEN_KEY", raising=False)
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path / "datadir"))


async def _ws(client, tmp_path, name="ws", *, with_remote=True):
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    ws = (await client.post("/api/workspaces", json={"root_path": str(d)})).json()
    wid = ws["id"]
    if with_remote:
        r = await client.put("/api/fs/git/remote", json={
            "workspace_id": wid, "url": "https://gitee.com/u/r.git"})
        assert r.status_code == 200, r.text
    return wid, d


async def _save_token(client, monkeypatch, provider="gitee", token="gitee-token-1234"):
    async def fake_verify(p, t, *, transport=None):
        assert p == provider and t == token
        return "gitee-user"

    monkeypatch.setattr(git_remote, "verify_token", fake_verify)
    r = await client.put("/api/git/tokens", json={"provider": provider, "token": token})
    assert r.status_code == 200, r.text


async def test_push_needs_confirm_roundtrip_and_uses_operator_token(client, tmp_path, monkeypatch):
    wid, root = await _ws(client, tmp_path)
    calls = []

    async def fake_push(proot, url, *, cred=None, confirm=False):
        calls.append({"root": str(proot), "url": url, "cred": cred, "confirm": confirm})
        if not confirm:
            return {"ok": False, "code": "needs_confirm", "blocked": ["cfg.py"],
                    "detail": "历史中发现 1 个疑似含凭据的文件，推送会把它们外发"}
        return {"ok": True, "pushed": True, "sha": "abcdef1", "branch": "master"}

    monkeypatch.setattr(workspace_git, "push", fake_push)

    # 未配置令牌：明确提示去设置页配 Gitee 令牌，不调 git
    r0 = await client.post("/api/fs/git/push", json={"workspace_id": wid})
    assert r0.status_code == 200
    assert r0.json()["ok"] is False and r0.json()["code"] == "no_token"
    assert "Gitee 令牌" in r0.json()["detail"]
    assert calls == []

    await _save_token(client, monkeypatch)
    r1 = await client.post("/api/fs/git/push", json={"workspace_id": wid})
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["ok"] is False and b1["code"] == "needs_confirm" and b1["blocked"] == ["cfg.py"]
    assert "gitee-token-1234" not in r1.text

    r2 = await client.post("/api/fs/git/push", json={"workspace_id": wid, "confirm": True})
    assert r2.status_code == 200 and r2.json()["ok"] is True and r2.json()["pushed"] is True

    assert len(calls) == 2
    assert calls[0]["url"] == "https://gitee.com/u/r.git"
    assert calls[0]["root"] == str(root)
    assert calls[0]["confirm"] is False and calls[1]["confirm"] is True
    assert calls[0]["cred"] == {"username": "gitee-user", "token": "gitee-token-1234"}
    assert "gitee-token-1234" not in r2.text


async def test_push_and_status_not_configured_and_status_no_token(client, tmp_path, monkeypatch):
    wid, _root = await _ws(client, tmp_path, with_remote=False)
    p = await client.post("/api/fs/git/push", json={"workspace_id": wid})
    assert p.status_code == 200
    assert p.json()["ok"] is False and p.json()["code"] == "not_configured"
    st = await client.post("/api/fs/git/remote/status", json={"workspace_id": wid})
    assert st.status_code == 200
    assert st.json()["known"] is False and st.json()["code"] == "not_configured"

    r = await client.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://gitee.com/u/r.git"})
    assert r.status_code == 200
    st2 = await client.post("/api/fs/git/remote/status", json={"workspace_id": wid})
    b2 = st2.json()
    assert b2["known"] is False and b2["code"] == "no_token"
    assert "Gitee 令牌" in b2["detail"]

    await _save_token(client, monkeypatch)
    calls = []

    async def fake_status(proot, url, *, cred=None):
        calls.append({"url": url, "cred": cred})
        return {"ok": True, "known": True, "ahead": 1, "behind": 0,
                "branch": "master", "remote_has_branch": True}

    monkeypatch.setattr(workspace_git, "remote_status", fake_status)
    st3 = await client.post("/api/fs/git/remote/status", json={"workspace_id": wid})
    assert st3.status_code == 200
    b3 = st3.json()
    assert b3["known"] is True and b3["ahead"] == 1 and b3["behind"] == 0
    assert calls[0]["url"] == "https://gitee.com/u/r.git"
    assert calls[0]["cred"]["token"] == "gitee-token-1234"


async def test_gitlab_remote_push_status_pull_use_gitlab_token_and_label(client, tmp_path, monkeypatch):
    wid, root = await _ws(client, tmp_path, with_remote=False)

    async def fake_verify(provider, token, *, instance=None, transport=None):
        assert provider == "gitlab" and instance == "https://gitlab.corp.example"
        return "gl-user"

    monkeypatch.setattr(git_remote, "verify_token", fake_verify)
    r = await client.put("/api/git/tokens", json={
        "provider": "gitlab", "token": "glpat-token-1234",
        "instance": "https://gitlab.corp.example"})
    assert r.status_code == 200, r.text
    r = await client.put("/api/fs/git/remote", json={
        "workspace_id": wid, "url": "https://gitlab.corp.example/team/app.git"})
    assert r.status_code == 200, r.text
    assert r.json()["provider"] == "gitlab" and r.json()["auth_provider"] == "gitlab"

    # 删掉令牌：推送 / 状态提示「GitLab 令牌」
    assert (await client.delete("/api/git/tokens", params={"provider": "gitlab"})).status_code == 200
    p0 = await client.post("/api/fs/git/push", json={"workspace_id": wid})
    assert p0.json()["ok"] is False and p0.json()["code"] == "no_token"
    assert "GitLab 令牌" in p0.json()["detail"]
    st0 = await client.post("/api/fs/git/remote/status", json={"workspace_id": wid})
    assert st0.json()["known"] is False and st0.json()["code"] == "no_token"
    assert "GitLab 令牌" in st0.json()["detail"]

    # 重新配令牌：推送 / 状态 / 拉取都用该账号 GitLab 凭据
    r = await client.put("/api/git/tokens", json={
        "provider": "gitlab", "token": "glpat-token-1234",
        "instance": "https://gitlab.corp.example"})
    assert r.status_code == 200, r.text
    calls = []

    async def fake_push(proot, url, *, cred=None, confirm=False):
        calls.append({"root": str(proot), "url": url, "cred": cred})
        return {"ok": True, "pushed": True, "sha": "abcdef1", "branch": "master"}

    monkeypatch.setattr(workspace_git, "push", fake_push)
    p1 = await client.post("/api/fs/git/push", json={"workspace_id": wid})
    assert p1.status_code == 200 and p1.json()["ok"] is True
    assert calls[0]["url"] == "https://gitlab.corp.example/team/app.git"
    assert calls[0]["root"] == str(root)
    assert calls[0]["cred"]["username"] == "gl-user"
    assert calls[0]["cred"]["token"] == "glpat-token-1234"
    assert "glpat-token-1234" not in p1.text

    st_calls = []

    async def fake_status(proot, url, *, cred=None):
        st_calls.append(cred)
        return {"ok": True, "known": True, "ahead": 0, "behind": 0,
                "branch": "master", "remote_has_branch": True}

    monkeypatch.setattr(workspace_git, "remote_status", fake_status)
    st1 = await client.post("/api/fs/git/remote/status", json={"workspace_id": wid})
    assert st1.json()["known"] is True and st_calls[0]["token"] == "glpat-token-1234"

    pull_calls = []

    async def fake_pull(proot, url, *, cred=None):
        pull_calls.append(cred)
        return {"ok": True, "pulled": False, "branch": "master"}

    monkeypatch.setattr(workspace_git, "pull", fake_pull)
    pl = await client.post("/api/fs/git/pull", json={"workspace_id": wid})
    assert pl.status_code == 200 and pl.json()["ok"] is True
    assert pull_calls[0]["username"] == "gl-user" and pull_calls[0]["token"] == "glpat-token-1234"


async def test_push_permissions_stranger_404_and_collaborator_allowed(
        two_auth_clients, tmp_path, monkeypatch):
    alice, bob = two_auth_clients
    sf = alice.app.state.session_factory
    alice_uid = (await alice.get("/api/auth/me")).json()["id"]
    bob_uid = (await bob.get("/api/auth/me")).json()["id"]
    wid, _root = await _ws(alice, tmp_path, name="shared-ws")

    async def fake_push(proot, url, *, cred=None, confirm=False):
        return {"ok": True, "pushed": True, "sha": "abc1234", "branch": "master"}

    monkeypatch.setattr(workspace_git, "push", fake_push)

    # 陌生人 404
    assert (await bob.post("/api/fs/git/push", json={"workspace_id": wid})).status_code == 404
    assert (await bob.post("/api/fs/git/remote/status",
                           json={"workspace_id": wid})).status_code == 404

    async with sf() as s:
        aid = (await s.execute(text(
            "INSERT INTO app_project (workspace_id, name, slug, scale, stack, prod_port, "
            "dev_port, owner_user_id, status_prod) VALUES (:w, 'sh', 'zcsh1', 'small', "
            "'vue3-fastapi', 8490, 8491, :o, 'stopped') RETURNING id"),
            {"w": wid, "o": alice_uid})).scalar()
        await s.execute(text(
            "INSERT INTO app_share (app_id, user_id, created_by) VALUES (:a, :u, :c)"),
            {"a": aid, "u": bob_uid, "c": alice_uid})
        await s.commit()

    # 协作者同权，但用各自令牌：bob 没配令牌 → no_token（不是 404/403）
    r = await bob.post("/api/fs/git/push", json={"workspace_id": wid})
    assert r.status_code == 200
    assert r.json()["code"] == "no_token"
    await _save_token(bob, monkeypatch)
    r2 = await bob.post("/api/fs/git/push", json={"workspace_id": wid})
    assert r2.status_code == 200 and r2.json()["ok"] is True
