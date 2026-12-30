# tests/test_cred_namespace.py
"""凭据键命名空间（票 001）：`{kind}cred.<slug>.<env>`，db 保持历史形态不改名。"""
import pytest
from sqlalchemy import text as sql_text

from app.db import make_session_factory
from app.deploy import creds, provision


def test_db_kind_keeps_legacy_key_shape():
    assert creds.cred_key("acme", "dev") == "dbcred.acme.dev"
    assert creds.cred_key("acme", "prod", "db") == "dbcred.acme.prod"


def test_other_kind_gets_its_own_prefixed_key():
    assert creds.cred_key("acme", "dev", "mq") == "mqcred.acme.dev"


def test_kind_must_be_a_single_token():
    for bad in ("", "a.b", "UPPER", "m q", None):
        with pytest.raises(ValueError):
            creds.cred_key("acme", "dev", bad)


def test_kind_accepts_the_component_name_charset():
    """kind = 组件名（ADR-0090）：组件名允许连字符与 40 位，凭据 key 规则必须同族。"""
    assert creds.cred_key("acme", "dev", "my-mq") == "my-mqcred.acme.dev"
    assert creds.is_cred_key("my-mqcred.acme.dev")
    long40 = "a" + "b" * 39
    assert creds.cred_key("acme", "dev", long40) == f"{long40}cred.acme.dev"


def test_is_cred_key_recognizes_every_kind_and_nothing_else():
    for kind in ("db", "mq", "rabbitmq"):
        assert creds.is_cred_key(creds.cred_key("acme", "dev", kind)), kind
    for k in ("agent.max_tool_rounds", "llm.api_key", "quota.max_apps",
              "dbcred", "cred.acme.dev", "dbcred.acme"):
        assert not creds.is_cred_key(k), k


async def test_provision_cred_kinds_roundtrip_without_colliding(test_engine):
    sf = make_session_factory(test_engine)
    slug = "zckindt"
    await provision.register_cred(sf, slug, "dev", {"db": "a", "user": "u", "password": "p"})
    await provision.register_cred(sf, slug, "dev", {"host": "10.0.0.5", "password": "mqpw"}, kind="mq")
    assert await provision.read_cred(sf, slug, "dev") == {"db": "a", "user": "u", "password": "p"}
    assert await provision.read_cred(sf, slug, "dev", "mq") == {"host": "10.0.0.5", "password": "mqpw"}
    async with sf() as s:
        keys = (await s.execute(sql_text(
            "SELECT key FROM app_config WHERE key LIKE :p ORDER BY key"),
            {"p": f"%cred.{slug}.%"})).scalars().all()
    assert keys == [f"dbcred.{slug}.dev", f"mqcred.{slug}.dev"]
    await provision.forget_cred(sf, slug, "dev", "mq")
    assert await provision.read_cred(sf, slug, "dev", "mq") is None
    assert await provision.read_cred(sf, slug, "dev") is not None


async def test_config_get_all_hides_every_credential_kind(test_engine):
    """红线：任意 kind 的凭据键都不得从通用配置读取面外显（正对照：普通键照常可见）。

    期望值用**字面 key**，不拿 `creds.is_cred_key` 来筛——同一个判据既当实现又当断言，
    把它改坏时两边一起变，测试会真空通过（变异验证抓过这一条）。
    """
    from app.services import config_service

    sf = make_session_factory(test_engine)
    await provision.register_cred(sf, "zckindt", "dev", {"db": "a", "user": "u", "password": "p"})
    await provision.register_cred(sf, "zckindt", "dev", {"host": "10.0.0.5", "password": "mqpw"}, kind="mq")
    # 自定义组件引擎（ADR-0092）的凭据 kind = 组件名（如 cache → cachecred.*）——同一红线
    await provision.register_cred(sf, "zckindt", "dev", {"host": "10.0.0.11", "password": "cachepw"}, kind="cache")
    async with sf() as s:
        await s.execute(sql_text(
            "INSERT INTO app_config (key, value) VALUES (:k, CAST(:v AS JSONB)) "
            "ON CONFLICT DO NOTHING"), {"k": "agent.cred_probe", "v": '"ok"'})
        await s.commit()
    # 正对照 1：凭据确实写进去了（不是「没东西可漏」的真空绿）
    assert await provision.read_cred(sf, "zckindt", "dev") is not None
    assert await provision.read_cred(sf, "zckindt", "dev", "mq") is not None
    assert await provision.read_cred(sf, "zckindt", "dev", "cache") is not None
    async with sf() as s:
        cfg = await config_service.get_all(s)
    leaked = [k for k in ("dbcred.zckindt.dev", "mqcred.zckindt.dev", "cachecred.zckindt.dev")
              if k in cfg]
    assert not leaked, leaked
    # 正对照 2：不是把整张表挡空
    assert cfg.get("agent.cred_probe") == "ok"


def test_git_token_key_shape_is_cred_but_remote_config_is_not():
    """gitcred.<uid>.<provider> 落在凭据命名空间（自动被读取面过滤）；gitremote.<id> 不是凭据键。"""
    assert creds.is_cred_key("gitcred.42.gitee")
    assert creds.is_cred_key("gitcred.42.github")
    assert creds.is_cred_key("gitcred.42.gitlab")
    assert not creds.is_cred_key("gitremote.42")


async def test_config_read_surfaces_hide_git_remote_and_git_token_keys(two_auth_clients):
    """红线：gitremote.* 与 gitcred.* 都不得从 /api/config 或管理员配置读取面外显。

    正对照：同批插入的普通键照常可见（防「把整张表挡空」的真空通过）。
    """
    from sqlalchemy import text as sql_text

    client, _other = two_auth_clients
    uid = (await client.get("/api/auth/me")).json()["id"]
    sf = client.app.state.session_factory
    async with sf() as s:
        await s.execute(sql_text(
            "INSERT INTO app_config (key, value, owner_user_id) VALUES "
            "('gitremote.7', CAST('{\"url\": \"https://gitee.com/u/r.git\"}' AS JSONB), NULL), "
            "('gitcred.7.gitee', CAST('{\"ciphertext\": \"x\"}' AS JSONB), :u), "
            "('gitcred.7.gitlab', CAST('{\"ciphertext\": \"x\", \"instance\": \"https://gitlab.com\"}' AS JSONB), :u), "
            "('agent.gitremote_probe', CAST('\"ok\"' AS JSONB), NULL)"), {"u": uid})
        await s.commit()
    cfg = (await client.get("/api/config")).json()
    assert "gitremote.7" not in cfg and "gitcred.7.gitee" not in cfg and "gitcred.7.gitlab" not in cfg
    assert cfg.get("agent.gitremote_probe") == "ok"
    acfg = (await client.get("/api/admin/config")).json()
    assert "gitremote.7" not in acfg and "gitcred.7.gitee" not in acfg and "gitcred.7.gitlab" not in acfg
    assert acfg.get("agent.gitremote_probe") == "ok"
