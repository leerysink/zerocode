# tests/test_import_components_probe.py
"""外部组件两侧连通性预检（票 004）：TCP 级判据 + 端点；文案不越界。"""
import asyncio

import pytest

from app.deploy import components, externaldb

MQ = {
    "dev": {"engine": "rabbitmq", "host": "10.0.0.5", "port": 5672, "user": "app", "vhost": "/dev",
            "container_host": "mq-dev.internal", "container_port": 5672},
    "prod": {"engine": "rabbitmq", "host": "10.0.1.5", "port": 5672, "user": "app",
             "vhost": "/prod", "container_host": "mq-prod.internal", "container_port": 5672},
}


@pytest.fixture(autouse=True)
def _no_real_docker(monkeypatch):
    async def _noop():
        return None
    monkeypatch.setattr(externaldb, "_prepare_probe_image", _noop)


# ---- 宿主侧：真 TCP 判据（本机临时监听 socket 当靶子，不依赖外部服务） ----

async def test_host_side_probe_succeeds_against_a_listening_port_and_fails_on_a_closed_one():
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        ok = await components.probe_host_side(
            "dev", {**MQ["dev"], "host": "127.0.0.1", "port": port})
        assert ok["ok"] is True and ok["layer"] == "tcp" and ok["reason"] is None
    finally:
        server.close()
        await server.wait_closed()
    bad = await components.probe_host_side(
        "dev", {**MQ["dev"], "host": "127.0.0.1", "port": port})
    assert bad["ok"] is False and bad["reason"] in ("port", "unknown"), bad


async def test_host_side_probe_maps_dns_failure(monkeypatch):
    async def no_host(host, port, timeout):
        return False, "gaierror: [Errno -2] Name or service not known"
    monkeypatch.setattr(externaldb, "_tcp_reachable", no_host)
    got = await components.probe_host_side("dev", MQ["dev"])
    assert got["ok"] is False and got["reason"] == "dns", got


# ---- 容器侧：一次性容器 nc 探端口（不握手） ----

async def test_container_side_probe_runs_nc_inside_the_network(monkeypatch):
    seen = {}

    async def rec(*args, **kw):
        seen["args"] = args
        return 0, ""
    monkeypatch.setattr(externaldb, "_docker", rec)
    got = await components.probe_container_side("dev", MQ["dev"])
    assert got["ok"] is True and got["layer"] == "tcp"
    joined = " ".join(seen["args"])
    assert "zcnet" in seen["args"] and "nc -z" in joined
    assert "mq-dev.internal" in joined and "5672" in joined


async def test_container_probe_quotes_the_host_against_shell_injection(monkeypatch):
    import shlex
    seen = {}

    async def rec(*args, **kw):
        seen["args"] = args
        return 0, ""
    monkeypatch.setattr(externaldb, "_docker", rec)
    bad = {**MQ["dev"], "container_host": "x; touch /tmp/pwn; echo y"}
    await components.probe_container_side("dev", bad)
    joined = " ".join(seen["args"])
    assert shlex.quote("x; touch /tmp/pwn; echo y") in joined, joined


async def test_container_side_probe_reports_nonzero_as_failure(monkeypatch):
    async def rec(*args, **kw):
        return 1, "nc: bad address 'mq-dev.internal'"
    monkeypatch.setattr(externaldb, "_docker", rec)
    got = await components.probe_container_side("dev", MQ["dev"])
    assert got["ok"] is False and got["layer"] == "tcp" and got["detail"]


# ---- 报告口径：两侧都探、说清哪侧失败；只有端口级就只承诺端口级 ----

def _side(side, ok, reason=None, detail=""):
    return {"side": side, "layer": "tcp", "ok": ok, "reason": reason, "detail": detail}


