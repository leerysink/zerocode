"""Task 8：WS 端点 /ws/chat/{session_id} + ChatHub 集成测试。

同步测试：TestClient 触发 lifespan（走开发库 zerocode，迁移幂等）；
工作区/会话 fixture 自建自删（teardown 删 workspace 级联清会话与消息）。

裁定（事件计数修正）：brief 原文 busy 测试 tail 只读 2 条，但取消后 runner
依次补发 tool_result({"cancelled": true}) → error("已取消") → status(idle)，
读 3 条才与「tail 含 error(已取消)+status」断言自洽。
"""
import asyncio, contextlib, json, secrets, tempfile, time
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text as _sql
from starlette.websockets import WebSocketDisconnect
from app import main as main_module
from app.db import make_engine
from app.hub import ChatHub
from app.main import create_app
from app.agent.llm import ScriptedLLM

@pytest.fixture
def client(monkeypatch):
    # Task 12 起 create_app 的 lifespan 要做部署侧启动清理（把库里所有 dev 栈 compose down，
    # 退出时再停一遍 running 的）：本 fixture 连的是**开发库 zerocode**，不打桩就会停掉开发者
    # 正在预览的应用栈，并且每个用例白敲几次 docker CLI。部署链路由
    # tests/test_apps_dev_api.py + tests/test_engine.py 覆盖，这里只测聊天 WS。
    from app.deploy import engine as deploy_engine, provision, sqlrun

    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(deploy_engine, "cleanup_orphans", _noop)
    monkeypatch.setattr(deploy_engine, "stop_all_dev_on_exit", _noop)
    monkeypatch.setattr(provision, "ensure_zcnet", _noop)
    monkeypatch.setattr(sqlrun, "build_if_missing", _noop)
    from tests.conftest import mint_invite_sync

    app = create_app()  # 开发库；lifespan 负责迁移
    with TestClient(app) as c:
        # Ticket 002 全局 guard：业务接口需登录态。开发库无清理机制，随机昵称注册不跨轮冲突；
        # 遗留账号无口令/不入生产语义，仅测试痕迹。
        # 开发库里早有账号 → 注册一律凭码（ADR-0069），所以先签一枚再进来。
        c.app_ = app          # 旁路建号（_register_actor）也要能拿到 app
        reg = c.post("/api/auth/register",
                     json={"nickname": f"ws-test-{secrets.token_hex(4)}", "password": "test-pw",
                           "invite_code": mint_invite_sync(app)[0]})
        assert reg.status_code == 200, reg.text
        tmp = tempfile.mkdtemp()
        ws = c.post("/api/workspaces", json={"root_path": tmp}).json()
        sess = c.post("/api/sessions", json={"workspace_id": ws["id"]}).json()
        c.zc_sid = sess["id"]
        c.zc_wsid = ws["id"]
        yield c
        c.delete(f"/api/workspaces/{c.zc_wsid}")

@pytest.fixture(autouse=True)
def _clarify_off(client, monkeypatch):
    """本文件的用例一律关掉需求澄清门禁。

    原因是 `client` 连的是**开发库 zerocode**（见上面注释），而 changelog/V20261101 已经把
    那套库的 `clarify.enabled` 播成 true。门禁开着时 `write_file` 会在确认卡**之前**被挡回，
    下发的帧数不够，用例里的 `ws.receive_json()` 就永久等待——表现是挂死而不是报错。
    聊天协议用例与澄清无关；澄清自身的覆盖在 tests/test_agent_loop.py 与 tests/test_clarify.py。
    """
    from app.services import config_service as _cs
    real_get_all = _cs.get_all

    async def without_clarify(session, owner_user_id=None):
        cfg = await real_get_all(session, owner_user_id=owner_user_id)
        cfg["clarify.enabled"] = False
        return cfg

    monkeypatch.setattr(_cs, "get_all", without_clarify)


def done(content, tool_calls=None):
    return [{"type": "done", "message": {"role": "assistant", "content": content, "tool_calls": tool_calls}}]

def test_ws_plain_flow(client):
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([
        [{"type": "content_delta", "content": "你"},
         {"type": "content_delta", "content": "好"},
         {"type": "done", "message": {"role": "assistant", "content": "你好", "tool_calls": None}}]])
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "打个招呼"})
        evs = [ws.receive_json() for _ in range(5)]  # session_title,token,token,message_done,status
    types = [e["type"] for e in evs]
    assert types[0] == "session_title" and evs[0]["title"] == "打个招呼"  # 自动命名走在模型输出前
    assert "token" in types and "message_done" in types and "status" in types

def test_ws_records_completed_outcome(client):
    """角标数据源：chat run 正常收工要在 hub 记下最近结果与结束时间。

    数据库 status 完成与取消都落 idle，分不出绿/红；最近结果只能由运行侧记录。
    """
    import time
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([done("好了")])
    sid = client.zc_sid
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "打个招呼"})
        for _ in range(8):
            if ws.receive_json()["type"] == "status":
                break
    hub = client.app.state.hub
    deadline = time.time() + 2
    while sid not in hub.last_outcome and time.time() < deadline:
        time.sleep(0.01)
    rec = hub.last_outcome.get(sid)
    assert rec is not None
    assert rec["outcome"] == "completed"
    assert isinstance(rec["finished_at"], float) and rec["finished_at"] > 0


def test_ws_records_cancelled_outcome(client):
    """用户停止与正常完成在数据库里都是 idle；角标要显示红色只能靠 hub 的结果记录。"""
    import time
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([
        done(None, [{"id": "c1", "function": {
            "name": "ask_user", "arguments": json.dumps({"question": "?", "options": []})}}])])
    sid = client.zc_sid
    hub = client.app.state.hub
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "先挂着"})
        for _ in range(6):
            if ws.receive_json()["type"] == "ask_user":
                break
        ws.send_json({"type": "cancel"})
        for _ in range(6):
            if ws.receive_json()["type"] == "status":
                break
    deadline = time.time() + 2
    while sid not in hub.last_outcome and time.time() < deadline:
        time.sleep(0.01)
    assert hub.last_outcome[sid]["outcome"] == "cancelled"
    assert _db_status_dev(sid) == "idle"  # 数据库分不出取消，角标数据源必须是 hub


def test_ws_records_error_outcome(client):
    import time
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([])  # 第一轮即抛 IndexError
    sid = client.zc_sid
    hub = client.app.state.hub
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "会失败"})
        for _ in range(8):
            if ws.receive_json()["type"] == "status":
                break
    deadline = time.time() + 2
    while sid not in hub.last_outcome and time.time() < deadline:
        time.sleep(0.01)
    assert hub.last_outcome[sid]["outcome"] == "error"
    assert _db_status_dev(sid) == "error"


def test_ws_new_run_clears_previous_outcome(client):
    """上一轮的绿/红不能贴在新一轮头上：run 一开始就清掉旧结果。"""
    import time
    calls = {"n": 0}

    def factory(cfg):
        calls["n"] += 1
        if calls["n"] == 1:
            return ScriptedLLM([done("第一轮完成")])
        return ScriptedLLM([
            done(None, [{"id": "c1", "function": {
                "name": "ask_user", "arguments": json.dumps({"question": "继续？", "options": []})}}])])

    client.app.state.llm_factory = factory
    sid = client.zc_sid
    hub = client.app.state.hub
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "第一轮"})
        for _ in range(8):
            if ws.receive_json()["type"] == "status":
                break
        deadline = time.time() + 2
        while sid not in hub.last_outcome and time.time() < deadline:
            time.sleep(0.01)
        assert hub.last_outcome[sid]["outcome"] == "completed"

        ws.send_json({"type": "user_message", "content": "第二轮"})
        for _ in range(8):
            if ws.receive_json()["type"] == "ask_user":
                break
        assert sid not in hub.last_outcome
        ws.send_json({"type": "cancel"})
        for _ in range(6):
            if ws.receive_json()["type"] == "status":
                break


def test_ws_autotitles_default_session_on_first_message(client):
    """自动命名（2026-09-21）：「新会话」收到首条用户消息 → 改名并下行 session_title，
    侧栏不必重拉列表即可实时刷新（事件排在模型输出之前）。"""
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([done("好的")])
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "帮我写一个待办清单应用\n再加个导出按钮"})
        evs = []
        for _ in range(4):
            ev = ws.receive_json()
            evs.append(ev)
            if ev["type"] == "status":
                break
    assert evs[0] == {"type": "session_title", "title": "帮我写一个待办清单应用"}
    assert client.get(f"/api/sessions/{client.zc_sid}").json()["title"] == "帮我写一个待办清单应用"


def test_ws_skips_autotitle_for_renamed_session(client):
    """用户手动改过名的会话永不被自动命名覆盖：不改库、也不发 session_title 帧。"""
    client.patch(f"/api/sessions/{client.zc_sid}", json={"title": "我起的名字"})
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([done("好的")])
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "随便一句开场白"})
        types = []
        for _ in range(4):
            ev = ws.receive_json()
            types.append(ev["type"])
            if ev["type"] == "status":
                break
    assert "session_title" not in types
    assert client.get(f"/api/sessions/{client.zc_sid}").json()["title"] == "我起的名字"


def test_ws_ask_flow(client):
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([
        done(None, [{"id": "c1", "function": {
            "name": "ask_user",
            "arguments": json.dumps({"question": "选哪个", "options": [{"label": "A"}]},
                                    ensure_ascii=False)}}]),
        done("好的，按 A 继续"),
    ])
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "提问吧"})
        got = None
        for _ in range(6):
            ev = ws.receive_json()
            if ev["type"] == "ask_user":
                got = ev
                break
        assert got and got["questions"][0]["question"] == "选哪个"
        ws.send_json({"type": "ask_submit", "answers": [{"options": ["A"]}]})
        seen_result = seen_done = False
        for _ in range(8):
            ev = ws.receive_json()
            if ev["type"] == "tool_result":
                seen_result = True
                assert ev["result"]["answers"] == [{"options": ["A"]}]
            if ev["type"] == "message_done":
                seen_done = True
                break
        assert seen_result and seen_done

