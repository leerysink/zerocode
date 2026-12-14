# tests/test_dev_logs.py
"""预览日志链路：DeployHub 环形缓冲 → engine 容器日志解析/归并 → GET /api/apps/{id}/logs/dev。

Docker 侧一律替身（真调由 test_engine.py 的 needs_docker 用例负责）；本文件只验三件事：
① 步骤行进了内存环、能按 seq 增量取、按应用分槽且不越界；② compose logs 的时间戳与服务名前缀
被正确切开并按时间归并；③ 端点**绝不因为「日志拿不到」而 500**——Docker 没开时照样返回平台
步骤行 + 中文 note（那正是应用起不来时唯一看得见的线索）。
"""
import shutil
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import text

from app.api.runtime_logs import MAX_TAIL
from app.db import make_session_factory
from app.deploy import engine as eng_mod
from app.deploy import provision, sqlrun
from app.deploy.hub import DeployHub

SLUG = "zclogs"
ROOT = Path("D:/__zc_devlogs__")


async def _noop(*args, **kwargs):
    return None


@pytest.fixture(autouse=True)
def _docks_stubbed(monkeypatch):
    """client 的 lifespan 会跑部署侧启动准备（清孤儿栈 / zcnet / 镜像），本文件一律收成替身。"""
    monkeypatch.setattr(eng_mod, "cleanup_orphans", _noop)
    monkeypatch.setattr(eng_mod, "stop_all_dev_on_exit", _noop)
    monkeypatch.setattr(eng_mod, "preflight_docker", _noop)
    monkeypatch.setattr(sqlrun, "build_if_missing", _noop)
    monkeypatch.setattr(provision, "ensure_zcnet", _noop)


@pytest.fixture
async def sf(test_engine):
    return make_session_factory(test_engine)


@pytest.fixture
async def dev_app(client, sf):
    """测试库里造一个应用（不建工程目录：容器侧被替身接管，平台侧只读 DB 与 hub）。"""
    ROOT.mkdir(parents=True, exist_ok=True)
    uid = (await client.get("/api/auth/me")).json()["id"]   # 行归属当前账号，隔离过滤后 HTTP 才读得到（Ticket 006）
    async with sf() as s:
        wid = (await s.execute(text("INSERT INTO workspace (name, root_path, owner_user_id) "
                                    "VALUES ('logs', :r, :o) RETURNING id"),
                                    {"r": str(ROOT), "o": uid})).scalar()
        aid = (await s.execute(text(
            "INSERT INTO app_project (workspace_id, name, slug, scale, stack, prod_port, dev_port, "
            "owner_user_id) VALUES (:w, '日志应用', :sl, 'small', 'vue3-fastapi', 8264, 8265, :o) RETURNING id"),
            {"w": wid, "sl": SLUG, "o": uid})).scalar()
        await s.commit()
    yield aid
    async with sf() as s:
        await s.execute(text("DELETE FROM app_project WHERE id=:i"), {"i": aid})
        await s.execute(text("DELETE FROM workspace WHERE id=:i"), {"i": wid})
        await s.commit()
    shutil.rmtree(ROOT, ignore_errors=True)


def _epoch(iso: str) -> float:
    return datetime.fromisoformat(iso).timestamp()


# ---------- DeployHub 环形缓冲 ----------

def test_hub_buffers_platform_lines():
    hub = DeployHub()
    hub.publish(1, {"app_id": 1, "type": "dev_status", "status": "starting"})   # 非日志事件不入缓冲
    hub.publish(1, {"app_id": 1, "type": "runtime_log", "env": "dev", "line": "[zerocode] ▶ 启动预览 a（dev）"})
    hub.publish(1, {"app_id": 1, "type": "runtime_log", "env": "dev", "line": "[zerocode] ✓ 迁移完成"})
    rows = hub.tail_logs(1)
    assert [r["line"] for r in rows] == ["[zerocode] ▶ 启动预览 a（dev）", "[zerocode] ✓ 迁移完成"]
    assert [r["seq"] for r in rows] == [1, 2]
    assert all(r["source"] == "platform" and r["epoch"] > 0 for r in rows)


def test_hub_seq_written_back_for_ws_dedupe():
    """seq 要回写进事件本身：REST 历史与 WS 实时共用一套编号，前端才可能去重。"""
    hub = DeployHub()
    ev = {"app_id": 7, "type": "runtime_log", "env": "dev", "line": "hello"}
    hub.publish(7, ev)
    assert ev["seq"] == 1
    q = hub.subscribe(7)
    hub.publish(7, {"app_id": 7, "type": "runtime_log", "env": "dev", "line": "again"})
    assert q.get_nowait()["seq"] == 2


