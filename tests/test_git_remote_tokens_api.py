# tests/test_git_remote_tokens_api.py
"""用户级远端令牌（票 002）：验证、加密落库、按账号隔离、任何响应不回显明文。"""
import httpx
import pytest
from sqlalchemy import text as sql_text

from app.services import git_remote


@pytest.fixture(autouse=True)
def _isolated_key(tmp_path, monkeypatch):
    """测试不碰仓库 data/ 目录：密钥文件落临时目录。"""
    monkeypatch.delenv("ZEROCODE_GIT_TOKEN_KEY", raising=False)
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path / "datadir"))


@pytest.mark.asyncio
async def test_token_save_list_delete_roundtrip_and_never_echo(client, monkeypatch):
    async def fake_verify(provider, token, *, transport=None):
        assert provider == "gitee" and token == "gitee-secret-token-1234"
        return "gitee-user"

    monkeypatch.setattr(git_remote, "verify_token", fake_verify)
    uid = (await client.get("/api/auth/me")).json()["id"]
    r = await client.put("/api/git/tokens",
                         json={"provider": "gitee", "token": "gitee-secret-token-1234"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["configured"] is True and body["username"] == "gitee-user"
    assert body["masked"] == "…1234"
    assert "gitee-secret-token-1234" not in r.text

    lst = (await client.get("/api/git/tokens")).json()
    assert lst["gitee"]["configured"] is True and lst["gitee"]["masked"] == "…1234"
    assert lst["github"]["configured"] is False
    assert "gitee-secret-token-1234" not in str(lst)

    sf = client.app.state.session_factory
    async with sf() as s:
        row = (await s.execute(sql_text(
            "SELECT value, owner_user_id FROM app_config WHERE key = :k"),
            {"k": f"gitcred.{uid}.gitee"})).first()
    assert row is not None and row[1] == uid
    val = row[0]
    assert val["ciphertext"] and "gitee-secret-token-1234" not in str(val)
    assert val["token_hint"] == "1234" and val["username"] == "gitee-user"

    d = await client.delete("/api/git/tokens", params={"provider": "gitee"})
    assert d.status_code == 200
    assert (await client.get("/api/git/tokens")).json()["gitee"]["configured"] is False


@pytest.mark.asyncio
async def test_invalid_token_is_rejected_and_not_saved(client, monkeypatch):
    async def deny(provider, token, *, transport=None):
        raise git_remote.GitRemoteError("auth", "gitee 令牌无效或权限不足（验证令牌）")

    monkeypatch.setattr(git_remote, "verify_token", deny)
    r = await client.put("/api/git/tokens", json={"provider": "gitee", "token": "bad-token-1234"})
    assert r.status_code == 400
    assert r.json()["code"] == "auth" and "令牌无效" in r.json()["detail"]
    assert (await client.get("/api/git/tokens")).json()["gitee"]["configured"] is False


@pytest.mark.asyncio
async def test_invalid_provider_and_empty_token_rejected(client):
    r = await client.put("/api/git/tokens", json={"provider": "bitbucket", "token": "x" * 12})
    assert r.status_code == 400 and r.json()["code"] == "invalid"
    r2 = await client.put("/api/git/tokens", json={"provider": "gitee", "token": "  "})
    assert r2.status_code == 400 and r2.json()["code"] == "invalid"


@pytest.mark.asyncio
async def test_tokens_are_isolated_per_account(two_auth_clients, monkeypatch):
    alice, bob = two_auth_clients

    async def verify(provider, token, *, transport=None):
        return "alice-login" if token.startswith("alice") else "bob-login"

    monkeypatch.setattr(git_remote, "verify_token", verify)
    assert (await alice.put("/api/git/tokens",
                            json={"provider": "github", "token": "alice-token-aaaa"})).status_code == 200
    bob_view = (await bob.get("/api/git/tokens")).json()
    assert bob_view["github"]["configured"] is False
    assert "alice-login" not in str(bob_view)
    assert (await bob.put("/api/git/tokens",
                          json={"provider": "github", "token": "bob-token-bbbb"})).status_code == 200
    alice_view = (await alice.get("/api/git/tokens")).json()
    bob_own = (await bob.get("/api/git/tokens")).json()
    assert alice_view["github"]["username"] == "alice-login"
    assert bob_own["github"]["username"] == "bob-login"


@pytest.mark.asyncio
async def test_gitlab_token_and_instance_isolated_per_account(two_auth_clients, monkeypatch):
    alice, bob = two_auth_clients

    async def verify(provider, token, *, instance=None, transport=None):
        return "alice-gl" if token.startswith("alice") else "bob-gl"

    monkeypatch.setattr(git_remote, "verify_token", verify)
    r = await alice.put("/api/git/tokens", json={
        "provider": "gitlab", "token": "alice-gl-token-aaaa",
        "instance": "https://gitlab.alice.example"})
    assert r.status_code == 200, r.text
    bob_view = (await bob.get("/api/git/tokens")).json()
    assert bob_view["gitlab"]["configured"] is False and bob_view["gitlab"]["instance"] is None
    assert "alice-gl" not in str(bob_view) and "gitlab.alice.example" not in str(bob_view)

    r2 = await bob.put("/api/git/tokens", json={
        "provider": "gitlab", "token": "bob-gl-token-bbbb",
        "instance": "https://gitlab.bob.example"})
    assert r2.status_code == 200, r2.text
    alice_view = (await alice.get("/api/git/tokens")).json()
    assert alice_view["gitlab"]["instance"] == "https://gitlab.alice.example"
    assert alice_view["gitlab"]["username"] == "alice-gl"
    assert "bob-gl" not in str(alice_view)


@pytest.mark.asyncio
async def test_verify_token_maps_platform_responses():
    def handler(request: httpx.Request) -> httpx.Response:
        # 令牌只走 Authorization 头，绝不进查询串（查询串会被 httpx INFO 日志打出来）
        assert "access_token" not in str(request.url)
        if "gitee.com" in str(request.url):
            if request.headers.get("authorization") == "Bearer good-token":
                return httpx.Response(200, json={"login": "gitee-user"})
            return httpx.Response(401, json={"error": "invalid_token"})
        if request.headers.get("authorization") == "Bearer good-token":
            return httpx.Response(200, json={"login": "octo"})
        return httpx.Response(401, json={"message": "Bad credentials"})

    transport = httpx.MockTransport(handler)
    assert await git_remote.verify_token("gitee", "good-token", transport=transport) == "gitee-user"
    assert await git_remote.verify_token("github", "good-token", transport=transport) == "octo"
    with pytest.raises(git_remote.GitRemoteError) as ei:
        await git_remote.verify_token("gitee", "bad-token", transport=transport)
    assert ei.value.code == "auth"
    with pytest.raises(git_remote.GitRemoteError) as ei2:
        await git_remote.verify_token("github", "wrong", transport=transport)
    assert ei2.value.code == "auth"

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns down", request=request)

    with pytest.raises(git_remote.GitRemoteError) as ei3:
        await git_remote.verify_token("github", "good-token", transport=httpx.MockTransport(boom))
    assert ei3.value.code == "network"


@pytest.mark.asyncio
async def test_get_cred_returns_decrypted_credentials_or_none(client, monkeypatch):
    async def fake_verify(provider, token, *, transport=None):
        return "u1"

    monkeypatch.setattr(git_remote, "verify_token", fake_verify)
    sf = client.app.state.session_factory
    uid = (await client.get("/api/auth/me")).json()["id"]
    assert await git_remote.get_cred(sf, uid, "gitee") is None
    await client.put("/api/git/tokens", json={"provider": "gitee", "token": "gitee-token-9999"})
    cred = await git_remote.get_cred(sf, uid, "gitee")
    assert cred == {"username": "u1", "token": "gitee-token-9999"}


def test_gitlab_instance_normalization_and_matching():
    assert git_remote.normalize_gitlab_instance("https://gitlab.com/") == "https://gitlab.com"
    assert git_remote.normalize_gitlab_instance("https://Example.COM/gitlab/") == "https://example.com/gitlab"
    assert git_remote.normalize_gitlab_instance("https://gitlab.corp:8443") == "https://gitlab.corp:8443"
    for bad in ("http://gitlab.com", "git@gitlab.com:u/r.git", "https://u:t@gitlab.com",
                "https://gitlab.com/x?y=1", "https://gitlab.com/x#frag", "", None):
        with pytest.raises(git_remote.GitRemoteError) as ei:
            git_remote.normalize_gitlab_instance(bad)
        assert ei.value.code == "invalid", bad

    inst = "https://example.com/gitlab"
    assert git_remote.url_under_instance("https://example.com/gitlab/team/app.git", inst)
    assert git_remote.url_under_instance("https://example.com/gitlab", inst)
    assert not git_remote.url_under_instance("https://example.com/gitlab2/app.git", inst)
    assert not git_remote.url_under_instance("https://example.com/other/app.git", inst)
    assert not git_remote.url_under_instance("https://other.com/gitlab/team/app.git", inst)
    assert git_remote.url_under_instance("https://gitlab.com/u/r.git", "https://gitlab.com")
    assert not git_remote.url_under_instance("https://gitlab.com/u/r.git", "https://gitlab.com/gitlab")


@pytest.mark.asyncio
async def test_verify_token_gitlab_uses_instance_and_private_token_header():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("private-token")))
        assert "private_token" not in str(request.url) and "access_token" not in str(request.url)
        if request.headers.get("private-token") == "glpat-good":
            return httpx.Response(200, json={"username": "gl-user", "name": "Git Lab"})
        return httpx.Response(401, json={"message": "401 Unauthorized"})

    transport = httpx.MockTransport(handler)
    login = await git_remote.verify_token(
        "gitlab", "glpat-good", instance="https://gitlab.corp.example/gitlab/", transport=transport)
    assert login == "gl-user", "GitLab 取 username 而不是显示名 name"
    assert seen[0] == ("https://gitlab.corp.example/gitlab/api/v4/user", "glpat-good")
    with pytest.raises(git_remote.GitRemoteError) as ei:
        await git_remote.verify_token("gitlab", "glpat-bad",
                                      instance="https://gitlab.corp.example/gitlab", transport=transport)
    assert ei.value.code == "auth"
    with pytest.raises(git_remote.GitRemoteError) as ei2:
        await git_remote.verify_token("gitlab", "glpat-good", transport=transport)
    assert ei2.value.code == "invalid"


