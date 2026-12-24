# tests/test_git_history_api.py
"""工作区版本线的 HTTP 端点（007）与保存钩子（005）：与 test_files_api 同形，打端点。"""
import pytest

from app.services import workspace_git


async def _ws(client, tmp_path):
    return (await client.post("/api/workspaces", json={"root_path": str(tmp_path)})).json()


@pytest.mark.asyncio
async def test_log_diff_revert_roundtrip_and_save_hook(client, tmp_path, monkeypatch):
    monkeypatch.setattr(workspace_git, "SAVE_DEBOUNCE_SECONDS", 3600)  # 测试不真等窗口
    ws = await _ws(client, tmp_path)
    wid = ws["id"]
    (tmp_path / "a.txt").write_text("original\n", encoding="utf-8", newline="")
    res = await workspace_git.ensure_repo(tmp_path)
    assert res["ok"] is True
    base_sha = (await workspace_git.history(tmp_path))["commits"][0]["sha"]

    # 工作台保存 → debounce 登记 → flush 落一条「手动保存」提交（005）
    r = await client.put("/api/files/save",
                         json={"workspace_id": wid, "path": "a.txt", "content": "changed\n"})
    assert r.status_code == 200
    flushed = await workspace_git.flush_pending_save(tmp_path)
    assert flushed["committed"] is True
    assert "手动保存" in (await workspace_git.history(tmp_path))["commits"][0]["subject"]

    # 历史（007）
    log = (await client.get(f"/api/fs/git/log?workspace_id={wid}")).json()
    assert log["ok"] is True and log["pending"] is False
    origins = [c["origin"] for c in log["commits"]]
    assert origins[:2] == ["save", "baseline"]
    assert log["commits"][0]["sha"] and log["commits"][0]["short"]

    # diff（007）
    d = (await client.get("/api/fs/git/diff",
                          params={"workspace_id": wid, "sha": base_sha})).json()
    assert d["ok"] is True and "+original" in d["diff"]

    # 回滚（007）：revert 式新提交，磁盘回到基线内容
    rr = await client.post("/api/fs/git/revert", json={"workspace_id": wid, "sha": base_sha})
    assert rr.status_code == 200 and rr.json()["committed"] is True
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "original\n"
    log2 = (await client.get(f"/api/fs/git/log?workspace_id={wid}")).json()
    assert log2["commits"][0]["origin"] == "revert"
    assert len(log2["commits"]) == 3, "历史只长不短：回滚也是新提交"


@pytest.mark.asyncio
async def test_git_api_rejects_bad_sha_and_protected_paths(client, tmp_path):
    ws = await _ws(client, tmp_path)
    wid = ws["id"]
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / ".env").write_text("SECRET=1\n", encoding="utf-8", newline="")
    # 保留区判定以「盘上有 app.json」为应用工作区的凭据（guard.is_protected）
    (tmp_path / "app.json").write_text('{"slug":"demo","stack":"vue3-fastapi"}',
                                       encoding="utf-8", newline="")
    await workspace_git.ensure_repo(tmp_path)
    bad = await client.get("/api/fs/git/diff", params={"workspace_id": wid, "sha": "../etc"})
    assert bad.status_code == 400
    prot = await client.post("/api/fs/git/revert",
                             json={"workspace_id": wid, "sha": "deadbeef", "path": "deploy/.env"})
    assert prot.status_code == 403
    unknown = await client.post("/api/fs/git/revert", json={"workspace_id": wid, "sha": "deadbeef"})
    assert unknown.status_code == 400


@pytest.mark.asyncio
async def test_git_api_is_member_scoped(two_auth_clients, tmp_path):
    """非成员一律 404（不给探测留差异）；读面放行的是被共享者、不是路人。"""
    owner, stranger = two_auth_clients
    ws = await _ws(owner, tmp_path)
    wid = ws["id"]
    await workspace_git.ensure_repo(tmp_path)
    assert (await owner.get(f"/api/fs/git/log?workspace_id={wid}")).status_code == 200
    assert (await stranger.get(f"/api/fs/git/log?workspace_id={wid}")).status_code == 404
    assert (await stranger.post("/api/fs/git/revert",
                                json={"workspace_id": wid, "sha": "deadbeef"})).status_code == 404