def test_hub_ring_is_bounded_and_per_app():
    hub = DeployHub(log_ring=3)
    for i in range(5):
        hub.publish(1, {"app_id": 1, "type": "runtime_log", "env": "dev", "line": f"l{i}"})
    hub.publish(2, {"app_id": 2, "type": "runtime_log", "env": "dev", "line": "别人的应用"})
    assert [r["line"] for r in hub.tail_logs(1)] == ["l2", "l3", "l4"]      # 只留最近 3 条
    assert [r["line"] for r in hub.tail_logs(2)] == ["别人的应用"]            # 分槽隔离，不串读
    assert hub.tail_logs(99) == []                                          # 没日志的应用 = 空，不是异常


def test_hub_tail_since_seq_and_limit():
    hub = DeployHub()
    for i in range(4):
        hub.publish(1, {"app_id": 1, "type": "runtime_log", "env": "dev", "line": f"l{i}"})
    assert [r["seq"] for r in hub.tail_logs(1, since_seq=2)] == [3, 4]       # 增量取（轮询续读用）
    assert [r["seq"] for r in hub.tail_logs(1, limit=1)] == [4]              # limit 取尾部


# ---------- compose 日志解析与归并 ----------

def test_parse_compose_logs_splits_ts_service_and_text():
    out = ("2026-09-20T14:27:58.123456789Z backend  | 2026-09-20 22:27:58 INFO [zc] 陌如玉后端启动\n"
           "2026-09-20T14:27:59.000123456Z frontend | npm info vite v5 ready in 812 ms\n"
           "\n"
           "Network zc-zclogs-dev  Created\n")
    rows = eng_mod.parse_compose_logs(out, tail=10)
    assert len(rows) == 3                                                    # 空行丢掉
    assert rows[0]["service"] == "backend" and rows[0]["source"] == "container"
    assert rows[0]["line"].endswith("陌如玉后端启动")                          # 消息本体不被前缀污染
    assert rows[1]["epoch"] == pytest.approx(_epoch("2026-09-20T14:27:59.000123+00:00"), abs=1)
    assert rows[2]["line"] == "Network zc-zclogs-dev  Created"               # 无 ` | ` 的行整行进 line
    assert rows[2]["service"] == "" and rows[2]["epoch"] is None
    assert len(eng_mod.parse_compose_logs(out, tail=1)) == 1                 # tail 截尾


def test_parse_compose_logs_keeps_inner_pipe_in_message():
    rows = eng_mod.parse_compose_logs("2026-09-20T14:27:58Z backend | a | b", tail=10)
    assert rows[0]["line"] == "a | b" and rows[0]["service"] == "backend"    # 只按首个分隔符切一次


def test_parse_compose_logs_strips_bare_timestamp_when_no_service_prefix():
    """无 ` | ` 的行：时间戳能解析就剥掉（已单独存进 ts），正文与 service 都干净。"""
    out = ("2026-09-20T16:41:38.699049423Z 2026-09-20 16:41:38 INFO    [test1] 陌如玉（test1）后端启动\n"
           "2026-09-20T16:41:37.224289062Z INFO:     Uvicorn running on http://0.0.0.0:8000\n")
    rows = eng_mod.parse_compose_logs(out, tail=10)
    assert rows[0]["line"].startswith("2026-09-20 16:41:38 INFO")            # 容器自己的日志行完整保留
    assert rows[1]["line"] == "INFO:     Uvicorn running on http://0.0.0.0:8000"
    assert all(r["service"] == "" and r["source"] == "container" for r in rows)
    assert rows[0]["epoch"] == pytest.approx(_epoch("2026-09-20T16:41:38.699049+00:00"), abs=1)