def test_ws_multi_question_rejected(client):
    """单题协议：模型一次传多个问题会被工具拒绝（不静默截断），模型据此改口继续。"""
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([
        done(None, [{"id": "c1", "function": {
            "name": "ask_user", "arguments": json.dumps({"questions": [
                {"question": "用哪种库", "options": [{"label": "X", "recommended": True}, {"label": "Y"}]},
                {"question": "补充说明？"}]}, ensure_ascii=False)}}]),
        done("改为逐个问"),
    ])
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "提问"})
        types, result = [], None
        for _ in range(10):
            ev = ws.receive_json()
            types.append(ev["type"])
            if ev["type"] == "tool_result":
                result = ev["result"]
            if ev["type"] == "message_done":
                break
    assert "ask_user" not in types  # 多题不会弹卡
    assert result and result.get("ok") is False
    assert "一次只能问一个问题" in result.get("error", "")

def test_ws_steer_while_running_then_cancel(client):
    """契约更新（steering 上线后）：执行中再发消息**不再被拒**，而是入队等边界注入；
    取消时队列一并丢弃，runner 的收尾链不变。

    本用例同时盯着「同会话后连覆盖 emit 槽」与取消后的
    tool_result → error(已取消) → status(idle) 三帧次序（brief 原文读 2 帧漏计 tool_result）。
    """
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([
        done(None, [{"id": "c1", "function": {
            "name": "ask_user", "arguments": json.dumps({"question": "?", "options": []})}}])])
    hub = client.app.state.hub
    sid = client.zc_sid
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "先挂着"})
        for _ in range(6):
            if ws.receive_json()["type"] == "ask_user":
                break
        # 第二个连接：并发消息入队；同会话后连覆盖该会话的 emit 槽（per-session 语义），
        # 取消后的事件都发给 ws2。后连首帧是 running 快照（重连状态自洽），不是拒绝。
        with client.websocket_connect(f"/ws/chat/{sid}") as ws2:
            assert ws2.receive_json() == {"type": "status", "status": "running"}
            # 待答的提问卡靠重连补发重建：ask_user 的工具行要等答案回来才落库，
            # 历史里没有这一行，不补发前端就没有回答入口
            assert ws2.receive_json()["type"] == "ask_user"
            # 同连接上行严格 FIFO：插话先入队，cancel 后到 —— 不必（也不能）读 hub.pending 抢时序
            ws2.send_json({"type": "user_message", "content": "插一句"})
            ws2.send_json({"type": "cancel"})
            tail = [ws2.receive_json() for _ in range(3)]  # tool_result + error(已取消) + status(idle)
        assert any(e["type"] == "error" and e["message"] == "已取消" for e in tail)
        assert any(e["type"] == "status" for e in tail)
        assert not any(e["type"] == "steering_done" for e in tail)  # 停止后不再注入
        assert not hub.pending.get(sid)  # 未送达插话一并丢弃，不许偷偷活到下一次 run

def test_ws_cross_session_emit_isolation(client):
    """终审修复轮2回归网：hub 下行 emit 必须按会话分槽（多标签页/多浏览器串扰修复）。
    修复前（全局单槽）：A 会话挂在 ask 上时 B 会话连入覆盖 hub.emit，A 应答恢复后的
    tool_result/message_done/status 全部串到 B 的连接（A 永远收不到，UI 卡 running）。
    修复后：各会话事件只进各自的连接——B 只收到 B 自己的事件，A 的下行全回 A。"""
    calls = {"n": 0}
    def factory(cfg):
        calls["n"] += 1
        if calls["n"] == 1:  # A 会话的 run：ask 挂起 → 应答后补发 tool_result/message_done/status
            return ScriptedLLM([
                done(None, [{"id": "c1", "function": {
                    "name": "ask_user",
                    "arguments": json.dumps({"question": "A的问题", "options": ["x"]}, ensure_ascii=False)}}]),
                done("A完成"),
            ])
        return ScriptedLLM([[{"type": "content_delta", "content": "B"}, *done("B完成")]])
    client.app.state.llm_factory = factory
    sid_a = client.zc_sid
    sid_b = client.post("/api/sessions", json={"workspace_id": client.zc_wsid}).json()["id"]
    with client.websocket_connect(f"/ws/chat/{sid_a}") as ws_a:
        ws_a.send_json({"type": "user_message", "content": "A 开始"})
        for _ in range(6):
            if ws_a.receive_json()["type"] == "ask_user":
                break
        # A 挂在 ask 上；B 会话此刻连入（旧代码在此抢走全局单槽 hub.emit）
        with client.websocket_connect(f"/ws/chat/{sid_b}") as ws_b:
            ws_a.send_json({"type": "ask_submit", "answers": [{"options": ["x"]}]})
            ws_b.send_json({"type": "user_message", "content": "B 开始"})
            # B 读到终态 status 为止：只能看到 B 自己的 message_done("B完成")；
            # 修复前这里会先串入 A 的 tool_result + message_done("A完成") + status(idle)
            seen_done, saw_status = [], False
            for _ in range(10):
                ev = ws_b.receive_json()
                if ev["type"] == "message_done":
                    seen_done.append(ev["content"])
                if ev["type"] == "status":
                    saw_status = True
                    break
            assert saw_status
            assert seen_done == ["B完成"]  # 修复前：串入 "A完成" → RED
        # A 应答后的下行必须全部回到 A 自己的连接（tool_result → message_done("A完成") → status）
        got_tail = saw_status_a = False
        for _ in range(8):
            ev = ws_a.receive_json()
            if ev["type"] == "tool_result" and ev["result"]["answers"] == [{"options": ["x"]}]:
                got_tail = True
            if ev["type"] == "message_done" and ev["content"] == "A完成":
                got_tail = True
            if ev["type"] == "status":
                saw_status_a = True
                break
        assert got_tail and saw_status_a
    # 断连清理：两条连接退出后各自会话槽已 drop，不残留僵尸槽
    hub = client.app.state.hub
    assert sid_a not in hub.emits and sid_b not in hub.emits

# ---------- 修复轮：watchdog 激活（run_task 落库 running）与挂起问答/确认防误报 ----------

def _db_status_dev(session_id: int) -> str:
    """同步测试线程内查询开发库会话状态：自建临时 engine + 一次性事件循环，用完即释放，
    避免与 TestClient 的 portal 事件循环交叉复用连接池。"""
    async def _go():
        engine = make_engine(None)  # None → app.config.database_url()（开发库，与 client fixture 同库）
        try:
            async with engine.connect() as conn:
                return (await conn.execute(_sql("SELECT status FROM chat_session WHERE id=:i"),
                                           {"i": session_id})).scalar_one()
        finally:
            await engine.dispose()
    return asyncio.run(_go())

async def _stale_running_session(engine, root_path: str) -> int:
    """在测试库造一个 status='running'、updated_at 超 10 分钟的孤儿会话，返回会话 id。"""
    async with engine.begin() as conn:
        wid = (await conn.execute(_sql(
            "INSERT INTO workspace (name, root_path) VALUES ('wd', :p) RETURNING id"),
            {"p": root_path})).scalar_one()
        return (await conn.execute(_sql(
            "INSERT INTO chat_session (workspace_id, status, updated_at) "
            "VALUES (:w, 'running', now() - interval '11 minutes') RETURNING id"),
            {"w": wid})).scalar_one()

async def _session_status(engine, session_id: int) -> str:
    async with engine.connect() as conn:
        return (await conn.execute(_sql("SELECT status FROM chat_session WHERE id=:i"),
                                   {"i": session_id})).scalar_one()

def test_run_task_marks_running(client):
    """修复点 1：run_task 先落库 'running' 激活 watchdog；ask 挂起期间 DB status='running'，
    结束后终态回写 'idle'（runner 终态回写未被破坏）。"""
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([
        done(None, [{"id": "c1", "function": {
            "name": "ask_user",
            "arguments": json.dumps({"questions": [{"question": "选哪个", "options": [{"label": "A"}]}]}, ensure_ascii=False)}}]),
        done("完成"),
    ])
    sid = client.zc_sid
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "开始"})
        for _ in range(6):
            ev = ws.receive_json()
            if ev["type"] == "ask_user":
                break
        assert ev["type"] == "ask_user"
        # ask 挂起中（G2 timeout=0 不限时）：执行中状态已落库，watchdog 才有匹配对象
        assert _db_status_dev(sid) == "running"
        ws.send_json({"type": "ask_submit", "answers": [{"options": ["A"]}]})
        for _ in range(8):
            ev = ws.receive_json()
            if ev["type"] == "status":  # 终态 status 事件在 runner._set_status 落库之后发出
                break
    assert _db_status_dev(sid) == "idle"

async def test_watchdog_marks_stale_running(test_engine):
    """修复点 1（watchdog 侧）：hub 无挂起 future 的 stale running 会话被标为 error。
    直测单次巡检 _watchdog_tick（_watchdog 循环体每 60s 调它一次）。"""
    hub = ChatHub()
    sid = await _stale_running_session(test_engine, tempfile.mkdtemp())
    marked = await main_module._watchdog_tick(test_engine, hub)
    assert sid in marked
    assert await _session_status(test_engine, sid) == "error"

async def test_watchdog_skips_pending_ask(test_engine):
    """修复点 2：ask future 挂起（用户作答期间 updated_at 停更属正常等待）不标 error。"""
    hub = ChatHub()
    sid = await _stale_running_session(test_engine, tempfile.mkdtemp())
    fut = asyncio.get_running_loop().create_future()
    hub.ask_futures[sid] = fut
    try:
        marked = await main_module._watchdog_tick(test_engine, hub)
        assert sid not in marked
        assert await _session_status(test_engine, sid) == "running"
    finally:
        hub.ask_futures.pop(sid, None)
        if not fut.done():
            fut.cancel()

async def test_watchdog_skips_locally_running_session(test_engine):
    """长工具轮不 touch updated_at：本进程仍在跑的会话不是孤儿，不得标 error。

    需求澄清模式会把单轮拉得更长（先解读、再逐题拷问、收口后才动文件），这条误判的命中
    率随之上升——2026-11-01 实跑就撞上了一次（会话被标 error 而 runner 还在写文件）。
    崩溃恢复的本职不受影响：重启后 hub.running 为空，见上一条 marks_stale_running。
    """
    hub = ChatHub()
    sid = await _stale_running_session(test_engine, tempfile.mkdtemp())
    hub.running.add(sid)
    try:
        marked = await main_module._watchdog_tick(test_engine, hub)
        assert sid not in marked
        assert await _session_status(test_engine, sid) == "running"
    finally:
        hub.running.discard(sid)