async def test_probe_all_components_walks_both_sides_for_both_envs_per_component(monkeypatch):
    calls = []

    async def h(env, conn, **kw):
        calls.append(("host", env))
        return _side("host", True)

    async def c(env, conn, **kw):
        calls.append(("container", env))
        return _side("container", True)

    monkeypatch.setattr(components, "probe_host_side", h)
    monkeypatch.setattr(components, "probe_container_side", c)
    got = await components.probe_all_components({"mq": MQ})
    assert sorted(calls) == sorted([("host", "dev"), ("host", "prod"),
                                    ("container", "dev"), ("container", "prod")])
    rep = got["mq"]
    assert rep["ok"] is True and rep["layer"] == "tcp"
    assert set(rep["host"]) == {"dev", "prod"} and set(rep["container"]) == {"dev", "prod"}
    # 只到端口级 → 文案必须自己说清没验过口令/权限，不越界
    assert "端口" in rep["message"] and "未验证" in rep["message"]
    assert "口令" not in rep["message"].replace("口令与权限未验证", "")


async def test_probe_all_components_treats_custom_engines_the_same_as_builtin(monkeypatch):
    """自定义引擎预检同权（ADR-0092）：两侧 × 两环境照走，报告同形。"""
    calls = []

    async def h(env, conn, **kw):
        calls.append(("host", env))
        return _side("host", True)

    async def c(env, conn, **kw):
        calls.append(("container", env))
        return _side("container", True)

    monkeypatch.setattr(components, "probe_host_side", h)
    monkeypatch.setattr(components, "probe_container_side", c)
    ollama = {"dev": {"engine": "ollama", "host": "10.0.0.11", "port": 11434,
                      "container_host": "ollama-dev.internal"},
              "prod": {"engine": "ollama", "host": "10.0.1.11", "port": 11434,
                       "container_host": "ollama-prod.internal"}}
    rep = (await components.probe_all_components({"cache": ollama}))["cache"]
    assert sorted(calls) == sorted([("host", "dev"), ("host", "prod"),
                                    ("container", "dev"), ("container", "prod")])
    assert rep["ok"] is True and rep["layer"] == "tcp"
    assert "ollama" not in rep["message"]


async def test_component_report_names_the_component_and_the_failing_side(monkeypatch):
    async def h(env, conn, **kw):
        return _side("host", True)

    async def c(env, conn, **kw):
        if env == "prod":
            return _side("container", False, "port", "nc: Connection refused")
        return _side("container", True)

    monkeypatch.setattr(components, "probe_host_side", h)
    monkeypatch.setattr(components, "probe_container_side", c)
    rep = (await components.probe_all_components({"mq": MQ}))["mq"]
    assert rep["ok"] is False
    assert rep["reason"] == "container_address"
    assert "mq" in rep["message"] and "prod" in rep["message"] and "容器" in rep["message"]
    # TCP 级判据分不出口令/白名单：失败文案不得把人推向改口令
    assert "口令" not in rep["message"]
    assert "host.docker.internal" in rep["fix"] or "容器视角" in rep["fix"]


# ---- 端点 ----

async def test_probe_components_endpoint_returns_a_report_per_component(client, monkeypatch):
    async def fake(comps, **kw):
        return {name: {"ok": True, "reason": None, "layer": "tcp", "engine": "rabbitmq",
                       "message": f"组件 {name} 两侧端口都可达（仅端口级判据：口令与权限未验证）",
                       "failed_envs": [], "failed_side": None, "fix": None,
                       "host": {}, "container": {}}
                for name in comps}
    monkeypatch.setattr(components, "probe_all_components", fake)
    r = await client.post("/api/apps/import/probe-components",
                          json={"comps": {"mq": MQ}, "comp_passwords": {"mq": {"dev": "a", "prod": "b"}}})
    assert r.status_code == 200, r.text
    assert r.json()["mq"]["ok"] is True


async def test_probe_components_refuses_a_bad_registration_without_any_probe(client, monkeypatch):
    called = []

    async def boom(*a, **kw):
        called.append(1)
        return {}
    monkeypatch.setattr(components, "probe_all_components", boom)
    same = {"mq": {"dev": dict(MQ["dev"]), "prod": {**MQ["dev"]}}}
    r = await client.post("/api/apps/import/probe-components", json={"comps": same})
    assert r.status_code == 400, r.text
    assert "vhost" in r.json()["detail"]
    assert called == []