def test_parse_compose_logs_handles_service_prefix_before_timestamp():
    """本机 compose 实测形态（时间戳在竖线**后**）：`backend-1   | 2026-…Z 文本`。

    与老形态（时间戳在竖线前）正好相反——只认一种的话，这一整路日志既取不到时间
    （全被判成「无时间戳」沉底、和步骤行归并时彻底乱序），正文里还混着一串纳秒。
    副本序号 `-1` 与对齐空格一并收掉，面板上显示 `backend` 就够。
    """
    out = ("backend-1   | 2026-09-20T16:56:16.131035319Z Collecting typing-inspection>=0.4.2\n"
           "frontend-1  | 2026-09-20T16:55:28.309566462Z   VITE v5.4.21 ready in 980 ms\n"
           "frontend-1  | 2026-09-20T16:55:47.583089835Z 4:55:47 PM [vite] http proxy error\n")
    rows = eng_mod.parse_compose_logs(out, tail=10)
    assert [r["service"] for r in rows] == ["backend", "frontend", "frontend"]
    assert rows[0]["line"] == "Collecting typing-inspection>=0.4.2"
    assert rows[0]["epoch"] == pytest.approx(_epoch("2026-09-20T16:56:16.131035+00:00"), abs=1)
    assert rows[1]["ts"].startswith("2026-09-20T16:55:28")                # 时间进 ts
    assert "2026-09-20T16:55" not in rows[1]["line"]                       # 正文不再重复一遍
    merged = eng_mod.merge_logs(rows)                                      # 混排能按真实时间归并
    assert [r["ts"] for r in merged] == sorted(r["ts"] for r in merged)


def test_parse_compose_logs_strips_ansi_sequences_from_subprocess():
    """npm/vite/pip 自己发的 ANSI 序列要剥掉：`--no-color` 只管 compose 的前缀着色，
    面板是 `<pre>`，留着就显示成 `[33m` 这种乱码。"""
    raw = "frontend-1  | 2026-09-20T16:55:27.946Z \x1b[33mThe CJS build of Vite's Node API is deprecated\x1b[39m"
    rows = eng_mod.parse_compose_logs(raw, tail=5)
    assert rows[0]["line"] == "The CJS build of Vite's Node API is deprecated"
    assert "\x1b" not in rows[0]["line"] and rows[0]["service"] == "frontend"


def test_merge_logs_orders_by_time_and_hides_epoch():
    platform = [{"seq": 1, "ts": "t1", "epoch": 100.0, "source": "platform", "line": "a"},
                {"seq": 2, "ts": "t2", "epoch": 300.0, "source": "platform", "line": "b"}]
    container = [{"ts": "c1", "epoch": 200.0, "source": "container", "service": "backend", "line": "c"},
                 {"ts": "", "epoch": None, "source": "container", "service": "", "line": "no-ts"}]
    merged = eng_mod.merge_logs(platform, container)
    assert [r["line"] for r in merged] == ["a", "c", "b", "no-ts"]           # 时间序 + 无戳行沉底
    assert all("epoch" not in r for r in merged)                              # 内部排序键不外传


async def test_container_logs_degrades_without_docker(monkeypatch, sf, dev_app):
    """Docker 没开 / 命令非零退出 / 栈无输出：一律 ([], 中文提示)，绝不向上抛。"""
    app = {"id": dev_app, "slug": SLUG}

    async def boom(*args, **kwargs):
        raise FileNotFoundError(2, "docker not found")

    monkeypatch.setattr(eng_mod, "docker", boom)
    rows, note = await eng_mod.container_logs(sf, app, "dev")
    assert rows == [] and "容器日志暂不可用" in note and "docker" in note.lower()

    async def nonzero(*args, **kwargs):
        return 17, "Error response from daemon: No such container"

    monkeypatch.setattr(eng_mod, "docker", nonzero)
    rows, note = await eng_mod.container_logs(sf, app, "dev")
    assert rows == [] and "17" in note

    async def empty(*args, **kwargs):
        return 0, ""

    monkeypatch.setattr(eng_mod, "docker", empty)
    rows, note = await eng_mod.container_logs(sf, app, "dev")
    assert rows == [] and "暂无容器输出" in note


async def test_container_logs_asks_compose_for_tailed_timestamps(monkeypatch, sf, dev_app):
    """docker 命令形态是契约：logs --no-color --timestamps --tail N（有时间戳才能与步骤行归并）。"""
    calls = []

    async def fake(*args, cwd=None, on_line=None, timeout=600):
        calls.append({"args": args, "cwd": cwd, "timeout": timeout})
        return 0, "2026-09-20T14:27:58.000000000Z backend | hello"

    monkeypatch.setattr(eng_mod, "docker", fake)
    rows, note = await eng_mod.container_logs(sf, {"id": dev_app, "slug": SLUG}, "dev", tail=42)
    args = calls[0]["args"]
    assert args[:2] == ("compose", "-f") and "logs" in args
    assert args[2].endswith("dev-compose.yml")       # env 决定读哪一侧的栈（prod 段靠同一个形状）
    assert "--timestamps" in args and "--no-color" in args
    assert args[args.index("--tail") + 1] == "42"
    assert calls[0]["timeout"] == 60                                  # 读日志不许把请求吊死
    assert note == "" and rows[0]["line"] == "hello"