# ---------- 死循环修复：执行中拒绝必须是非终态 busy，不得回 error ----------

def _busy_hanging_llm():
    """单轮：ask_user 挂起（timeout=0 不限时），把会话钉在 running 态。"""
    return ScriptedLLM([
        done(None, [{"id": "c1", "function": {
            "name": "ask_user", "arguments": json.dumps({"question": "?", "options": []})}}])])


def _reject_event(ws):
    """取「并发消息被拒」那一帧；跳过连入补发的 running 快照（实现后首帧是它）。

    TestClient 的 receive 无超时：只读确定会来的帧（快照 1 帧 + 拒绝 1 帧），
    不得盲读定长 N 帧——少一帧就挂死（RED 阶段的 hang 即此）。
    """
    ev = ws.receive_json()
    if ev["type"] == "status" and ev.get("status") == "running":
        ev = ws.receive_json()
    return ev


def test_ws_busy_is_non_terminal(client):
    """插话排满时回 busy（**非终态**），且不打断正在跑的这一轮。

    盯的是 a0cecb1 那个死循环的根：拒绝一旦被发成 error，前端就当本轮终态清掉 running，
    红色「停止」按钮随之消失，用户既发不出也停不掉。user_message 路径现在只在
    「队列排满 / 压缩中」两种情况下拒绝，这里取队列排满（默认上限 20，直接预置占位）。
    """
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([
        done(None, [{"id": "c1", "function": {
            "name": "ask_user", "arguments": json.dumps({"question": "?", "options": []})}}]),
        done("应答后继续"),
    ])
    sid = client.zc_sid
    hub = client.app.state.hub
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "先挂着"})
        for _ in range(6):
            if ws.receive_json()["type"] == "ask_user":
                break
        hub.pending[sid] = [
            {"content": f"占位{i}", "attachment_ids": [], "client_msg_id": None}
            for i in range(20)]  # 顶到默认上限
        ws.send_json({"type": "user_message", "content": "第 21 句"})
        assert _reject_event(ws)["type"] == "busy"
        # busy 不是终态：ask 仍挂起，应答后这一轮照常收尾
        # （预置的 20 条占位插话无字无图，drain 时被整体跳过 → 0 帧 steering_done，
        #   下一帧确定性的 message_done 直接从事件流里读即可）
        ws.send_json({"type": "ask_submit", "answers": [{"answer": "随便"}]})
        for _ in range(60):
            if ws.receive_json()["type"] == "message_done":
                break
        else:
            pytest.fail("busy 之后应答，runner 应跑到 message_done")
    # 被拒的那句话不落库（丢弃语义不变，只是不再伪装成终态错误）
    contents = [m["content"] for m in client.get(f"/api/sessions/{sid}/messages").json()]
    assert "第 21 句" not in contents


def test_ws_compact_busy_is_non_terminal(client):
    """执行中点「压缩上下文」同理回 busy，不得回 error 解锁 UI。"""
    client.app.state.llm_factory = lambda cfg: _busy_hanging_llm()
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "跑着"})
        for _ in range(6):
            if ws.receive_json()["type"] == "ask_user":
                break
        ws.send_json({"type": "compact"})
        assert _reject_event(ws)["type"] == "busy"  # 修复前是 error → 快速 RED
        ws.send_json({"type": "cancel"})  # 收口，免留挂起任务


def test_ws_reconnect_replays_running_status(client):
    """刷新/重连后状态自洽：连入时会话仍在跑 → 首帧补发 status(running)，
    前端据此把「停止」按钮亮回来，不再出现「前端解锁 + 后端在跑」的脱钩死循环。

    写法约束：TestClient 的 receive 无超时，直等补帧会挂死。故连入后立即 cancel，
    让「有实现」与「无实现」都有确定性产出——有则首帧必为 status 快照（connect 时同步
    下发，排在 cancel 引发的收尾事件之前），无则首帧是取消链路的 tool_result/error。
    """
    client.app.state.llm_factory = lambda cfg: _busy_hanging_llm()
    sid = client.zc_sid
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "挂着"})
        for _ in range(6):
            if ws.receive_json()["type"] == "ask_user":
                break
        with client.websocket_connect(f"/ws/chat/{sid}") as ws2:
            ws2.send_json({"type": "cancel"})
            head = ws2.receive_json()
            assert head == {"type": "status", "status": "running"}
            for _ in range(4):  # 收尾链：tool_result / error(已取消) / status(idle)
                if ws2.receive_json()["type"] == "status":
                    break
    # 空闲会话连入不得补发 status 快照（否则每次连接多一帧噪声，且掩盖真实终态）
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([done("正常回复")])
    with client.websocket_connect(f"/ws/chat/{sid}") as ws3:
        ws3.send_json({"type": "user_message", "content": "hi"})
        assert ws3.receive_json()["type"] == "message_done"


def test_ws_reconnect_during_cancel_does_not_replay_running(client):
    """停止已请求、run 还在收口（如浏览器会话 DELETE 未返回）：重连不得补发 running 快照。

    用户点停止后往往紧接着点左侧会话标题（= 重连）；此时若补发 status(running)，界面又把
    任务立成「运行中」，而终态帧发往的是旧连接，就永远停在运行中。白盒构造收口窗口，
    顺带钉住窗口内的上行被拒为 busy 且不进插话队列（否则会被下一轮误注入）。
    """
    import asyncio
    hub = client.app.state.hub
    sid = client.zc_sid
    ev = asyncio.Event()
    ev.set()
    hub.running.add(sid)
    hub.cancel_events[sid] = ev
    try:
        with client.websocket_connect(f"/ws/chat/{sid}") as ws:
            ws.send_json({"type": "user_message", "content": "还在跑吗"})
            head = ws.receive_json()
            assert head["type"] == "busy" and "正在停止" in head["message"]
            assert hub.pending.get(sid) in (None, [])
    finally:
        hub.running.discard(sid)
        hub.cancel_events.pop(sid, None)


def test_ws_reconnect_recovers_pending_ask_from_history(client):
    """切走/刷新后重连：库里确实「有带 ask_user 调用的 assistant 行、没有配对的 tool 行」，
    这份形状能证明有一道题在等回答，但**画不出卡**——前端不把未认领的 tool_calls 物化成调用行，
    待答的题仍要靠重连补发的 ask_user 事件合成（见 test_ws_reconnect_replays_pending_ask）。
    ask future 一直挂着，所以从重连的连接应答照样能推进本轮，不会「既答不了也停不掉」。"""
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([
        done(None, [_ask_tool_call("c1", "重连后还要答")]),
        done("答完了"),
    ])
    sid = client.zc_sid
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "先挂着"})
        for _ in range(6):
            if ws.receive_json()["type"] == "ask_user":
                break
    # 第一连接已断开，ask 仍挂起。历史里必须能看出「有一道题在等回答」
    rows = client.get(f"/api/sessions/{sid}/messages").json()
    carriers = [r for r in rows if r["role"] == "assistant" and r["tool_args"]]
    assert len(carriers) == 1
    call = carriers[0]["tool_args"]["tool_calls"][0]
    assert call["function"]["name"] == "ask_user"
    assert json.loads(call["function"]["arguments"])["question"] == "重连后还要答"
    # 没有配对的 tool 行 = 待答态（有了就是已答/已中断）
    assert not [r for r in rows if r["role"] == "tool"]
    # 重连补发提问事件（待答卡的题目来源）；应答照样推进本轮，终态看 status 而非 message_done
    with client.websocket_connect(f"/ws/chat/{sid}") as ws2:
        assert ws2.receive_json() == {"type": "status", "status": "running"}
        assert ws2.receive_json()["type"] == "ask_user"
        ws2.send_json({"type": "ask_submit", "answers": [{"answer": "答了"}]})
        for _ in range(10):
            ev = ws2.receive_json()
            if ev["type"] == "status" and ev["status"] == "idle":
                break
        else:
            pytest.fail("重连后应答，runner 应跑到终态")


def test_ws_reconnect_replays_pending_ask(client):
    """提问侧与确认侧同一道闸：ask_user 的工具行要等答案回来才落库，所以刷新/切会话后
    历史里没有待答的题。不补发就没有回答入口，ask future 永久挂起、会话卡死。"""
    import time
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([
        done(None, [_ask_tool_call(cid="c1", q="选哪个")]),
        done("好的"),
    ])
    sid = client.zc_sid
    hub = client.app.state.hub
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "问我一句"})
        for _ in range(8):
            if ws.receive_json()["type"] == "ask_user":
                break
        else:
            pytest.fail("ask_user 调用应下发提问事件")
        # runner 先发事件、后清挂起点：等登记完成再断开，避免命中微秒级竞态
        deadline = time.time() + 2
        while sid not in hub.pending_asks and time.time() < deadline:
            time.sleep(0.01)
        assert sid in hub.pending_asks
    with client.websocket_connect(f"/ws/chat/{sid}") as ws2:
        assert ws2.receive_json() == {"type": "status", "status": "running"}
        assert ws2.receive_json()["type"] == "ask_user"
        ws2.send_json({"type": "ask_submit", "answers": [{"answer": "选 A"}]})
        for _ in range(10):
            if ws2.receive_json()["type"] == "message_done":
                break
        else:
            pytest.fail("补发提问后回答，runner 应跑到 message_done")


