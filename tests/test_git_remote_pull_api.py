# tests/test_git_remote_pull_api.py
"""仅快进拉取端点（票 006）：编排透传、拒绝语义、令牌与权限。"""
import pytest
from sqlalchemy import text

from app.services import git_remote, workspace_git

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _isolated_key(tmp_path, monkeypatch):
    monkeypatch.delenv("ZEROCODE_GIT_TOKEN_KEY", raising=False)
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path / "datadir"))


async def _ws(client, tmp_path, name="ws"):
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    ws = (await client.post("/api/workspaces", json={"root_path": str(d)})).json()
    wid = ws["id"]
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


async def test_pull_success_up_to_date_and_refusals_passthrough(client, tmp_path, monkeypatch):
    wid, root = await _ws(client, tmp_path)
    calls = []

    async def fake_pull(proot, url, *, cred=None):
        calls.append({"root": str(proot), "url": url, "cred": cred})
        return {"ok": True, "pulled": True, "commits": 2, "sha": "abc1234", "branch": "master"}

    monkeypatch.setattr(workspace_git, "pull", fake_pull)
    r0 = await client.post("/api/fs/git/pull", json={"workspace_id": wid})
    assert r0.status_code == 200 and r0.json()["code"] == "no_token"
    assert calls == []

    await _save_token(client, monkeypatch)
    r1 = await client.post("/api/fs/git/pull", json={"workspace_id": wid})
    assert r1.status_code == 200 and r1.json()["pulled"] is True and r1.json()["commits"] == 2
    assert calls[0]["url"] == "https://gitee.com/u/r.git"
    assert calls[0]["root"] == str(root)
    assert calls[0]["cred"] == {"username": "gitee-user", "token": "gitee-token-1234"}
    assert "gitee-token-1234" not in r1.text

    async def fake_up_to_date(proot, url, *, cred=None):
        return {"ok": True, "pulled": False, "reason": "up-to-date", "sha": "abc1234"}

    monkeypatch.setattr(workspace_git, "pull", fake_up_to_date)
    r2 = await client.post("/api/fs/git/pull", json={"workspace_id": wid})
    assert r2.status_code == 200 and r2.json()["pulled"] is False

    async def fake_diverged(proot, url, *, cred=None):
        return {"ok": False, "code": "diverged", "ahead": 1, "behind": 2,
                "detail": "本地与远端已分叉，需人工处理（不自动合并 / 变基）"}

    monkeypatch.setattr(workspace_git, "pull", fake_diverged)
    r3 = await client.post("/api/fs/git/pull", json={"workspace_id": wid})
    b3 = r3.json()
    assert r3.status_code == 200 and b3["ok"] is False and b3["code"] == "diverged"
    assert b3["ahead"] == 1 and b3["behind"] == 2


async def test_pull_not_configured(client, tmp_path):
    d = tmp_path / "ws2"
    d.mkdir()
    ws = (await client.post("/api/workspaces", json={"root_path": str(d)})).json()
    r = await client.post("/api/fs/git/pull", json={"workspace_id": ws["id"]})
    assert r.status_code == 200
    assert r.json()["ok"] is False and r.json()["code"] == "not_configured"


async def test_pull_permissions_stranger_404_and_collaborator_allowed(
        two_auth_clients, tmp_path, monkeypatch):
    alice, bob = two_auth_clients
    sf = alice.app.state.session_factory
    alice_uid = (await alice.get("/api/auth/me")).json()["id"]
    bob_uid = (await bob.get("/api/auth/me")).json()["id"]
    wid, _root = await _ws(alice, tmp_path, name="shared-pull")

    async def fake_pull(proot, url, *, cred=None):
        return {"ok": True, "pulled": True, "commits": 1, "sha": "abc1234", "branch": "master"}

    monkeypatch.setattr(workspace_git, "pull", fake_pull)
    assert (await bob.post("/api/fs/git/pull", json={"workspace_id": wid})).status_code == 404

    async with sf() as s:
        aid = (await s.execute(text(
            "INSERT INTO app_project (workspace_id, name, slug, scale, stack, prod_port, "
            "dev_port, owner_user_id, status_prod) VALUES (:w, 'sh', 'zcsh2', 'small', "
            "'vue3-fastapi', 8492, 8493, :o, 'stopped') RETURNING id"),
            {"w": wid, "o": alice_uid})).scalar()
        await s.execute(text(
            "INSERT INTO app_share (app_id, user_id, created_by) VALUES (:a, :u, :c)"),
            {"a": aid, "u": bob_uid, "c": alice_uid})
        await s.commit()

    await _save_token(bob, monkeypatch)
    r = await bob.post("/api/fs/git/pull", json={"workspace_id": wid})
    assert r.status_code == 200 and r.json()["pulled"] is True