# ---------- REST 端点 ----------

async def test_dev_logs_endpoint_merges_both_sources(client, dev_app, monkeypatch):
    hub = client.app.state.deploy_hub
    hub.publish(dev_app, {"app_id": dev_app, "type": "runtime_log", "env": "dev", "line": "[zerocode] ✓ 预览已就绪"})

    captured = {}

    async def fake_container(sf, app, env, *, tail=200, timeout=60, since=None, services=None):
        captured["slug"] = app["slug"]
        captured["tail"] = tail
        return [{"source": "container", "service": "backend", "ts": "2026-09-20T14:27:58+00:00",
                 "epoch": _epoch("2026-09-20T14:27:58+00:00"), "line": "Uvicorn running"}], ""

    monkeypatch.setattr(eng_mod, "container_logs", fake_container)
    r = await client.get(f"/api/apps/{dev_app}/logs/dev", params={"tail": 50})
    assert r.status_code == 200, r.text
    body = r.json()
    assert captured == {"slug": SLUG, "tail": 50}                     # tail 透传，应用取的就是这一条
    lines = body["lines"]
    assert [l["source"] for l in lines] == ["container", "platform"]  # 两路来源按时间归并
    assert lines[1]["line"] == "[zerocode] ✓ 预览已就绪" and lines[1]["seq"] >= 1
    assert lines[1]["ts"] and "epoch" not in lines[1]                 # 人看的时间有，内部键不外传
    assert body["status"] == "stopped" and body["url"] == "http://localhost:8265"
    assert body["last_seq"] == lines[1]["seq"]


async def test_dev_logs_url_follows_preview_base_host(client, dev_app, monkeypatch):
    """日志面板顶部的「预览地址」也读后端，基址一换就要跟着换（否则远程部署复制到的还是 localhost）。"""
    monkeypatch.setenv("ZEROCODE_PREVIEW_HOST", "10.0.1.25")

    async def fake_container(sf, app, env, *, tail=200, timeout=60, since=None, services=None):
        return [], ""

    monkeypatch.setattr(eng_mod, "container_logs", fake_container)
    r = await client.get(f"/api/apps/{dev_app}/logs/dev")
    assert r.status_code == 200, r.text
    assert r.json()["url"] == "http://10.0.1.25:8265"


async def test_dev_logs_endpoint_fail_soft_when_docker_missing(client, dev_app, monkeypatch):
    hub = client.app.state.deploy_hub
    hub.publish(dev_app, {"app_id": dev_app, "type": "runtime_log", "env": "dev", "line": "[zerocode] ✗ 启动预览失败"})

    async def unavailable(sf, app, env, *, tail=200, timeout=60, since=None, services=None):
        return [], "容器日志暂不可用：Docker 未启动或不可用"

    monkeypatch.setattr(eng_mod, "container_logs", unavailable)
    r = await client.get(f"/api/apps/{dev_app}/logs/dev")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["note"] == "容器日志暂不可用：Docker 未启动或不可用"
    assert [l["line"] for l in body["lines"]] == ["[zerocode] ✗ 启动预览失败"]


async def test_dev_logs_endpoint_clamps_tail_and_filters_since(client, dev_app, monkeypatch):
    hub = client.app.state.deploy_hub
    for i in range(3):
        hub.publish(dev_app, {"app_id": dev_app, "type": "runtime_log", "env": "dev", "line": f"l{i}"})
    seen = {}

    async def fake_container(sf, app, env, *, tail=200, timeout=60, since=None, services=None):
        seen["tail"] = tail
        return [], ""

    monkeypatch.setattr(eng_mod, "container_logs", fake_container)
    r = await client.get(f"/api/apps/{dev_app}/logs/dev", params={"tail": 999999})
    assert seen["tail"] == MAX_TAIL                                   # 上限夹住，不连锅端
    last = r.json()["last_seq"]
    r2 = await client.get(f"/api/apps/{dev_app}/logs/dev", params={"since_seq": last - 1})
    assert [l["line"] for l in r2.json()["lines"]] == ["l2"]           # 只要 seq 更新的
    await client.get(f"/api/apps/{dev_app}/logs/dev", params={"tail": 0})
    assert seen["tail"] == 1                                          # 下限夹住