def test_ws_reconnect_replays_pending_confirm(client, monkeypatch):
    """写入确认卡同一类卡死：重连时补发，confirm future 才能被兑现。"""
    import time
    import app.agent.session_run as session_run
    real_get_all = session_run.config_service.get_all

    async def with_write_confirm(session, owner_user_id=None):
        cfg = await real_get_all(session, owner_user_id=owner_user_id)
        cfg["agent.write_confirm"] = True
        return cfg

    monkeypatch.setattr(session_run.config_service, "get_all", with_write_confirm)
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([
        done(None, [{"id": "c1", "function": {
            "name": "write_file",
            "arguments": json.dumps({"path": "a.txt", "content": "hi"})}}]),
        done("写好了"),
    ])
    sid = client.zc_sid
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "写个文件"})
        for _ in range(8):
            if ws.receive_json()["type"] == "confirm_request":
                break
        else:
            pytest.fail("write_confirm 开启后应收到确认卡")
        # runner 先发确认事件、后登记 future；等登记完成再断开，避免命中微秒级竞态
        hub = client.app.state.hub
        deadline = time.time() + 2
        while sid not in hub.pending_confirms and time.time() < deadline:
            time.sleep(0.01)
        assert sid in hub.pending_confirms
    with client.websocket_connect(f"/ws/chat/{sid}") as ws2:
        assert ws2.receive_json() == {"type": "status", "status": "running"}
        replayed = ws2.receive_json()
        assert replayed["type"] == "confirm_request"
        assert replayed["tool"] == "write_file"
        ws2.send_json({"type": "confirm", "approved": True})
        for _ in range(10):
            if ws2.receive_json()["type"] == "message_done":
                break
        else:
            pytest.fail("补发确认卡后批准，runner 应跑到 message_done")


def test_ws_stale_uplinks_notify_frontend(client):
    """后端进程重启后，卡片在前端仍是可点的幽灵：confirm / ask_submit 上行时既无挂起点
    也不在跑，必须各回一帧。不回的话用户点下去什么也不会发生，卡片永远停在可点状态。"""
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([done("好的")])
    sid = client.zc_sid
    hub = client.app.state.hub
    assert sid not in hub.confirm_futures and sid not in hub.ask_futures
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "confirm", "approved": True})
        ws.send_json({"type": "ask_submit", "answers": [{"answer": "A"}]})
        # 再发一条正常消息取个回执：只等帧的话，实现缺失时用例会挂在收帧上
        ws.send_json({"type": "user_message", "content": "在吗"})
        types = []
        for _ in range(10):
            ev = ws.receive_json()
            types.append(ev["type"])
            if ev["type"] == "status" and ev.get("status") in ("idle", "error"):
                break
    assert types.count("interaction_expired") == 2, \
        f"两条撞空的上行应各回一帧收口幽灵卡，实收 {types}"


# ---------- 插话（steering）：执行中的新消息排队，下一轮工具边界注入 ----------

def _ask_tool_call(cid="c1", q="?"):
    return {"id": cid, "function": {"name": "ask_user",
            "arguments": json.dumps({"question": q, "options": []})}}


def test_ws_steering_injected_at_round_boundary(client):
    """执行中再发一句：不再被拒，也不另起一轮 run —— 它在**下一个工具边界**作为 user 消息
    落库并注入本次对话，模型下一轮就看得见（用户要的"中途补一句结束语/改方向"）。

    顺序契约走**可观察事实**（落库 seq + 下行事件次序），不看 ScriptedLLM.received：
    runner 全程复用同一个 messages list，received 的每个元素都是同一对象的别名，
    拿它断"注入在哪一步之间"等于没断（调试期就是这么骗过自己的）。
    """
    cap = {}
    def factory(cfg):
        cap["llm"] = ScriptedLLM([
            done(None, [_ask_tool_call()]),
            done("收到，按新方向继续"),
        ])
        return cap["llm"]
    client.app.state.llm_factory = factory
    steer = "插一句：改成用 SQLite"
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "先挂着"})
        for _ in range(6):
            if ws.receive_json()["type"] == "ask_user":
                break
        # 同一连接上行严格 FIFO：插话一定排在 ask_submit 之前被处理
        ws.send_json({"type": "user_message", "content": steer})
        ws.send_json({"type": "ask_submit", "answers": [{"answer": "都行"}]})
        evs = []
        for _ in range(10):
            ev = ws.receive_json()
            evs.append(ev)
            if ev["type"] == "status":
                break
    types = [e["type"] for e in evs]
    assert "steering_done" in types, types
    assert types.index("steering_done") < types.index("message_done"), types  # 先注入，后答复
    rows = [(r["role"], r["content"]) for r in client.get(f"/api/sessions/{client.zc_sid}/messages").json()]
    i = next(k for k, (role, c) in enumerate(rows) if role == "user" and c == steer)
    assert rows[i - 1][0] == "tool", rows  # 落在工具结果之后（没拆散 assistant(tool_calls)/tool 对）
    assert rows[i + 1][0] == "assistant", rows  # 模型答复在它之后：这句确实被看见了
    assert sum(1 for role, _ in rows if role == "user") == 2  # 原问题 + 插话
    # 模型**真的看见了这句话**（不是落库了却给模型塞了个 None：expand_mentions 无 @ 时返回 None）
    assert cap["llm"].received[-1][-1] == {"role": "user", "content": steer}


def test_ws_steering_dropped_on_cancel(client):
    """点「停止」后队列里未送达的插话一并丢弃：不落库、不留到下一次 run
    （否则会出现「我以为停了，下一条新消息却被旧队列抢先注入」的错位）。"""
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([done(None, [_ask_tool_call()])])
    hub = client.app.state.hub
    sid = client.zc_sid
    steer = "停止前想补的一句"
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "挂着"})
        for _ in range(6):
            if ws.receive_json()["type"] == "ask_user":
                break
        # 同连接严格 FIFO：插话先入队，cancel 后到（不去抢读 hub.pending 的中间态）
        ws.send_json({"type": "user_message", "content": steer})
        ws.send_json({"type": "cancel"})
        evs = []
        for _ in range(5):
            ev = ws.receive_json()
            evs.append(ev)
            if ev["type"] == "status":
                break
    assert not any(e["type"] == "steering_done" for e in evs)  # 停止后没被偷偷注入
    assert not hub.pending.get(sid)
    contents = [m["content"] for m in client.get(f"/api/sessions/{sid}/messages").json()]
    assert steer not in contents


class _SteerAfterStream(ScriptedLLM):
    """让"最终答复产出的那一刻用户正好插一句"可确定性复现。

    chat_stream 的最后一个事件被消费后，`async for` 还会再推一次生成器才结束，
    所以 after 钩子恰好跑在 runner 的「最终答复分支」之前 —— 正是那条分支要处理的时机。
    """
    def __init__(self, turns, after=None):
        super().__init__(turns)
        self.after = after

    async def chat_stream(self, messages, tools):
        async for ev in super().chat_stream(messages, tools):
            yield ev
        if self.after:
            hook, self.after = self.after, None
            hook()


def test_ws_steering_arriving_with_final_answer_gets_a_round(client):
    """模型已经给出最终答复时插话：不能等下一次提问才被看见 —— 答复照常落库/下发，
    插话紧随其后，再走一轮让模型回应它（顺序必须是「答复在前、插话在后」，否则历史错位）。
    """
    hub = client.app.state.hub
    steer = "补一句：再加个导出按钮"

    def factory(cfg):
        return _SteerAfterStream(
            [done("第一段答复"), done("好，导出按钮加上")],
            after=lambda: hub.queue(
                client.zc_sid,
                {"content": steer, "attachment_ids": [], "client_msg_id": None}, 20))
    client.app.state.llm_factory = factory
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "开始"})
        evs = []
        for _ in range(10):
            ev = ws.receive_json()
            evs.append(ev)
            if ev["type"] == "status":
                break
    types = [e["type"] for e in evs]
    dones = [k for k, t in enumerate(types) if t == "message_done"]
    assert len(dones) == 2, types  # 原答复 + 因插话多走的一轮
    assert "steering_done" in types
    assert dones[0] < types.index("steering_done") < dones[1], types  # 夹在两次答复之间
    rows = [(r["role"], r["content"])
            for r in client.get(f"/api/sessions/{client.zc_sid}/messages").json()]
    i = next(k for k, (role, c) in enumerate(rows) if role == "user" and c == steer)
    assert rows[i - 1] == ("assistant", "第一段答复"), rows  # 顺序：答复在前、插话在后，历史不错位
    assert rows[i + 1][0] == "assistant", rows  # 多出来的一轮确实回应了它


def test_hub_queue_cap_and_drain():
    """hub 队列：入队保序、drain 取空、超上限拒收（ws 侧按 sys_config 传上限）。"""
    hub = ChatHub()
    a = {"content": "第一句", "attachment_ids": [], "client_msg_id": None}
    b = {"content": "第二句", "attachment_ids": [], "client_msg_id": None}
    c = {"content": "第三句", "attachment_ids": [], "client_msg_id": None}
    assert hub.queue(1, a, 2) is True
    assert hub.queue(1, b, 2) is True
    assert hub.queue(1, c, 2) is False  # 满 → ws 回 busy 非终态提示
    assert asyncio.run(hub.pop_pending(1)) == [a, b]
    assert asyncio.run(hub.pop_pending(1)) == []  # drain 即清空，不重复注入


def test_session_detail_exposes_queued_steering(client):
    """刷新时「已排队、尚未注入」的插话不能凭空消失：会话详情带上 hub.pending，
    前端据此把「排队中」气泡还原（否则用户说了话，刷新一下就没了，跟丢消息没区别）。"""
    hub = client.app.state.hub
    sid = client.zc_sid
    hub.queue(sid, {"content": "还在排队的一句", "attachment_ids": [],
                    "client_msg_id": "c1"}, 20)
    hub.queue(sid, {"content": "排第二句", "attachment_ids": [],
                    "client_msg_id": "c2"}, 20)
    detail = client.get(f"/api/sessions/{sid}").json()
    assert detail["pending_steering"] == [
        {"content": "还在排队的一句", "client_msg_id": "c1", "attachments": []},
        {"content": "排第二句", "client_msg_id": "c2", "attachments": []}]
    hub.pending.pop(sid, None)
    assert client.get(f"/api/sessions/{sid}").json()["pending_steering"] == []