@pytest.mark.asyncio
async def test_gitlab_token_paired_save_semantics_and_instance_echo(client, monkeypatch):
    seen = []

    async def fake_verify(provider, token, *, instance=None, transport=None):
        seen.append((provider, token, instance))
        if token != "glpat-good-1234":
            raise git_remote.GitRemoteError("auth", "GitLab 令牌无效或权限不足（验证令牌）")
        return "gl-user"

    monkeypatch.setattr(git_remote, "verify_token", fake_verify)
    uid = (await client.get("/api/auth/me")).json()["id"]

    r0 = await client.put("/api/git/tokens", json={
        "provider": "gitlab", "token": "", "instance": "https://gitlab.corp.example"})
    assert r0.status_code == 400 and r0.json()["code"] == "invalid"
    r0b = await client.put("/api/git/tokens", json={
        "provider": "gitlab", "token": "glpat-good-1234"})
    assert r0b.status_code == 400 and r0b.json()["code"] == "invalid"

    r1 = await client.put("/api/git/tokens", json={
        "provider": "gitlab", "token": "glpat-good-1234",
        "instance": "https://gitlab.corp.example/gitlab/"})
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["configured"] is True and b1["username"] == "gl-user"
    assert b1["masked"] == "…1234" and b1["instance"] == "https://gitlab.corp.example/gitlab"
    assert "glpat-good-1234" not in r1.text
    assert seen[-1] == ("gitlab", "glpat-good-1234", "https://gitlab.corp.example/gitlab")

    sf = client.app.state.session_factory
    async with sf() as s:
        row = (await s.execute(sql_text(
            "SELECT value FROM app_config WHERE owner_user_id = :o AND key = :k"),
            {"o": uid, "k": f"gitcred.{uid}.gitlab"})).first()
    assert row is not None and row[0]["instance"] == "https://gitlab.corp.example/gitlab"
    assert row[0]["ciphertext"] and "glpat-good-1234" not in str(row[0])

    cnt = len(seen)
    r2 = await client.put("/api/git/tokens", json={
        "provider": "gitlab", "token": "", "instance": "https://gitlab.corp.example/gitlab"})
    assert r2.status_code == 200, r2.text
    assert r2.json()["configured"] is True and len(seen) == cnt, "实例未变留空令牌：保留旧令牌且不重验"

    r3 = await client.put("/api/git/tokens", json={
        "provider": "gitlab", "token": "", "instance": "https://other.example.com"})
    assert r3.status_code == 400 and r3.json()["code"] == "invalid"
    assert "重新填写令牌" in r3.json()["detail"]

    lst = (await client.get("/api/git/tokens")).json()
    assert lst["gitlab"]["configured"] is True
    assert lst["gitlab"]["instance"] == "https://gitlab.corp.example/gitlab"
    assert lst["gitee"]["configured"] is False and "instance" not in lst["gitee"]
    assert lst["github"]["configured"] is False and "instance" not in lst["github"]
    assert "glpat-good-1234" not in str(lst)

    r4 = await client.put("/api/git/tokens", json={
        "provider": "gitlab", "token": "glpat-good-1234", "instance": "https://other.example.com"})
    assert r4.status_code == 200 and r4.json()["instance"] == "https://other.example.com"
    assert seen[-1][2] == "https://other.example.com"

    cred = await git_remote.get_cred(sf, uid, "gitlab")
    assert cred == {"username": "gl-user", "token": "glpat-good-1234",
                    "instance": "https://other.example.com"}


def test_httpx_log_filter_redacts_token_query(caplog):
    """真机走查发现：httpx 的 INFO 请求日志会带完整 URL，查询串里的 access_token 会落日志。
    本过滤在日志出口统一遮掉（即便将来又有代码把令牌放进查询串）。"""
    import logging
    from app.services import git_remote as gr  # import 即安装过滤器

    assert any(isinstance(f, gr._TokenLogFilter)
               for f in logging.getLogger("httpx").filters)
    with caplog.at_level(logging.INFO, logger="httpx"):
        logging.getLogger("httpx").info(
            "HTTP Request: POST https://gitee.com/api/v5/user/repos?access_token=secret-xyz&x=1")
    assert "secret-xyz" not in caplog.text
    assert "access_token=<redacted>" in caplog.text
    assert "x=1" in caplog.text