async def test_dev_logs_endpoint_404_for_unknown_app(client):
    r = await client.get("/api/apps/999999/logs/dev")
    assert r.status_code == 404


async def test_logs_endpoint_rejects_unknown_env(client, dev_app):
    """env 走白名单：它会拼进 `compose -f <env>-compose.yml`，不校验就是把外部输入递进命令行。"""
    r = await client.get(f"/api/apps/{dev_app}/logs/test")
    assert r.status_code == 400, r.text
    r2 = await client.get(f"/api/apps/{dev_app}/logs/%20dev")
    assert r2.status_code == 400          # 「 dev」不是合法环境，别被解码后当 dev 放行


async def test_old_dev_logs_route_is_deleted_not_forwarded(client, dev_app):
    """旧的 `/dev/logs` 必须真的消失（ADR-0089 D11）：留 301/200 就是养第二份口径。"""
    r = await client.get(f"/api/apps/{dev_app}/dev/logs")
    assert r.status_code == 404, r.text


async def test_container_logs_passes_since_to_compose(monkeypatch, sf, dev_app):
    """`since` 透传到 argv。语义已实测（2026-12-11 对 pg16 探过）：docker 先按时间筛、
    `--tail` 取**筛后**的最后 N 行；不带时区的 ISO 会被按本地时区解析，所以 API 只放相对量。"""
    calls = []

    async def fake(*args, cwd=None, on_line=None, timeout=600):
        calls.append({"args": args})
        return 0, ""

    monkeypatch.setattr(eng_mod, "docker", fake)
    await eng_mod.container_logs(sf, {"id": dev_app, "slug": SLUG}, "dev", tail=42, since="30m")
    args = calls[0]["args"]
    assert args[args.index("--since") + 1] == "30m"
    assert args[args.index("--tail") + 1] == "42"


async def test_logs_endpoint_rejects_unknown_since(client, dev_app):
    """since 会拼进 docker 命令行：白名单之外一律 400（含命令注入形状与时区歧义的裸 ISO）。"""
    for bad in ("5m; rm -rf /", "--tail=999999999", "2d", "2026-12-11", "1H"):
        r = await client.get(f"/api/apps/{dev_app}/logs/dev", params={"since": bad})
        assert r.status_code == 400, bad


async def test_since_reaches_the_collector(client, dev_app, monkeypatch):
    seen = {}

    async def fake(sf, app, env, *, tail=200, timeout=60, since=None, services=None):
        seen.update({"tail": tail, "since": since})
        return [], ""

    monkeypatch.setattr(eng_mod, "container_logs", fake)
    r = await client.get(f"/api/apps/{dev_app}/logs/dev", params={"since": "30m"})
    assert r.status_code == 200 and seen["since"] == "30m"


async def test_collector_redacts_the_note_too(client, dev_app, monkeypatch):
    """note 是 docker/compose 的错误原文，可能回显连接串；面板会原样把它渲染在正文上方。"""
    async def dirty(sf, app, env, *, tail=200, timeout=60, since=None, services=None):
        return [], "compose 报错：postgresql://u:supersecret@db/x 不可达"

    monkeypatch.setattr(eng_mod, "container_logs", dirty)
    body = (await client.get(f"/api/apps/{dev_app}/logs/dev")).json()
    assert "supersecret" not in body["note"] and "<redacted:" in body["note"]
    assert body["redacted"] >= 1


async def test_services_filter_is_validated_and_pushed_down(client, dev_app, monkeypatch):
    """服务筛选：白名单来自该侧 compose 清单，名字下推进 docker 参数；未知服务 400。

    下推而不是先拉后筛：`--tail` 是容器侧截尾，先拉全量再在出口筛，
    安静服务的行会被噪音挤到窗口外，用户看到「筛了等于没筛」。
    """
    async def inventory(sf, app, env):
        return ["backend", "frontend"]

    monkeypatch.setattr(eng_mod, "app_compose_services", inventory)
    seen = {}

    async def fake(sf, app, env, *, tail=200, timeout=60, since=None, services=None):
        seen["services"] = services
        return [], ""

    monkeypatch.setattr(eng_mod, "container_logs", fake)
    r = await client.get(f"/api/apps/{dev_app}/logs/dev", params={"services": "backend"})
    assert r.status_code == 200 and seen["services"] == ["backend"]
    assert r.json()["services"] == ["backend", "frontend"]      # 前端选项读这一份
    bad = await client.get(f"/api/apps/{dev_app}/logs/dev", params={"services": "backend;rm -rf"})
    assert bad.status_code == 400