def test_ws_manual_compact(client):
    import asyncio as _aio
    from app.db import make_session_factory as _mk_sf
    from app.services.message_service import add_message as _add

    async def _seed():
        eng = make_engine(None)
        sf = _mk_sf(eng)
        try:
            for i in range(12):
                await _add(sf, client.zc_sid, "user" if i % 2 == 0 else "assistant", content=f"消息{i}")
        finally:
            await eng.dispose()
    _aio.run(_seed())
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([
        [{"type": "done", "message": {"role": "assistant", "content": "压缩摘要OK", "tool_calls": None}}]])
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "compact"})
        types = []
        for _ in range(4):
            ev = ws.receive_json()
            types.append(ev["type"])
            if ev["type"] == "compaction_done":
                assert ev["summary"] == "压缩摘要OK"
                break
        assert "compaction_done" in types
        # 开始帧只有一处来源（compact()）：ws 侧再发一次会让聊天流里叠两条「压缩中」
        assert types.count("compacting") == 1


# ---------- 聊天图片输入（WS 协议） ----------

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
DOCX = b"PK\x03\x04\x14\x00" + b"\x00" * 64


def _upload_doc(client, sid, name="需求.docx"):
    r = client.post(f"/api/sessions/{sid}/attachments", params={"filename": name},
                    content=DOCX, headers={"Content-Type": "application/octet-stream"})
    assert r.status_code == 201, r.text
    return r.json()


def test_ws_file_message_allowed_without_vision(client, monkeypatch, tmp_path):
    """US-20：文件附件不进多模态 part，非视觉模型（默认能力位 false）也该收。"""
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path / "data"))
    att_row = _upload_doc(client, client.zc_sid)
    assert att_row["kind"] == "file"
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([done("读到了")])
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "这份文档讲了什么",
                      "attachment_ids": [att_row["id"]], "client_msg_id": "c-doc"})
        for _ in range(8):
            if ws.receive_json()["type"] == "status":
                break
    rows = client.get(f"/api/sessions/{client.zc_sid}/messages").json()
    assert [r["role"] for r in rows] == ["user", "assistant"]
    assert rows[0]["attachments"][0]["kind"] == "file"


def test_ws_mixed_message_still_needs_vision(client, monkeypatch, tmp_path):
    """同一条里只要含图片附件，视觉门照样生效——文件附件不豁免图片的能力要求。"""
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path / "data"))
    img, doc = _upload(client, client.zc_sid), _upload_doc(client, client.zc_sid)
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "",
                      "attachment_ids": [img["id"], doc["id"]], "client_msg_id": "c-mix"})
        ev = _reject_event(ws)
    assert ev["type"] == "busy" and ev["client_msg_id"] == "c-mix"
    assert client.get(f"/api/sessions/{client.zc_sid}/messages").json() == []


def _vision_model(client, vision=True):
    r = client.post("/api/models", json={
        "name": "vl", "base_url": "http://x/v1", "api_key": "k",
        "model": "vl-m", "is_default": True, "supports_vision": vision})
    assert r.status_code == 200, r.text
    return r.json()


def _upload(client, sid, name="a.png"):
    r = client.post(f"/api/sessions/{sid}/attachments", params={"filename": name},
                    content=PNG, headers={"Content-Type": "image/png"})
    assert r.status_code == 201, r.text
    return r.json()


def test_ws_pure_image_message_starts_run(client, monkeypatch, tmp_path):
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path / "data"))
    _vision_model(client)
    att_row = _upload(client, client.zc_sid)
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([done("看到了")])
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "",
                      "attachment_ids": [att_row["id"]], "client_msg_id": "c-img"})
        for _ in range(8):
            if ws.receive_json()["type"] == "status":
                break
    rows = client.get(f"/api/sessions/{client.zc_sid}/messages").json()
    assert [r["role"] for r in rows] == ["user", "assistant"]
    assert rows[0]["content"] == ""
    assert rows[0]["attachments"][0]["id"] == att_row["id"]


def test_ws_image_rejected_when_model_lacks_vision(client, monkeypatch, tmp_path):
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path / "data"))
    att_row = _upload(client, client.zc_sid)
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "",
                      "attachment_ids": [att_row["id"]], "client_msg_id": "c-no"})
        ev = _reject_event(ws)
    assert ev["type"] == "busy" and ev["client_msg_id"] == "c-no"
    assert ev["running"] is False
    assert client.get(f"/api/sessions/{client.zc_sid}/messages").json() == []


def test_ws_image_steering_binds_and_echoes_client_msg_id(client, monkeypatch, tmp_path):
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path / "data"))
    _vision_model(client)
    att_row = _upload(client, client.zc_sid)
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([
        done(None, [_ask_tool_call()]), done("收到图片")])
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "先挂着"})
        for _ in range(6):
            if ws.receive_json()["type"] == "ask_user":
                break
        ws.send_json({"type": "user_message", "content": "",
                      "attachment_ids": [att_row["id"]], "client_msg_id": "c-steer"})
        ws.send_json({"type": "ask_submit", "answers": [{"answer": "ok"}]})
        evs = []
        for _ in range(12):
            ev = ws.receive_json()
            evs.append(ev)
            if ev["type"] == "status":
                break
    done_ev = [e for e in evs if e["type"] == "steering_done"]
    assert done_ev and done_ev[0]["client_msg_id"] == "c-steer"
    rows = client.get(f"/api/sessions/{client.zc_sid}/messages").json()
    users = [r for r in rows if r["role"] == "user"]
    assert len(users) == 2
    assert users[1]["content"] == ""
    assert users[1]["attachments"][0]["id"] == att_row["id"]


def test_ws_image_steering_rejected_when_run_model_lacks_vision(client, monkeypatch, tmp_path):
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path / "data"))
    att_row = _upload(client, client.zc_sid)
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([done(None, [_ask_tool_call()])])
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "先挂着"})
        for _ in range(6):
            if ws.receive_json()["type"] == "ask_user":
                break
        ws.send_json({"type": "user_message", "content": "",
                      "attachment_ids": [att_row["id"]], "client_msg_id": "c-no"})
        ev = _reject_event(ws)
        assert ev["type"] == "busy" and ev["client_msg_id"] == "c-no"
        assert ev["running"] is True
        ws.send_json({"type": "cancel"})
        for _ in range(5):
            if ws.receive_json()["type"] == "status":
                break
    assert not client.app.state.hub.pending.get(client.zc_sid)


def test_ws_image_steering_gate_uses_run_model_not_latest_default(client, monkeypatch, tmp_path):
    """能力门按**本 run 启动时**解析的模型判定，不是收到插话那一刻的默认模型。

    运行开始后才把默认模型换成视觉模型：本 run 的 run_vision 仍为 false，
    带图插话必须按本 run 能力拒绝；若实现改回「收信时临时解析默认模型」，
    这里会放行入队（随后读不到 busy → 断言失败）。
    """
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path / "data"))
    att_row = _upload(client, client.zc_sid)
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([done(None, [_ask_tool_call()]), done("ok")])
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "先挂着"})
        for _ in range(6):
            if ws.receive_json()["type"] == "ask_user":
                break
        _vision_model(client)  # 运行开始后才切到视觉默认模型：本 run 的能力位应仍是 false
        ws.send_json({"type": "user_message", "content": "",
                      "attachment_ids": [att_row["id"]], "client_msg_id": "c-stale"})
        ev = _reject_event(ws)
        assert ev["type"] == "busy" and ev["client_msg_id"] == "c-stale"
        assert ev["running"] is True
        ws.send_json({"type": "cancel"})
        for _ in range(5):
            if ws.receive_json()["type"] == "status":
                break


# 四个预览默认值键（`app_config` 的键名）：ws.py 的 setdefault 与下面两条用例共用同一份名单，
# 默认值的**数值**只在 `preview_tools` 的 DEFAULT_* 常量里有一份字面量
_PREVIEW_CONFIG_KEYS = ("agent.preview_wait_seconds", "agent.preview_log_lines",
                        "agent.preview_max_restarts", "agent.preview_confirm_running")


def test_ws_injects_deploy_hub_and_task_table(client, monkeypatch):
    """接线身份断言：runner 拿到的必须是 app.state 上那**同一个** hub 与任务表。

    漏接线的后果是静默的——ToolContext.deploy_tasks 的默认值是每实例私有空 dict，于是
    「同一应用至多一个部署任务」的守卫看不见 REST 起的任务，双栈保护形同虚设，且无用例会红。
    所以这里钉的是身份（is），不是「非 None」。
    """
    import app.agent.session_run as session_run
    import app.agent.preview_tools as pt
    captured = {}

    # 四个预览默认值必须由 session_run 的 setdefault 补出来，不能让共享开发库 zerocode 里
    # 管理员在设置页写过的值替它们说话（`app_config` 不在 conftest 的 TRUNCATE 名单里，
    # 读库的断言会因环境而红）。桩包一层真实现、再 pop 掉这四个键：断言打的正是
    # 「库里没存这个键时 setdefault 补了什么」这条路径本身。
    real_get_all = session_run.config_service.get_all

    async def defaults_stripped(session, owner_user_id=None):
        cfg = await real_get_all(session, owner_user_id=owner_user_id)
        for key in _PREVIEW_CONFIG_KEYS:
            cfg.pop(key, None)
        return cfg

    monkeypatch.setattr(session_run.config_service, "get_all", defaults_stripped)

    # 模型能力位也必须按身份钉住：runner 里的 preview_page 看图诊断靠 ctx.model_cfg，
    # 漏接线时工具会静默降级成「没有视觉能力」，全绿但功能不存在。
    sentinel_model_cfg = {"id": "spy-model", "supports_vision": False}

    async def fake_resolve_model(sf, session_id, cfg, speaker_user_id=None):
        return sentinel_model_cfg

    monkeypatch.setattr(session_run, "resolve_model", fake_resolve_model)

    class Spy:
        def __init__(self, sf, llm, config_provider, send, ask, confirm, pop_pending=None,
                     deploy_hub=None, dev_tasks=None, model_cfg=None, clarify_waived=None,
                     read_only=False, speaker_user_id=None):
            self.get_cfg = config_provider
            self.send = send
            captured.update(hub=deploy_hub, tasks=dev_tasks, model_cfg=model_cfg)

        async def run(self, session_id, user_text, cancel, attachment_ids=None):
            # 配置在 runner 的调用点上取（与真实 run 同一次 await）：config_getter 是绑定了
            # session_id 的异步闭包，只能在应用的事件循环里 await
            captured["cfg"] = await self.get_cfg()
            await self.send({"type": "status", "status": "idle"})   # 给本用例一个可读到的收尾帧
            return "idle"

    monkeypatch.setattr(session_run, "AgentRunner", Spy)
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([])
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "接线检查"})
        seen = False
        for _ in range(4):
            if ws.receive_json()["type"] == "status":
                seen = True
                break
        assert seen, "runner 的 run 没跑起来（接线断在更前面）"

    assert captured["hub"] is client.app.state.deploy_hub
    assert captured["tasks"] is client.app.state.dev_tasks
    assert captured["model_cfg"] is sentinel_model_cfg
    # 断言引用 `preview_tools` 的常量而不是字面量：默认值只该有一份字面量，
    # ws.py 的 setdefault 与 build_preview_prompt 的 system 文案都必须读同一个来源（改常量时
    # 若 ws.py 还留着旧数字，模型先被骗）
    assert captured["cfg"]["agent.preview_wait_seconds"] == pt.DEFAULT_WAIT_SECONDS
    assert captured["cfg"]["agent.preview_log_lines"] == pt.DEFAULT_LOG_LINES
    assert captured["cfg"]["agent.preview_max_restarts"] == pt.DEFAULT_MAX_RESTARTS
    assert captured["cfg"]["agent.preview_confirm_running"] is pt.DEFAULT_CONFIRM_RUNNING
    # 用 `is`：`cfg.get(key) or DEFAULT_CONFIRM_RUNNING` 在 `==` 下照样通过，而「吃掉库里的 false」
    # 正是真值判断造成的——那条 bug 的铁证是下面「库里 false 能关掉确认」的用例


def test_ws_confirm_switch_can_be_turned_off_from_config(client, monkeypatch):
    """库里的 false 必须能关掉重启确认：`is True` 的默认值断言抓不住 `cfg.get(key) or True`。

    刻意不往共享开发库写平台级 agent.* 行（会漏给别的会话）——config_service 是 session_run 的
    模块属性，打桩它的 get_all 就够了；包一层真实现，免得 llm.* 缺失让 resolve_model 先炸。
    """
    import app.agent.session_run as session_run
    import app.agent.preview_tools as pt
    real_get_all = session_run.config_service.get_all
    captured = {}

    async def fake_get_all(session, owner_user_id=None):
        cfg = await real_get_all(session, owner_user_id=owner_user_id)
        # 先把四个键从库里抹掉：这条用例要证的是「库里存 false → 以库为准」，
        # 而其余三个默认值必须来自 session_run 的 setdefault，不能来自共享开发库里管理员写过的值
        for key in _PREVIEW_CONFIG_KEYS:
            cfg.pop(key, None)
        cfg["agent.preview_confirm_running"] = False      # 等价于管理员在库里把开关拧到 off
        return cfg

    monkeypatch.setattr(session_run.config_service, "get_all", fake_get_all)

    class Spy:
        def __init__(self, sf, llm, config_provider, send, ask, confirm, pop_pending=None,
                     deploy_hub=None, dev_tasks=None, model_cfg=None, clarify_waived=None,
                     read_only=False, speaker_user_id=None):
            self.get_cfg = config_provider
            self.send = send

        async def run(self, session_id, user_text, cancel, attachment_ids=None):
            # 与 test_ws_injects_deploy_hub_and_task_table 同理：config_getter 是绑定了
            # session_id 的异步闭包，只能在应用的事件循环里 await
            captured["cfg"] = await self.get_cfg()
            await self.send({"type": "status", "status": "idle"})
            return "idle"

    monkeypatch.setattr(session_run, "AgentRunner", Spy)
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([])
    with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
        ws.send_json({"type": "user_message", "content": "关掉重启确认"})
        seen = False
        for _ in range(4):
            if ws.receive_json()["type"] == "status":
                seen = True
                break
        assert seen, "runner 的 run 没跑起来（接线断在更前面）"

    assert captured["cfg"]["agent.preview_confirm_running"] is False
    assert captured["cfg"]["agent.preview_wait_seconds"] == pt.DEFAULT_WAIT_SECONDS  # 其余键取代码默认值

# ---------- Ticket 008：被共享者实时旁观（只读 WS） ----------

def _jar_token(client):
    """取 jar 里的 zc_actor 值。同名 cookie 可能因 domain 不同并存（httpx 的
    Cookies.get 会抛 CookieConflict），这里直接扫 jar 取最后一条。"""
    vals = [c.value for c in client.cookies.jar if c.name == "zc_actor"]
    return vals[-1] if vals else None


def _set_token(client, token) -> None:
    """先 clear 再 set：保证 jar 里始终只有一条 zc_actor（同名不同 domain 的并存
    会让后续 httpx 的 get 抛 CookieConflict，也会让请求带两条同名 Cookie）。"""
    client.cookies.clear()
    if token:
        client.cookies.set("zc_actor", token)


def _register_actor(client, prefix: str) -> dict:
    """注册一个旁路账号（随机昵称）并还原调用者 cookie：返回 {id, token, nickname}。"""
    from tests.conftest import mint_invite_sync

    saved = _jar_token(client)
    nick = f"{prefix}-{secrets.token_hex(4)}"
    # 旁路账号同样是「第二个及以后」，凭码进来（ADR-0069）
    r = client.post("/api/auth/register",
                    json={"nickname": nick, "password": "test-pw",
                          "invite_code": mint_invite_sync(client.app_)[0]})
    assert r.status_code == 200, r.text
    token = r.cookies.get("zc_actor")   # 注册响应自己的 Set-Cookie，不翻易冲突的 jar
    _set_token(client, token)
    me = client.get("/api/auth/me").json()
    _set_token(client, saved)
    return {"id": me["id"], "token": token, "nickname": nick}


@contextlib.contextmanager
def _acting_as(client, token: str):
    """临时把 cookie 切成另一个账号。

    先 clear 再 set：jar 里已有同域 zc_actor，叠 set 会发两条同名 Cookie
    （test_isolation_ws_auth 同款教训）。已建立的 WS 连接不受影响——握手已完成。
    """
    saved = _jar_token(client)
    _set_token(client, token)
    try:
        yield
    finally:
        _set_token(client, saved)


def _plant_shared_app(client, *, owner_id: int, collab_id: int) -> int:
    """把 fixture 自建的 workspace 直插成 app_project 并共享给 collab（判权靶心，不烧创建链）。

    app_project 行由用例末尾删掉：fixture teardown 删 workspace 时若还有应用行，
    会顺路执行 down_app_stacks（docker compose down）——本文件不碰 docker 链路。
    """
    from app.deploy import ports

    async def _go():
        sf = client.app.state.session_factory
        async with sf() as s:
            prod_port, dev_port = await ports.allocate_pair(s, probe=lambda p: True)
            aid = (await s.execute(_sql(
                "INSERT INTO app_project (workspace_id, name, slug, scale, stack, "
                "prod_port, dev_port, owner_user_id) VALUES (:w, '旁观应用', :sl, "
                "'small', 'vue3-fastapi', :pp, :dp, :o) RETURNING id"),
                {"w": client.zc_wsid, "sl": f"ws-watch-{secrets.token_hex(4)}",
                 "pp": prod_port, "dp": dev_port, "o": owner_id})).scalar()
            await s.execute(_sql(
                "INSERT INTO app_share (app_id, user_id, created_by) VALUES (:a, :u, :o)"),
                {"a": aid, "u": collab_id, "o": owner_id})
            await s.commit()
        return aid

    return client.portal.call(_go)


def _grant_share(client, app_id: int, user_id: int, created_by: int) -> None:
    """补一行 app_share（给第二个被共享者用；应用行由 _plant_shared_app 负责清理）。"""
    async def _go():
        sf = client.app.state.session_factory
        async with sf() as s:
            await s.execute(_sql(
                "INSERT INTO app_share (app_id, user_id, created_by) VALUES (:a, :u, :o)"),
                {"a": app_id, "u": user_id, "o": created_by})
            await s.commit()
    client.portal.call(_go)


def _drop_planted_app(client, app_id: int) -> None:
    async def _go():
        sf = client.app.state.session_factory
        async with sf() as s:
            await s.execute(_sql("DELETE FROM app_project WHERE id = :i"), {"i": app_id})
            await s.commit()
    client.portal.call(_go)