async def test_collector_redacts_credentials_for_both_envs(client, dev_app, monkeypatch):
    """遮断收口在收集器：面板与 Agent 工具读同一份结果（ADR-0089 决策 6）。

    dev 段曾经把 `deploy/**` 读禁保护的凭据原样打在抽屉里——而那个抽屉按 Ticket 003
    对共享者开放。判据同时给出负向：非凭据内容（`a < b`）不被误伤。
    """
    hub = client.app.state.deploy_hub
    hub.publish(dev_app, {"app_id": dev_app, "type": "runtime_log", "env": "dev",
                          "line": "dsn postgres://u:supersecret@h/db"})
    hub.publish(dev_app, {"app_id": dev_app, "type": "runtime_log", "env": "prod",
                          "line": "boot admin bootstrap password=hunter2 done"})
    hub.publish(dev_app, {"app_id": dev_app, "type": "runtime_log", "env": "dev",
                          "line": "普通信息：a < b 不误伤"})

    async def empty(sf, app, env, *, tail=200, timeout=60, since=None, services=None):
        return [], ""

    monkeypatch.setattr(eng_mod, "container_logs", empty)
    dev = (await client.get(f"/api/apps/{dev_app}/logs/dev")).json()
    prod = (await client.get(f"/api/apps/{dev_app}/logs/prod")).json()
    dev_text = "\n".join(l["line"] for l in dev["lines"])
    prod_text = "\n".join(l["line"] for l in prod["lines"])
    assert "supersecret" not in dev_text and "<redacted:" in dev_text
    assert "hunter2" not in prod_text and "<redacted:" in prod_text
    assert dev["redacted"] >= 1 and prod["redacted"] >= 1
    assert "a < b" in dev_text                     # 负向：正文不被误伤


# ---------- 共享收集器（app/deploy/logs.py）：REST 与 Agent 工具读同一份归并结果 ----------

async def test_collect_runtime_logs_returns_endpoint_shape(sf, dev_app, monkeypatch):
    from app.deploy import logs as logs_mod
    from app.deploy.hub import DeployHub
    from app.services import app_service

    hub = DeployHub()
    hub.publish(dev_app, {"app_id": dev_app, "type": "runtime_log", "env": "dev", "line": "[zerocode] ✓ 预览已就绪"})

    async def fake_container(session_factory, app, env, *, tail=200, timeout=60, since=None, services=None):
        assert tail == 5 and env == "dev"           # env 一路传到 compose 文件选择
        return [{"source": "container", "service": "backend", "ts": "2026-09-20T14:27:58+00:00",
                 "epoch": _epoch("2026-09-20T14:27:58+00:00"), "line": "Uvicorn running"}], ""

    monkeypatch.setattr(logs_mod.engine, "container_logs", fake_container)
    # 传真实应用行：status / url 是收集器按 env 从行上投影的，两个出口读的是同一份投影
    body = await logs_mod.collect_runtime_logs(sf, await app_service.get_app(sf, dev_app), hub, "dev", tail=5)
    assert [l["source"] for l in body["lines"]] == ["container", "platform"]
    assert body["note"] == "" and body["status"] == "stopped"
    assert body["url"] == f"http://localhost:{body['url'].rsplit(':', 1)[1]}"
    assert body["last_seq"] == body["lines"][1]["seq"]


async def test_collect_runtime_logs_since_seq_and_empty_ring(sf, dev_app, monkeypatch):
    from app.deploy import logs as logs_mod
    from app.deploy.hub import DeployHub

    hub = DeployHub()
    for i in range(3):
        hub.publish(dev_app, {"app_id": dev_app, "type": "runtime_log", "env": "dev", "line": f"l{i}"})

    async def no_container(session_factory, app, env, *, tail=200, timeout=60, since=None, services=None):
        return [], ""

    monkeypatch.setattr(logs_mod.engine, "container_logs", no_container)
    body = await logs_mod.collect_runtime_logs(sf, {"id": dev_app, "slug": SLUG}, hub, "dev", since_seq=1)
    assert [l["line"] for l in body["lines"]] == ["l1", "l2"]
    empty = await logs_mod.collect_runtime_logs(sf, {"id": dev_app, "slug": SLUG}, DeployHub(), "dev")
    assert empty["lines"] == [] and empty["last_seq"] == 0