def test_ws_collaborator_watches_live_run_readonly(client):
    """被共享者用同一入口连 WS：登记为 watcher，不占也不摘所有者的 emit 槽。

    - 连入补发 status(running) 与挂起中的提问（同一张卡，只发给这条连接）；
    - 任意上行（插话/答题/确认/停止/压缩）一律 error「共享旁观为只读」，hub 状态不变；
    - 所有者侧事件序列不受旁观连接接/断影响（emits 槽仍是同一对象，watcher 走另一张表）。
    """
    owner = client.get("/api/auth/me").json()
    collab = _register_actor(client, "ws-collab")
    aid = _plant_shared_app(client, owner_id=owner["id"], collab_id=collab["id"])
    hub = client.app.state.hub
    sid = client.zc_sid
    calls = {"n": 0}

    def factory(cfg):
        calls["n"] += 1
        if calls["n"] == 1:
            return ScriptedLLM([done(None, [_ask_tool_call("c1", "选哪个")]), done("答完了")])
        return ScriptedLLM([done("第二次")])

    client.app.state.llm_factory = factory
    try:
        with client.websocket_connect(f"/ws/chat/{sid}") as ws_owner:
            ws_owner.send_json({"type": "user_message", "content": "开始"})
            for _ in range(6):
                if ws_owner.receive_json()["type"] == "ask_user":
                    break
            else:
                pytest.fail("所有者应收到提问卡")
            owner_emit = hub.emits.get(sid)
            assert owner_emit is not None

            with _acting_as(client, collab["token"]):
                with client.websocket_connect(f"/ws/chat/{sid}") as ws_c:
                    # 重连补发同一份挂起事实：只在旁观连接上出现（不走 hub.emit_event，
                    # 否则所有者会把同一张卡再收一遍）
                    assert ws_c.receive_json() == {"type": "status", "status": "running"}
                    replay = ws_c.receive_json()
                    assert replay["type"] == "ask_user"
                    assert replay["questions"][0]["question"] == "选哪个"

                    # 旁观连接既不占作者槽，也不出现在作者槽里
                    assert hub.emits.get(sid) is owner_emit
                    assert len(hub.watchers.get(sid, ())) == 1

                    # 角标与所有者同源：被共享会话出现在被共享者的 live-status 里
                    ls = client.get("/api/sessions/live-status").json()["sessions"]
                    assert [(x["session_id"], x["running"], x["waiting"]) for x in ls] == [
                        (sid, True, "ask")]

                    # 任意上行 → 只读拒绝；不改 hub 任何状态
                    for frame in (
                        {"type": "user_message", "content": "插一句"},
                        {"type": "ask_submit", "answers": [{"answer": "我答"}]},
                        {"type": "confirm", "approved": True},
                        {"type": "cancel"},
                        {"type": "compact"},
                    ):
                        ws_c.send_json(frame)
                        assert ws_c.receive_json() == {
                            "type": "error", "message": "共享旁观为只读"}
                    assert sid in hub.pending_asks      # 答题没被兑现
                    assert not hub.is_cancelling(sid)   # 停止没生效
                    assert sid not in hub.compacting
                    assert hub.pending.get(sid, []) == []   # 插话没入队

                    # 所有者照常收尾；旁观者同帧收到（fan-out），槽仍是 owner 的
                    ws_owner.send_json({"type": "ask_submit",
                                        "answers": [{"answer": "选 A"}]})
                    tail_o = []
                    for _ in range(12):
                        ev = ws_owner.receive_json()
                        tail_o.append(ev)
                        if ev["type"] == "status":
                            break
                    assert any(e["type"] == "tool_result"
                               and e["result"]["answers"] == [{"answer": "选 A"}]
                               for e in tail_o), tail_o
                    assert any(e["type"] == "message_done" and e["content"] == "答完了"
                               for e in tail_o), tail_o
                    tail_c = []
                    for _ in range(12):
                        ev = ws_c.receive_json()
                        tail_c.append(ev)
                        if ev["type"] == "status":
                            break
                    assert any(e["type"] == "message_done" and e["content"] == "答完了"
                               for e in tail_c)
                    assert hub.emits.get(sid) is owner_emit

                # 旁观断开：只清 watcher 表，所有者的槽原封不动
                assert sid not in hub.watchers
                assert hub.emits.get(sid) is owner_emit

            # 断开旁观后所有者发起新一轮：仍然完整可驱动（槽没被误摘）
            ws_owner.send_json({"type": "user_message", "content": "第二次"})
            tail_o, got_done = [], False
            for _ in range(10):
                ev = ws_owner.receive_json()
                tail_o.append(ev)
                if ev["type"] == "message_done" and ev["content"] == "第二次":
                    got_done = True
                if ev["type"] == "status":
                    break
            assert got_done, tail_o

        # 旁观者那句「插一句」没有任何落库痕迹
        rows = client.get(f"/api/sessions/{sid}/messages").json()
        assert all("插一句" not in (r.get("content") or "") for r in rows)
    finally:
        _drop_planted_app(client, aid)


def test_ws_collaborator_watcher_replays_pending_confirm(client):
    """确认卡与提问卡同一道补发闸：旁观者连入即看到「正在等所有者确认」。

    直接摆 hub.pending_confirms 这一份挂起事实（真实路径由 runner 下发事件后经
    hub.confirm 登记同一 dict）；本用例的靶心是 _watch_only 的补发接线。
    """
    owner = client.get("/api/auth/me").json()
    collab = _register_actor(client, "ws-collab")
    aid = _plant_shared_app(client, owner_id=owner["id"], collab_id=collab["id"])
    hub = client.app.state.hub
    sid = client.zc_sid
    hub.pending_confirms[sid] = {"tool": "write_file", "summary": "写入 a.txt",
                                 "args": {"path": "a.txt"}}
    try:
        with _acting_as(client, collab["token"]):
            with client.websocket_connect(f"/ws/chat/{sid}") as ws_c:
                assert ws_c.receive_json() == {
                    "type": "confirm_request", "tool": "write_file",
                    "summary": "写入 a.txt", "args": {"path": "a.txt"}}
    finally:
        hub.pending_confirms.pop(sid, None)
        _drop_planted_app(client, aid)


def test_ws_collaborator_can_chat_in_own_session(client):
    """被共享者在自己的独立会话上走全权链路（ADR-0102 / 票 001）：能发言、作答、收流。"""
    owner = client.get("/api/auth/me").json()
    collab = _register_actor(client, "ws-collab")
    aid = _plant_shared_app(client, owner_id=owner["id"], collab_id=collab["id"])
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([
        done(None, [_ask_tool_call("c1", "选哪个")]), done("协作者答完了")])
    try:
        with _acting_as(client, collab["token"]):
            r = client.post("/api/sessions", json={"workspace_id": client.zc_wsid})
            assert r.status_code == 200, r.text
            csid = r.json()["id"]
            assert r.json()["access"] == "full"
            with client.websocket_connect(f"/ws/chat/{csid}") as ws:
                ws.send_json({"type": "user_message", "content": "开始"})
                for _ in range(8):
                    if ws.receive_json()["type"] == "ask_user":
                        break
                else:
                    pytest.fail("自有会话应收到提问卡")
                ws.send_json({"type": "ask_submit",
                              "answers": [{"question": "选哪个", "answer": "A"}]})
                got = []
                for _ in range(12):
                    ev = ws.receive_json()
                    got.append(ev)
                    if ev["type"] == "status":
                        break
                assert any(e["type"] == "message_done" and e["content"] == "协作者答完了"
                           for e in got), got
        # 消息落库；所有者也能看到该会话并全权打开
        rows = client.get(f"/api/sessions/{csid}/messages").json()
        assert any(r0.get("content") == "开始" for r0 in rows)
        assert client.get(f"/api/sessions/{csid}").json()["access"] == "full"
    finally:
        _drop_planted_app(client, aid)


def test_ws_multi_participants_same_session_broadcast_and_first_responder(client):
    """ADR-0102 / 票 003：同一会话所有者与创建者同时在线——都收下行事件（多播），
    待答卡先响应者生效（另一方的答案不落库），后到者旧上行收 interaction_expired。"""
    owner = client.get("/api/auth/me").json()
    collab = _register_actor(client, "ws-collab")
    aid = _plant_shared_app(client, owner_id=owner["id"], collab_id=collab["id"])
    hub = client.app.state.hub
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([
        done(None, [_ask_tool_call("c1", "选哪个")]), done("双端收尾")])
    stack = contextlib.ExitStack()
    try:
        with _acting_as(client, collab["token"]):
            csid = client.post("/api/sessions",
                               json={"workspace_id": client.zc_wsid}).json()["id"]
            ws_c = stack.enter_context(client.websocket_connect(f"/ws/chat/{csid}"))
        ws_o = stack.enter_context(client.websocket_connect(f"/ws/chat/{csid}"))
        assert len(hub.emits.get(csid, {})) == 2

        ws_c.send_json({"type": "user_message", "content": "开始"})
        ask_c = ask_o = None
        for _ in range(14):
            ev = ws_c.receive_json()
            if ev["type"] == "ask_user":
                ask_c = ev
                break
        for _ in range(14):
            ev = ws_o.receive_json()
            if ev["type"] == "ask_user":
                ask_o = ev
                break
        assert ask_c and ask_o

        # 所有者先答；创建者随后补答同一张卡 → 不产生第二份答案
        ws_o.send_json({"type": "ask_submit", "answers": [{"answer": "A"}]})
        ws_c.send_json({"type": "ask_submit", "answers": [{"answer": "B"}]})
        tail_c, tail_o = [], []
        for _ in range(16):
            ev = ws_c.receive_json()
            tail_c.append(ev)
            if ev["type"] == "status":
                break
        for _ in range(16):
            ev = ws_o.receive_json()
            tail_o.append(ev)
            if ev["type"] == "status":
                break
        for tail in (tail_c, tail_o):
            assert any(e["type"] == "message_done" and e["content"] == "双端收尾"
                       for e in tail), tail
            assert any(e["type"] == "tool_result"
                       and e["result"]["answers"] == [{"answer": "A"}] for e in tail), tail
            assert not any(e["type"] == "tool_result"
                           and e["result"].get("answers") == [{"answer": "B"}]
                           for e in tail), tail

        # run 收口后旧卡片再上行 → 只回给这条连接 interaction_expired（不广播）
        time.sleep(0.1)
        ws_c.send_json({"type": "ask_submit", "answers": [{"answer": "stale"}]})
        assert ws_c.receive_json() == {"type": "interaction_expired"}
    finally:
        stack.close()
        _drop_planted_app(client, aid)


def test_ws_revoke_shared_collab_closes_full_and_cancels_run(client):
    """ADR-0102 / 票 003：撤销共享立即断开被撤销用户的全权连接（share_revoked+4404），
    并取消其发言触发的 running run；同会话所有者连接不受影响。"""
    owner = client.get("/api/auth/me").json()
    collab = _register_actor(client, "ws-collab")
    aid = _plant_shared_app(client, owner_id=owner["id"], collab_id=collab["id"])
    hub = client.app.state.hub
    client.app.state.llm_factory = lambda cfg: _busy_hanging_llm()
    stack = contextlib.ExitStack()
    try:
        with _acting_as(client, collab["token"]):
            csid = client.post("/api/sessions",
                               json={"workspace_id": client.zc_wsid}).json()["id"]
            ws_c = stack.enter_context(client.websocket_connect(f"/ws/chat/{csid}"))
        ws_c.send_json({"type": "user_message", "content": "挂起"})
        for _ in range(10):
            if ws_c.receive_json()["type"] == "ask_user":
                break
        else:
            pytest.fail("被共享者自有会话应挂起提问")
        assert csid in hub.running

        with client.websocket_connect(f"/ws/chat/{csid}") as ws_o:
            for _ in range(10):
                ev = ws_o.receive_json()
                if ev["type"] == "ask_user":
                    break
            # 撤销共享
            r = client.delete(f"/api/apps/{aid}/share/{collab['id']}")
            assert r.status_code == 200
            assert ws_c.receive_json() == {"type": "share_revoked"}
            with pytest.raises(WebSocketDisconnect) as ei:
                ws_c.receive_json()
            assert ei.value.code == 4404

            tail = []
            for _ in range(16):
                ev = ws_o.receive_json()
                tail.append(ev)
                if ev["type"] == "status":
                    break
            assert any(e["type"] == "error" and e["message"] == "已取消" for e in tail), tail
            assert tail[-1]["type"] == "status"
        for _ in range(40):
            if csid not in hub.running:
                break
            time.sleep(0.05)
        assert csid not in hub.running
        assert csid not in hub.run_meta
    finally:
        stack.close()
        _drop_planted_app(client, aid)


async def test_hub_cancel_runs_for_selects_speaker():
    """只取消被撤销用户发言的 run；同工作区他人的 run 不动。"""
    hub = ChatHub()
    hub.running.update({1, 2})
    hub.cancel_events[1] = asyncio.Event()
    hub.cancel_events[2] = asyncio.Event()
    hub.set_run(1, workspace_id=5, speaker_user_id=10)
    hub.set_run(2, workspace_id=5, speaker_user_id=11)
    assert await hub.cancel_runs_for(workspace_id=5, user_id=10) == 1
    assert hub.cancel_events[1].is_set() and not hub.cancel_events[2].is_set()


def test_ws_stranger_without_share_gets_4404(client):
    """共享不扩散可见性：没有 app_share 行的账号连该会话流仍 4404。"""
    other = _register_actor(client, "ws-stranger")
    with _acting_as(client, other["token"]):
        with pytest.raises(WebSocketDisconnect) as ei:
            with client.websocket_connect(f"/ws/chat/{client.zc_sid}") as ws:
                ws.receive_json()
    assert ei.value.code == 4404
    assert client.zc_sid not in client.app.state.hub.watchers


def test_ws_revoke_closes_target_watcher_only(client):
    """S13/S14：撤销共享 → 该用户的旁观连接先收 share_revoked，再以 4404 关闭；
    同应用另一位被共享者的旁观连接与所有者的 emit 槽都不受影响。"""
    owner = client.get("/api/auth/me").json()
    owner_token = _jar_token(client)
    collab = _register_actor(client, "ws-collab")
    other = _register_actor(client, "ws-collab2")
    aid = _plant_shared_app(client, owner_id=owner["id"], collab_id=collab["id"])
    _grant_share(client, aid, other["id"], owner["id"])
    hub = client.app.state.hub
    sid = client.zc_sid
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([done("撤销后照跑")])

    stack = contextlib.ExitStack()
    try:
        with client.websocket_connect(f"/ws/chat/{sid}") as ws_owner:
            owner_emit = hub.emits.get(sid)
            with _acting_as(client, collab["token"]):
                ws_c = stack.enter_context(client.websocket_connect(f"/ws/chat/{sid}"))
            with _acting_as(client, other["token"]):
                ws_other = stack.enter_context(client.websocket_connect(f"/ws/chat/{sid}"))
            assert len(hub.watchers.get(sid, ())) == 2

            # 所有者撤销 collab 的共享
            r = client.delete(f"/api/apps/{aid}/share/{collab['id']}")
            assert r.status_code == 200
            # 目标连接：先收到撤销帧，随后 4404 断开（不是网络抖动，前端据此不再重连）
            assert ws_c.receive_json() == {"type": "share_revoked"}
            with pytest.raises(WebSocketDisconnect) as ei:
                ws_c.receive_json()
            assert ei.value.code == 4404
            # 旁观登记表只剩另一位；所有者的槽原封不动
            assert len(hub.watchers.get(sid, ())) == 1
            assert hub.emits.get(sid) is owner_emit

            # 另一位旁观者照常收下行：撤销不误伤别人的旁观连接
            ws_owner.send_json({"type": "user_message", "content": "跑一轮"})
            got = []
            for _ in range(10):
                ev = ws_other.receive_json()
                got.append(ev)
                if ev["type"] == "status":
                    break
            assert any(e["type"] == "message_done" and e["content"] == "撤销后照跑"
                       for e in got), got
    finally:
        stack.close()
        _drop_planted_app(client, aid)


# ---------- 委派中途快照补发（Ticket 004 / ADR-0052 §2.4） ----------

def _delegate_turn(call_id, titles):
    return done(None, [{"id": call_id, "function": {
        "name": "delegate",
        "arguments": json.dumps({"tasks": [{"title": t, "brief": f"任务书：{t}"}
                                           for t in titles]}, ensure_ascii=False)}}])


class _RoutedLLM:
    """主 run 走 main 脚本；子 run 按任务书标记路由，hang_marker 命中的永不收口。

    子 run 的 messages[1] 是任务书、主 run 的 messages[1] 是首条用户消息，按标记分流；
    ScriptedLLM 有状态（逐轮 pop），各路由各持一份实例，互不串台。
    """

    def __init__(self, main_turns, sub_turns=None, hang_marker=None):
        self.main = ScriptedLLM(main_turns)
        self.subs = {m: ScriptedLLM(turns) for m, turns in (sub_turns or {}).items()}
        self.hang_marker = hang_marker

    async def chat_stream(self, messages, tools):
        brief = messages[1].get("content") if len(messages) > 1 else ""
        if isinstance(brief, str) and self.hang_marker and self.hang_marker in brief:
            await asyncio.Event().wait()  # 只在取消时被 _wait_or_cancel 收走
            return
        target = self.main
        if isinstance(brief, str):
            for marker, llm in self.subs.items():
                if marker in brief:
                    target = llm
                    break
        async for ev in target.chat_stream(messages, tools):
            yield ev


def _eventually(pred, timeout=3.0):
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def _read_frames_until_status(ws, timeout=15.0, limit=30):
    """有界读取取消后的帧，直到出现终态 status。

    TestClient 的 receive_json 没有超时：真收不到时旧写法会把失败挂成挂死（排查成本极高）。
    这里把读循环放进守护线程，超时即带已收帧失败；读到任何 status 都停，不按 idle 死等——
    收口成 error 时死等只会把失败伪装成挂死。
    """
    import threading
    frames, box = [], {}

    def _read():
        try:
            for _ in range(limit):
                ev = ws.receive_json()
                frames.append(ev)
                if ev.get("type") == "status":
                    break
        except BaseException as e:  # noqa: BLE001  连接被服务端关闭等
            box["error"] = repr(e)

    t = threading.Thread(target=_read, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        pytest.fail(f"取消后 {timeout:g}s 内未收到终态 status："
                    f"frames={frames} err={box.get('error')}")
    return frames


def test_ws_subrun_snapshot_replays_mid_batch(client):
    """批量执行中刷新：连入补发 status(running) 后紧跟 subrun_snapshot，
    任务标题与每行状态与刷新前一致；run 收口即清，重连不再出现幽灵卡。"""
    client.app.state.llm_factory = lambda cfg: _RoutedLLM(
        main_turns=[_delegate_turn("d1", ["调研甲", "调研乙"])], hang_marker="任务书")
    sid = client.zc_sid
    hub = client.app.state.hub
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "开始"})
        starts = 0
        for _ in range(30):
            if ws.receive_json()["type"] == "subrun_start":
                starts += 1
                if starts == 2:
                    break
        else:
            pytest.fail("两条 subrun_start 应已在流上")
        with client.websocket_connect(f"/ws/chat/{sid}") as ws2:
            assert ws2.receive_json() == {"type": "status", "status": "running"}
            assert ws2.receive_json() == {
                "type": "subrun_snapshot",
                "tasks": [{"title": "调研甲"}, {"title": "调研乙"}],
                "subruns": [
                    {"index": 0, "title": "调研甲", "status": "running"},
                    {"index": 1, "title": "调研乙", "status": "running"},
                ],
            }
            ws2.send_json({"type": "cancel"})
            frames = _read_frames_until_status(ws2)
            assert frames[-1] == {"type": "status", "status": "idle"}, frames
    # 收口即清：快照只活在 run 生命周期内（进程重启即丢，与 run 语义一致）
    assert _eventually(lambda: sid not in hub.running)
    assert hub.subruns.get(sid) is None
    # 空闲后重连：首帧直接是正常对话，不再补发 status/subrun_snapshot
    client.app.state.llm_factory = lambda cfg: ScriptedLLM([done("正常回复")])
    with client.websocket_connect(f"/ws/chat/{sid}") as ws3:
        ws3.send_json({"type": "user_message", "content": "hi"})
        assert ws3.receive_json()["type"] == "message_done"


def test_ws_subrun_snapshot_only_current_batch(client):
    """同一会话先后两次委派：快照只承载当前在跑的那批（旧批已收口，由历史行重建）。"""
    client.app.state.llm_factory = lambda cfg: _RoutedLLM(
        main_turns=[_delegate_turn("d1", ["第一批甲"]),
                    _delegate_turn("d2", ["第二批丙"])],
        sub_turns={"第一批": [done("甲完成")]},
        hang_marker="第二批")
    sid = client.zc_sid
    hub = client.app.state.hub
    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "开始"})
        delegations = 0
        second_started = False
        for _ in range(60):
            ev = ws.receive_json()
            if ev["type"] == "tool_call" and ev["name"] == "delegate":
                delegations += 1
            elif delegations == 2 and ev["type"] == "subrun_start":
                second_started = True
                break
        assert second_started, "第二次委派的子 run 应已开跑"
        with client.websocket_connect(f"/ws/chat/{sid}") as ws2:
            assert ws2.receive_json() == {"type": "status", "status": "running"}
            snap = ws2.receive_json()
            assert snap["type"] == "subrun_snapshot"
            assert snap["tasks"] == [{"title": "第二批丙"}]
            assert snap["subruns"] == [
                {"index": 0, "title": "第二批丙", "status": "running"}]
            assert "第一批" not in json.dumps(snap, ensure_ascii=False)
            ws2.send_json({"type": "cancel"})
            frames = _read_frames_until_status(ws2)
            assert frames[-1] == {"type": "status", "status": "idle"}, frames
    assert _eventually(lambda: sid not in hub.running)
    assert hub.subruns.get(sid) is None
