"""Agent 循环：流式对话 + 工具调度 + ask_user 挂起恢复 + 写入确认 + 取消。

事件协议（send 下发）：token/tool_call/tool_result/tool_progress/file_change/message_done/error，
另有 confirm_request（写入或重启预览的确认请求）、status（终态回执）、compacting 与 compaction_done
（自动压缩的开始与完成，两帧都由 compaction_service 发出）与 session_title（首条消息自动命名后的新标题，
前端就地刷新侧栏）。tool_progress 由预览工具经同一个 send 下发，临时、不落库。

message_done 是**轮次收口**，不是执行终态：每个工具轮在派发工具之前也会发一次（content 为空则不发），
把本轮已流式输出的文字固化成一条消息，所以一次执行可以发多次。执行终态只由 status/error 判定。
"""
import asyncio, contextlib, datetime, inspect, itertools, json, time
import logging
from pathlib import Path
from app.agent.preview_tools import (build_preview_prompt, confirm_summary, fetch_app,
                                     need_confirm, resolve_session_app)
from app.agent.browser_tools import build_browser_prompt
from app.agent.browser_session_tools import (build_browser_session_prompt, close_browser_session,
                                             redact_sensitive_step_args)
from app.agent.web_tools import build_web_prompt, build_web_session_prompt
from app.agent.python_tools import build_python_prompt, cleanup_run_scratch
from app.agent.db_tools import db_confirm_summary
from app.agent.prompts import build_app_prompt_blocks, build_clarify_prompt, build_qa_prompt, build_system_prompt
from app.agent import clarify as _cl
from app.agent import registry as _registry
from app.agent.tools import ToolContext, ToolError, execute_tool
from app.agent.mentions import expand_mentions
from app.agent.redact import redact_tool_calls_args, redact_tool_result
from app.services import attachment_service as _att
from app.services import compaction_service as _comp
from app.services import memory_service as _mem
from app.services import test_result_service as _test_ledger
from app.services import tool_metric_service as _tool_metric
from app.services import workspace_git as _workspace_git
from app.deploy.manifest import IMPORTED_STACK
from app.services.message_service import add_message
from app.services.session_title_service import ensure_session_title
from sqlalchemy import text

logger = logging.getLogger(__name__)

# 模型这一轮既没调工具也没给正文（空回复/只回了思考/被长度上限截断）时，不能当「答完」收工：
# 那会让 UI 表现为任务静默停止（清单停在 N/M，无任何报错）。先补一句让模型自己接着做，
# 连续这么多次仍为空就显式报错，把原因交给用户。
_EMPTY_REPLY_RETRIES = 2
_EMPTY_REPLY_NUDGE = (
    "（平台提示）你上一条回复为空：既没有正文，也没有调用任何工具。"
    "若当前任务尚未完成，请直接从断点继续执行，不要重复已完成的步骤；"
    "若已经完成，请简要说明结果。"
)

# 正文非空的「假答完」补催：模型把「接下来要做什么」当最终答复发出（不挂 tool_calls），
# 空回复补催覆盖不到这种形状（实撞：只发「现在读剩下几个组件的接口，然后按真实资料重写。」，
# 清单停在 0/11、绿勾收工）。以 todo_state 里未完成的项为信号让它续做；催满仍坚持结束就
# 放行——用户要求「先讲方案别动手」时要留给模型在正文里交代的余地，别把软停变硬报错。
# 只建清单、没动过任何工作工具的收尾不算「执行中」（那是方案交付），不补催：用户说
# 「先拟个计划」时把模型推向执行比停在计划上更糟。
_STOP_REPLY_RETRIES = 2

def _stop_reply_nudge(unfinished: list[dict]) -> str:
    items = "；".join(f"[{t.get('status')}] {str(t.get('content') or '')[:80]}"
                      for t in unfinished[:8])
    return (
        "（平台提示）你这条回复只有正文、没有调用任何工具，但任务清单里仍有 "
        f"{len(unfinished)} 项未完成：{items}。"
        "不要把「接下来要做什么」当成最终答复：请直接从断点继续执行未完成的任务，"
        "每完成一步立即 todo_write 更新状态；若确实就此结束，请先在正文里说明原因。"
    )

# 「改了行为面却没留下对应用例」的收尾补催（与基础规则 12 同源，ADR-0098 改写旧判据）。
# 旧判据是「写过任何文件而没做任何观测」：写 README 也催，改了业务逻辑跑一条 db_query 就不催。
# 新判据按栈钉「行为面 → 对应用例」：改过该栈行为文件，就要求本轮**跑过该栈测试档**或**增改过
# 该栈用例文件**（二选一）。只催一次：每催一轮是一趟分钟级容器，软停变硬报错更糟。
_VERIFY_NUDGE_RETRIES = 1
# 落盘面：写过才欠账。revert_change 也算——它把文件改回了另一个版本，同样要看一眼结果。
_WRITE_TOOLS = frozenset({"write_file", "edit_file", "delete_file", "move_file", "revert_change"})
# 版本线（ADR-0099）要盯的写面：比用例义务那份宽——下载覆盖与沙箱产物落盘同样改了工作区，
# 只是它们不产生可回填的原文，正因为如此才更需要一个版本点。
_SNAPSHOT_TOOLS = _WRITE_TOOLS | {"web_download", "import_artifact"}
# 各栈有哪几臂可测：static 没有后端（也没有 backend_test 档），其余栈前后端都算。
# imported 栈整体不判（run_check 预设不覆盖导入工程，ADR-0095）。
_ARMS_BY_STACK = {"static": frozenset({"frontend"})}
_DEFAULT_ARMS = frozenset({"backend", "frontend"})
_ARM_LABEL = {"backend": "后端", "frontend": "前端"}
_ARM_FIX = {
    "backend": "run_check(preset=backend_test) 跑工程自己的后端用例（它会先重放结构轨与数据轨，"
               "测的是真实库上的真实行为）；被拒跑时按提示补最小测试基建"
               "（requirements-dev.txt / test 脚本 / src/test 用例）",
    "frontend": "run_check(preset=frontend_test) 跑工程自己的前端用例（vitest + happy-dom，"
                "接口在用例里 mock）；被拒跑时按提示补 frontend/package.json 的 "
                "\"test\": \"vitest run\" 与 frontend/src 下的 *.spec.js",
}


def _write_paths(name: str, args: dict) -> list[str]:
    """从一次成功的写工具调用里取出它碰过的路径（move 两头都算）。"""
    if not isinstance(args, dict):
        return []
    if name == "move_file":
        return [p for p in (args.get("old_path"), args.get("new_path")) if isinstance(p, str)]
    p = args.get("path")
    return [p] if isinstance(p, str) else []


def _test_obligation_nudge(missing: list[str]) -> str:
    """按缺失栈生成催词；保留「可观测验证」字样（既有测试的识别锚）。"""
    verbs = "、".join(f"{_ARM_LABEL[a]}" for a in missing)
    how = "；".join(f"{_ARM_LABEL[a]}改动 → {_ARM_FIX[a]}" for a in missing)
    return (
        f"（平台提示）本轮改了{verbs}的行为代码，但收尾前没有拿到对应的可观测验证："
        f"既没跑过该栈的测试档，也没新增/修改该栈的用例文件。"
        f"请至少做一次再收口：{how}。"
        "改行为就要补对应用例（断言返回值、落库结果、错误码、越权与重复提交被拒——不测 getter、"
        "不测实现细节）。确实验证不了，就在最终答复里写清用了哪种验证、还有什么没验到，不要静默收尾。"
    )


def _arms_of(app: dict | None) -> frozenset[str]:
    """该应用有哪几臂受测：无应用 / 导入工程为 ∅，static 只有前端，其余栈两臂。"""
    if not app:
        return frozenset()
    stack = app.get("stack")
    if stack == IMPORTED_STACK:
        return frozenset()
    return _ARMS_BY_STACK.get(stack, _DEFAULT_ARMS)


def _decode_options_json(text: str):
    """把模型写成字符串的 options 解成值；数组后拖着兄弟键时也只取数组本体。

    实测两种畸形（2026-11-01 / 2026-12-24）：模型把整个数组塞进字符串，还想给数组挂
    recommended / multi_select，写成 `[...], "recommended": true}]`——严格 loads 报 Extra data。
    直接按「解不开就丢」处理的话，提问卡会静默退化成纯输入框。从第一个 `[` 起用 raw_decode
    取数组本体，后面的尾巴丢掉；前端 messageModel.optionsOf 是同一口径。
    """
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.find("[")
    if start < 0:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(text, start)
    except json.JSONDecodeError:
        return None
    return value


def _options_of(raw) -> list:
    """把 options 规整成列表，容忍模型把它**双重编码成 JSON 字符串**（含数组后拖兄弟键的畸形）。

    实测有模型写成 `"options": "[{\\"label\\":...}]"`（字符串里装 JSON）。直接按「非 list 就丢」
    处理的话，提问卡会静默退化成纯输入框——选项凭空消失比报错难查得多，用户看不出是模型
    的锅还是平台的锅。解不出来才回落空列表（= 自由回答）。
    """
    if isinstance(raw, str):
        raw = _decode_options_json(raw)
    if isinstance(raw, list):
        return [opt for opt in (_option_of(o) for o in raw) if opt]
    return []


def _option_of(o) -> dict | None:
    """单个选项规整：label 必须是非空字符串，缺了就拿 description 顶上。

    label 同时是**单选题 radio 的 value**：模型漏 label 时全是 undefined，与「未选」的组值
    相等，AntD 会把每个选项都画成已选、点谁都不变，整张提问卡点不动（实跑撞到）。description
    本来就是模型写给人看的选项正文，顶上后用户选中的文本原样回给模型。两个都没有的选项丢了
    ——画出来也没有任何可读内容。前端 messageModel.optionOf 是同一口径，改一处必须改另一处。
    """
    if isinstance(o, str):
        text = o.strip()
        return {"label": text} if text else None
    if not isinstance(o, dict):
        return None
    label = o.get("label")
    label = label.strip() if isinstance(label, str) else ""
    desc = o.get("description")
    desc = desc.strip() if isinstance(desc, str) else ""
    if not label:
        if not desc:
            return None
        label, desc = desc, ""
    out = {"label": label}
    if desc:
        out["description"] = desc
    if "recommended" in o:
        out["recommended"] = bool(o["recommended"])
    return out


def _normalize_question(q: dict) -> dict:
    text = str(q.get("question") or "").strip()
    if not text:
        raise ToolError("缺少 question")
    out = {"question": text, "options": _options_of(q.get("options"))}
    # 模型有时按 Claude AskUserQuestion 的驼峰 multiSelect 传多选（2026-12-28 线上实撞），
    # 只认 snake_case 会让多选题静默退化成单选。
    if "multi_select" in q:
        out["multi_select"] = bool(q["multi_select"])
    elif "multiSelect" in q:
        out["multi_select"] = bool(q["multiSelect"])
    return out


def _normalize_questions(args: dict) -> list[dict]:
    """单题协议：question/options/multi_select；旧 questions 数组仅兼容单元素。

    多题数组直接报错而不是截断——被丢掉的问题用户根本看不到，等于静默吞需求。
    返回长度恒为 1 的列表，hub/事件/answers 的既有形状不变。
    """
    qs = args.get("questions")
    if isinstance(qs, str):
        # 与 options 同一类畸形：模型把整个数组塞成 JSON 字符串（2026-11-01 实跑撞到）。
        # 不接的话它会走到「缺少 question」分支，白烧一轮才重发。
        try:
            qs = json.loads(qs)
        except json.JSONDecodeError:
            qs = None
    if isinstance(qs, list):
        if len(qs) != 1 or not isinstance(qs[0], dict):
            raise ToolError("一次只能问一个问题，请先只问最关键的一个")
        return [_normalize_question(qs[0])]
    q = args.get("question")
    if isinstance(q, str) and q.strip():
        one = {"question": q, "options": args.get("options")}
        if "multi_select" in args:
            one["multi_select"] = args["multi_select"]
        elif "multiSelect" in args:
            one["multi_select"] = args["multiSelect"]
        return [_normalize_question(one)]
    raise ToolError("缺少 question")


async def snapshot_on_run_close(ctx, *, outcome: str, message_id=None) -> dict | None:
    """run 收口时给工作区版本线落一条快照（ADR-0099）。

    三条出口（正常 / 取消 / 报错）都走这里，「用户点了停止，已落盘的改动没有版本点」这个老缺口
    才真的补上。整段吞异常并只记日志：版本线挂了不许影响对话——客户端等的是 status 帧。
    """
    if ctx is None or not getattr(ctx, "root", None):
        return None                      # 非应用会话（技能/记忆类）没有工作区
    if not (ctx.run_state or {}).get("ws_written"):
        return None                      # 纯读的一轮不留版本点
    try:
        res = await _workspace_git.snapshot(Path(ctx.root), kind="run",
                                           session_id=ctx.session_id, message_id=message_id,
                                           outcome=outcome)
        if not res.get("ok"):
            logger.warning("工作区版本线未落快照 session=%s：%s",
                           ctx.session_id, res.get("detail") or res.get("reason"))
        return res
    except Exception:
        logger.exception("工作区版本线收口异常 session=%s", getattr(ctx, "session_id", "?"))
        return None


class AgentRunner:
    def __init__(self, session_factory, llm, config_provider, send, ask, confirm, pop_pending=None,
                 deploy_hub=None, dev_tasks=None, model_cfg=None, clarify_waived=None, read_only=False,
                 speaker_user_id=None):
        self.sf = session_factory
        self.llm = llm
        self.get_config = config_provider
        self.send = send
        self.ask = ask
        self.confirm = confirm
        # 本轮发言账号（ADR-0102）：技能清单/母本根与记忆 embedding 按它解析；
        # 缺省 None = 按工作区所有者（IM 与存量调用方保持旧行为）。
        self.speaker_user_id = speaker_user_id
        # 执行中用户插话（steering）的取空回调：async (session_id) -> list[dict]，
        # 项为 {content, attachment_ids, client_msg_id}（兼容裸字符串）；
        # 缺省 None = 不支持插话（旧调用方与单测保持原签名可用）
        self.pop_pending = pop_pending
        # 预览工具（规格 2026-10-29 §5.2）：DeployHub 与 REST 共用的部署任务表。
        # 缺省 None = 不接线（既有调用方与单测保持原签名可用），此时工具仍可只读工作。
        self.deploy_hub = deploy_hub
        self.dev_tasks = dev_tasks if dev_tasks is not None else {}
        # 本 run 实际模型的能力位（preview_page 的视觉诊断按这个放行/降级）；缺省 None
        # 表示调用方未提供——浏览器工具仍可用，只是跳过看图诊断。
        self.model_cfg = model_cfg or {}
        # 需求澄清门禁的会话级解除登记表（session_id → bool，由 ChatHub 持有，ADR-0032）：
        # 用户点过「自行决定」的会话不再强制澄清，跨 run 生效。缺省 None = 不接线
        # （既有调用方与单测的原签名可用，此时解除只在本轮内有效）。
        self.clarify_waived = clarify_waived
        # IM 群内只读问答（规格 docs/specs/2026-12-17-im-group-qa.md US-07/08）：True 时工具面走
        # 子 run 只读白名单、澄清门禁关闭、提示不注入写工具/沙箱块并追加问答指引；默认 False 零变化。
        self.read_only = read_only
        # 本轮历史已内联的图片原始字节合计（_history 构建时写入）：插话带图与历史共用
        # 同一份 MAX_INLINE_BYTES 预算，否则一次运行的内联总量可以越过上限
        self._inline_used = 0
        # 本 run 的工具上下文（_inner 建好 ctx 时写入）：run 收口时要用它把浏览器会话关掉
        # （US-21）。放在实例上而不是把 `_inner` 的循环整体缩进 try/finally：一个 runner 只服务
        # 一次 run（app/api/ws.py 每个 run 新建一个），而收口必须覆盖正常结束/取消/报错三条出口。
        self._tool_ctx = None
        # 最近结果（completed/cancelled/error）：数据库 status 把完成与取消都落 idle，
        # 会话状态角标靠这份内存读数分绿/红。不并入 run() 返回值——既有调用方断言返回
        # 的是落库状态（"idle"/"error"），改签名会波及整批测试与语义。
        self.last_outcome = None

    async def _root_of(self, session_id: int):
        async with self.sf() as s:
            row = (await s.execute(text(
                "SELECT w.root_path FROM chat_session cs JOIN workspace w ON w.id = cs.workspace_id WHERE cs.id = :i"),
                {"i": session_id})).first()
        return Path(row[0])  # DB 返回 str；工具层与 send/file_change 均需 Path（f-string 渲染结果不变）

    async def _enabled_skills_of(self, session_id: int) -> list[dict]:
        """session → 本轮发言账号（缺省 workspace.owner_user_id）→ 该用户已启用技能清单。

        一条 join 反查归属再取 enabled 技能；无主历史工作区自然查不到，返回空（不注入空块）。
        技能目录绝对路径直接给 skill_dir，Agent 用 read_file 读全文。
        """
        async with self.sf() as s:
            row = (await s.execute(text(
                "SELECT w.owner_user_id FROM chat_session cs "
                "JOIN workspace w ON w.id = cs.workspace_id WHERE cs.id = :i"),
                {"i": session_id})).first()
            if row is None:
                return []
            uid = self.speaker_user_id if self.speaker_user_id is not None else row[0]
            rows = (await s.execute(text(
                "SELECT us.name, us.description, us.skill_dir FROM user_skill us "
                "WHERE us.owner_user_id = :u AND us.enabled ORDER BY us.id"),
                {"u": uid})).mappings().all()
        return [{"name": r["name"], "description": r["description"], "path": r["skill_dir"]}
                for r in rows]

    async def _skills_root_of(self, session_id: int):
        """会话本轮发言账号的技能母本根（受控读面）：session → speaker（缺省 workspace owner）。"""
        async with self.sf() as s:
            row = (await s.execute(text(
                "SELECT w.owner_user_id FROM chat_session cs JOIN workspace w ON w.id = cs.workspace_id "
                "WHERE cs.id = :i"), {"i": session_id})).first()
        if row is None:
            return None
        uid = self.speaker_user_id if self.speaker_user_id is not None else row[0]
        if uid is None:
            return None
        from app.skills.library import skills_root
        return skills_root(uid)

    async def _workspace_of(self, session_id: int) -> tuple[int | None, int | None]:
        """会话所属工作区与其归属账号：预览工具的身份解析只认这两个值（模型给不出第三个）。"""
        async with self.sf() as s:
            row = (await s.execute(text(
                "SELECT cs.workspace_id, w.owner_user_id FROM chat_session cs "
                "JOIN workspace w ON w.id = cs.workspace_id WHERE cs.id = :i"),
                {"i": session_id})).first()
        return (row[0], row[1]) if row else (None, None)

    async def _resolve_app(self, session_id: int) -> tuple[dict | None, str]:
        """run 开始时解析一次应用身份，返回 `(app, note)`。

        解析不到不是错误（普通工作区就没有应用）；解析出错也只记 warning——预览是增量能力，
        不该让整轮对话失败。note 非空时是一句要注入 system 的说明（工作区绑定了多个应用：
        fail closed，但要让模型能向用户解释为什么用不了）。
        """
        wid, uid = await self._workspace_of(session_id)
        app, note = await resolve_session_app(self.sf, wid, owner_user_id=uid)
        if note:
            logger.warning("会话 %s 的预览工具未挂载：%s", session_id, note)
        return app, note

    async def run(self, session_id: int, user_text: str, cancel: asyncio.Event,
                  attachment_ids: list[int] | None = None) -> str:
        status = "idle"
        outcome = "completed"
        self._tool_ctx = None      # 每个 run 重新绑定：收口只认本次 run 的会话
        self._last_msg_id = None   # 本轮最后一条 assistant 消息 id：喂给版本线当 trailer（004）
        try:
            await self._inner(session_id, user_text, cancel, attachment_ids)
        except _Cancelled:
            await self.send({"type": "error", "message": "已取消"})
            status = "idle"
            outcome = "cancelled"
        except Exception as e:
            await self.send({"type": "error", "message": str(e)})
            status = "error"
            outcome = "error"
        finally:
            try:
                await self._set_status(session_id, status)
            except Exception:
                # 状态落库是旁路：一条 UPDATE 失败不能吞掉下面的 status 帧——客户端靠它
                # 停转圈，DB 行留给 watchdog 按 running 回收。异常本身要留痕，别静默。
                logger.exception("run 收口状态落库失败 session=%s status=%s",
                                 session_id, status)
            await self.send({"type": "status", "status": status})
            # 浏览器会话收口（规格 2026-11-02 US-21）：模型没调 browser_close 也要发 DELETE，
            # 否则 sidecar 会在 mem_limit 1g 里攒僵尸 context。放在状态帧之后、且内部全吞：
            # 一次没收口的清理不该把对话结束的读数拖住最多 10 秒。
            await close_browser_session(self._tool_ctx)
            # 沙箱产物目录收口（ADR-0066 决策 8）：scratch 活到 run 结束供 import_artifact 取，
            # 三条出口都要清，否则宿主临时目录会攒成泄漏。内部 ignore_errors，不抛。
            cleanup_run_scratch(self._tool_ctx)
            # 工作区版本线收口（ADR-0099）：三条出口都要落一条，内部全吞。
            snap = await snapshot_on_run_close(self._tool_ctx, outcome=outcome,
                                               message_id=self._last_msg_id)
            # 自动推确认（ADR-0103）：本轮确实落了新提交且该工作区开着 auto_push 时，
            # 在收口末尾发一条瞬态下行事件让网页聊天页弹确认卡。旁路，内部全吞。
            await self._offer_autopush(snap)
            self.last_outcome = outcome
        return status

    async def _offer_autopush(self, snap) -> None:
        """发 `git_autopush_offer`（不落库、不补发、不进重放）；任何异常只记日志。"""
        try:
            if not (snap and snap.get("ok") and snap.get("committed")) or self._tool_ctx is None:
                return
            wid, _uid = await self._workspace_of(self._tool_ctx.session_id)
            from app.services import git_remote as _git_remote
            payload = await _git_remote.autopush_payload(self.sf, wid, snap.get("sha"))
            if payload:
                await self.send(payload)
        except Exception:
            logger.exception("自动推确认事件发送失败 session=%s",
                             getattr(self._tool_ctx, "session_id", "?"))

    async def _set_status(self, session_id, status):
        async with self.sf() as s:
            await s.execute(text("UPDATE chat_session SET status=:st, updated_at=now() WHERE id=:i"),
                            {"st": status, "i": session_id})
            await s.commit()

    async def _unfinished_todos(self, session_id) -> list[dict]:
        """todo_state 里未完成的项（pending/in_progress），结构见 tools._handle_todo_write。"""
        async with self.sf() as s:
            todos = (await s.execute(text(
                "SELECT todo_state FROM chat_session WHERE id=:i"), {"i": session_id})).scalar()
        return [t for t in (todos or [])
                if isinstance(t, dict) and t.get("status") != "completed"]

    async def _history(self, session_id: int, window: int) -> tuple[list[dict], str | None]:
        # 水位过滤（Task 8）：已压缩摘要覆盖 seq≤wm 的旧消息，原文窗口只取 wm 之后。
        # 重挂（ADR-0030）：历史窗口内最近 2 条带图 user 消息不受水位限制——压缩后
        # 它们仍按原文回到模型上下文，否则工具密集的回合会让刚发过的图也看不见。
        summary, wm = await _comp.latest(self.sf, session_id)
        async with self.sf() as s:
            rows = (await s.execute(text(
                "SELECT id, seq, role, COALESCE(context_content, content) AS content, "
                "tool_call_id, tool_name, tool_args, tool_result "
                "FROM message WHERE session_id=:i AND parent_tool_call_id IS NULL "
                "ORDER BY seq DESC LIMIT :win"),
                {"i": session_id, "win": window})).mappings().all()
        rows = list(reversed(rows))
        # 附件只回放最近两条带图用户消息：内联原图对 token/带宽都太重，更早的退化为
        # 文字占位（文件名仍可见，模型知道自己漏看了什么）。当前消息（窗口最后一条
        # user）永远保留——它正是本轮要回答的对象，预算只能挤掉更早的。
        user_ids = [r["id"] for r in rows if r["role"] == "user"]
        meta = await _att.for_messages(self.sf, session_id, user_ids)
        with_atts = [mid for mid in user_ids if meta.get(mid)]
        inline = set(with_atts[-2:])
        # 水位前只放行被钉住的带图消息；其余旧消息仍只走摘要
        rows = [r for r in rows if r["seq"] > wm or r["id"] in inline]
        self._inline_used = 0
        files = await _att.for_llm(self.sf, sorted(inline)) if inline else {}
        if inline:
            current_id = user_ids[-1] if user_ids else None

            def _inline_bytes(mid):
                # 只算真正会内联的图（文件仍在、data_url 非空）：外部删掉的文件既不挤占
                # 预算，也不该把另一张有效的旧图挤成占位
                return sum(a["size_bytes"] for a in files.get(mid, []) if a.get("data_url"))

            total = sum(_inline_bytes(mid) for mid in inline)
            while total > _att.MAX_INLINE_BYTES:
                droppable = [mid for mid in with_atts if mid in inline and mid != current_id]
                if not droppable:
                    break
                old = droppable[0]
                inline.discard(old)
                total -= _inline_bytes(old)
            # 本 run 后续插话带图要用这份账本（见 _drain_steering）
            self._inline_used = total
            files = {mid: atts for mid, atts in files.items() if mid in inline}
        msgs = []
        for r in rows:
            if r["role"] == "user":
                msgs.append({"role": "user", "content": self._user_content(
                    r["content"], meta.get(r["id"], []), r["id"] in inline,
                    files.get(r["id"], []))})
            elif r["role"] == "assistant":
                calls = (r["tool_args"] or {}).get("tool_calls")
                # 旧版把「空回复」当正常收工，落过 content=NULL 且无 tool_calls 的 assistant 行。
                # 这种行回注给上游会被 OpenAI 兼容端点判非法（assistant 消息必须有 content
                # 或 tool_calls），用户在本会话里再发一句话就 400。空行没有信息量，直接跳过。
                if not (r["content"] or "").strip() and not calls:
                    continue
                m = {"role": "assistant", "content": r["content"]}
                if calls:
                    m["tool_calls"] = calls
                msgs.append(m)
            elif r["role"] == "tool":
                msgs.append({"role": "tool", "tool_call_id": r["tool_call_id"],
                             "content": json.dumps(r["tool_result"], ensure_ascii=False)})
        # 修剪窗口头部拆散的 assistant(tool_calls)/tool 消息对：孤儿 tool 消息或
        # 无结果的 tool_calls 会让 OpenAI 兼容 API 返回 400；从头部逐条丢弃，
        # 直到头部干净或列表为空（数据在内存且 N≤40，O(N²) 可接受）
        while msgs:
            head = msgs[0]
            if head["role"] == "tool":
                if not any(m["role"] == "assistant" and any(
                        tc.get("id") == head["tool_call_id"] for tc in (m.get("tool_calls") or []))
                        for m in msgs):
                    msgs.pop(0)
                    continue
            elif head["role"] == "assistant" and head.get("tool_calls"):
                kept_tools = {m["tool_call_id"] for m in msgs if m["role"] == "tool"}
                if not all(tc.get("id") in kept_tools for tc in head["tool_calls"]):
                    msgs.pop(0)
                    continue
            break
        return msgs, summary

    @staticmethod
    def _user_content(text_val, meta_atts, inline: bool, file_atts) -> str | list:
        """单条用户消息 → LLM content：无图片附件保持字符串，有图片才拼多模态 parts。

        两档分开（ADR-0076 决策 3）：图片附件走 data_url part；文件附件不进上下文，
        只登记数据引用行，由模型自己经 run_python/run_shell 的 inputs 取字节。
        内联时 text 头 + 每张图的 data_url；图片文件缺失（data_url 为 None）只留
        「[图片缺失：名]」文字，不发对应 image_url part——坏 part 会让整轮请求 400。
        占位分支反向告知模型「这里曾有图」，避免它把文件名当工作区路径去 read_file。
        文件桶不受内联预算影响：它不吃 token，没有退化的理由。
        """
        text_val = text_val or ""
        if not meta_atts:
            return text_val
        images = [a for a in meta_atts if a["kind"] == _att.KIND_IMAGE]
        files = [a for a in meta_atts if a["kind"] != _att.KIND_IMAGE]
        file_note = ""
        if files:
            names = ", ".join(a["filename"] for a in files)
            refs = "，".join(f"upload:{a['id']}（{a['filename']}）" for a in files)
            file_note = (f"[文件 ×{len(files)}：{names}]"
                         f"；数据引用（可作 run_python/run_shell 的 inputs）：{refs}")
        if not images:
            return f"{text_val}\n\n{file_note}" if text_val else file_note
        if not inline:
            names = [a["filename"] for a in images]
            refs = "，".join(f"upload:{a['id']}" for a in images)
            note = (f"[图片 ×{len(names)}：{', '.join(names)}（较早的图片已省略）]"
                    f"；数据引用（可作 inputs）：{refs}")
            if file_note:
                note = f"{note}\n\n{file_note}"
            return f"{text_val}\n\n{note}" if text_val else note
        by_id = {a["id"]: a for a in file_atts}
        usable = [by_id[a["id"]] for a in images if by_id.get(a["id"], {}).get("data_url")]
        missing = [a["filename"] for a in images if not by_id.get(a["id"], {}).get("data_url")]
        head = text_val if text_val.strip() else ("[图片]" if usable else "")
        if missing:
            head = (head + "\n" if head else "") + "[图片缺失：" + "，".join(missing) + "]"
        parts = [{"type": "text", "text": head or "[图片]"}]
        parts.extend({"type": "image_url", "image_url": {"url": a["data_url"]}} for a in usable)
        if usable:
            refs = "，".join(f"upload:{a['id']}（{a['filename']}）" for a in usable)
            parts.append({"type": "text",
                          "text": f"[附件数据引用（可作 run_python/run_shell 的 inputs）：{refs}]"})
        if file_note:
            parts.append({"type": "text", "text": file_note})
        return parts

    async def _llm_for(self, cfg):
        llm = self.llm(cfg) if callable(self.llm) else self.llm
        if inspect.isawaitable(llm):
            llm = await llm
        return llm

    async def _build_messages(self, session_id: int, root: Path, cfg: dict, send,
                              user_text: str = "", preview: str | None = None) -> list[dict]:
        """自动压缩（阈值+最小新增双条件，thr=0 关闭）→ 摘要注入 system 尾部 → 水位后窗口消息。"""
        summary, wm = await _comp.latest(self.sf, session_id)
        rows = await _comp.rows_after(self.sf, session_id, wm)
        thr = int(cfg.get("agent.auto_compact_chars", 50000))
        min_new = int(cfg.get("agent.compact_min_new", 6))
        keep = int(cfg.get("agent.compact_keep_recent", 8))
        if thr > 0 and len(rows) >= min_new and len(rows) > keep and _comp.estimate_chars(rows) > thr:
            llm = await self._llm_for(cfg)
            res = await _comp.compact(self.sf, llm, session_id, send, keep)
            if res:
                summary = res["summary"]
        history, _ = await self._history(session_id, int(cfg.get("agent.history_window", 40)))
        from app.deploy.contract import build_app_contract
        skills = await self._enabled_skills_of(session_id)
        system_text = build_system_prompt(str(root), datetime.date.today().isoformat(),
                                          app_contract=build_app_contract(root), skills=skills,
                                          preview=preview,
                                          clarify=(build_clarify_prompt()
                                                   if (_cl.enabled(cfg) and not self.read_only)
                                                   else None))
        if summary:
            system_text += f"\n\n<context_summary>\n{summary}\n</context_summary>"
        # 当前任务清单回灌：todo_write 调用会被历史窗口截掉，模型跨运行就"看不见"清单，
        # 无从"随做随更"；todo_state 是为 UI 持久化的，这里同一事实喂回模型
        async with self.sf() as s:
            todos = (await s.execute(text(
                "SELECT todo_state FROM chat_session WHERE id=:i"), {"i": session_id})).scalar()
        if todos:
            system_text += ("\n\n<current_todos>\n"
                            + json.dumps(todos, ensure_ascii=False)
                            + "\n</current_todos>")
        # 工作区记忆回灌（ticket 002 / D-7，收口见 006）：以当前任务文本为查询做召回，
        # 空命中不注空块（故事 14）——宁可不注入，也不能让空标签污染 system。
        # cfg 直接复用本轮已解析的那份：开关/阈值/预算的口径必须和其余 agent.* 配置同源。
        # 纯图片消息（无文字）没有召回查询词，直接用空文本召回只会命中噪声/报错，
        # 故短路为空（不注块）。
        memories = ([] if not (user_text or "").strip()
                    else await self._memories_of(session_id, user_text, cfg))
        if memories:
            system_text += ("\n\n<memories>\n"
                            + "\n".join(self._memory_line(m) for m in memories)
                            + "\n</memories>")
        # 决策索引回灌（ADR-0033 故事 15）：把 docs/adr 与 docs/specs 的摘要行交给模型，
        # 否则「把决策写成文档」只是把蒸发地点从上下文换成磁盘。与 <memories> 同规矩：
        # 空清单不注块；扫描按与澄清开关无关的独立行为——用户关掉拷问，已有文档仍该被看见。
        decisions = _cl.render_decisions(_cl.collect_decisions(root))
        if decisions:
            system_text += decisions
        return [{"role": "system", "content": system_text}] + history

    async def _memories_of(self, session_id: int, user_text: str,
                           cfg: dict | None = None) -> list[dict]:
        """session → workspace 反查后按当前任务文本召回；任一环为空就返回空（不注块）。

        召回走服务层的唯一接缝 `recall_memories`：开关、相似度阈值、topK、token 封顶和
        向量/关键词降级都在那里面，本方法只负责反查 workspace 和把 cfg 递过去。
        cfg 由本轮传入（006）：loop 已经解析过 owner 视角的配置，服务层再查一次 app_config
        是白的一次往返，还会出现两份真值——改配置后本轮生效与否取决于谁先查到。
        """
        ws = await _mem.workspace_id_of_session(self.sf, session_id)
        if ws is None:
            return []
        return await _mem.recall_memories(self.sf, ws, user_text, cfg=cfg,
                                          embed_user_id=self.speaker_user_id)

    @staticmethod
    def _memory_line(m: dict) -> str:
        """注入行格式委托服务层：预算估算与实际注入必须同源（006）。"""
        return _mem.format_memory_line(m)

    async def _drain_steering(self, session_id: int, root: Path, messages: list[dict]) -> int:
        """注入执行中的用户插话（steering）：落库为普通 user 消息 + 追加到本轮 messages。

        只在**工具边界**调用（一轮开始时工具结果已全部入列），绝不能插在 assistant(tool_calls)
        与它的 tool 结果之间 —— 拆散那一对会让 OpenAI 兼容接口直接 400。
        队列项是对象 {content, attachment_ids, client_msg_id}（兼容老的裸字符串）：
        带图插话与普通消息同一条路径落库绑定附件，再按本 run 的视觉能力渲染给模型。
        注入后回 steering_done（带 client_msg_id），前端据此摘掉「排队中」角标并校验送达。
        返回注入条数（调用方据此判断"还要不要再走一轮"）。
        """
        from app.services import attachment_service as _att
        if not self.pop_pending:
            return 0
        injected = 0
        for item in await self.pop_pending(session_id):
            if isinstance(item, str):
                item = {"content": item, "attachment_ids": [], "client_msg_id": None}
            text_ = (item.get("content") or "").strip()
            ids = item.get("attachment_ids") or []
            if not text_ and not ids:
                continue
            expanded = expand_mentions(root, text_) if text_ else None
            try:
                row = await add_message(self.sf, session_id, "user", content=text_,
                                        context_content=expanded, attachment_ids=ids)
            except ValueError as e:
                # 附件在排队期间被占用/删除：这句插话无法完整送达，单独提示并继续，
                # 不能连累队列里后面的插话，也不能让整轮 run 崩掉。必须用**非终态**
                # busy：error 会被前端当本轮终态清掉执行态，而这轮其实还在跑
                await self.send({"type": "busy", "message": f"插话未能送达：{e}",
                                 "client_msg_id": item.get("client_msg_id"),
                                 "running": True})
                continue
            atts = row.get("attachments") or []
            need = sum(a["size_bytes"] for a in atts)
            # 插话与历史共用一份内联预算（_history 已把本轮历史内联字节记入 _inline_used）：
            # 超预算就降级成「较早的图片已省略」占位，绝不让一次运行的内联总量越过
            # MAX_INLINE_BYTES。送达不受影响——消息照常落库，steering_done 照常下发。
            if atts and self._inline_used + need <= _att.MAX_INLINE_BYTES:
                files = await _att.for_llm(self.sf, [row["id"]])
                self._inline_used += need
                # @展开要进模型可见内容（与主消息路径一致），否则插话里的 "@a.py" 只带原文
                content = self._user_content(expanded or text_, atts, True,
                                             files.get(row["id"], []))
            else:
                content = self._user_content(expanded or text_, atts, False, {})
            messages.append({"role": "user", "content": content})
            await self.send({"type": "steering_done", "content": text_,
                             "client_msg_id": item.get("client_msg_id")})
            injected += 1
        return injected

    async def _inner(self, session_id: int, user_text: str, cancel: asyncio.Event,
                     attachment_ids: list[int] | None = None):
        cfg = await self.get_config()
        root = await self._root_of(session_id)
        # 预览工具（规格 2026-10-29 §5.1）：应用身份只在服务端解析，工具列表随之挂载。
        # 非应用工作区一个 preview_* 都不给模型看——不给它一个「调了才发现不能用」的假工具。
        app, preview_note = await self._resolve_app(session_id)
        preview_prompt = preview_note or (build_preview_prompt(app["stack"]) if app else None)
        if self.read_only:
            # 只读问答模式（规格 2026-12-17-im-group-qa US-08；2026-12-22 修订：问答专属名单）：
            # 工具面走 QA_TOOL_NAMES（ADR-0094），提示只注入与名单一致的应用块 + 问答指引，
            # 不注入写工具/在线沙箱/交互类指引；澄清门禁关闭。
            if app:
                preview_prompt = build_app_prompt_blocks(preview_prompt)
            preview_prompt = (preview_prompt or "") + build_qa_prompt()
            clarify_on = False
            tools = _registry.build_qa_tools(app=bool(app))
        else:
            if app:
                # 数据库指引与工具同生同灭（多应用 fail closed 时两者都不注入）。块顺序固定：
                # <app_diagnostics> → <app_checks> → <database> → <preview> → <browser> → <browser_session>；
                # 前四块由 prompts.build_app_prompt_blocks 产出（子 run 复用同一份），
                # 浏览器两块只属主 run。
                preview_prompt = (build_app_prompt_blocks(preview_prompt)
                                  + build_browser_prompt() + build_browser_session_prompt())
            # 联网指引**恒**注入（ADR-0053）：web_fetch / web_* 是基础工具（SCOPE_ALWAYS），
            # 非应用工作区也挂载，指引随之。Python 沙箱同为基础工具（ADR-0056），指引恒注入。
            # 块顺序在全量视图下是
            # <app_…> → <preview> → <browser> → <browser_session> → <python_sandbox> → <web> → <web_session>，
            # system 尾部恒锚定 </web_session>（见 test_agent_loop 的提示词顺序断言）。
            preview_prompt = ((preview_prompt or "") + build_python_prompt()
                              + build_web_prompt() + build_web_session_prompt())
            # 交互工具的挂载条件与 preview_page 完全一致（规格 §5.1）：只在解析出唯一应用时挂载，
            # 非应用工作区连「调了才发现不能用」的假工具都不给。
            # 挂载由注册表按范围拼装（基础恒在 / 应用 / 澄清），不再在这里手拼几个名单：
            # 非应用工作区连「调了才发现不能用」的假工具都不给；clarify_done 与澄清门禁同生同灭
            # （关掉开关的账户既不该看见它，也不该被一道看不见的闸拦下写入）。
            clarify_on = _cl.enabled(cfg)
            tools = _registry.build_tools(app=bool(app), clarify=clarify_on)
        run_state = {}
        if (clarify_on and self.clarify_waived is not None
                and self.clarify_waived.get(session_id)):
            run_state[_cl.WAIVED_KEY] = True   # 「自行决定」跨 run 生效（ADR-0032 故事 7）
        # 先消费上一次 run 停止/收尾前没来得及注入的插话，再落本次新问题：
        # 保证 DB seq 与对话顺序一致（插话发生在先，新问题在后）
        await self._drain_steering(session_id, root, [])
        expanded = expand_mentions(root, user_text)
        row = await add_message(self.sf, session_id, "user", content=user_text,
                                context_content=expanded, attachment_ids=attachment_ids)
        # 自动命名（2026-09-21）：首条用户消息落库后，仍叫默认「新会话」就按内容派生改名
        # （条件更新 WHERE title=默认：用户手动改过名的永不覆盖）；纯附件消息用首个附件
        # 文件名兜底（前缀按档取）；改名随即下发 session_title 供侧栏就地刷新，不等重拉列表。
        titled = await ensure_session_title(
            self.sf, session_id, user_text, row.get("attachments") or [])
        if titled:
            await self.send({"type": "session_title", "title": titled})
        messages = await self._build_messages(session_id, root, cfg, self.send, user_text,
                                              preview=preview_prompt)
        ctx = ToolContext(root=root, session_id=session_id, session_factory=self.sf, send=self.send,
                          skills_root=await self._skills_root_of(session_id),
                          app=app, cfg=cfg, cancel=cancel, deploy_hub=self.deploy_hub,
                          deploy_tasks=self.dev_tasks, run_state=run_state,
                          model_cfg=self.model_cfg, llm=await self._llm_for(cfg),
                          speaker_user_id=self.speaker_user_id)
        self._tool_ctx = ctx      # run 收口要用它发浏览器会话的 DELETE（见 run 的 finally）
        # 分派硬闸的判据：本轮实际拼给模型的 schema 名单（与挂载同源，见 ADR-0097 后果项）。
        ctx.mounted_tools = _registry.tool_names(tools)
        max_rounds = int(cfg.get("agent.max_tool_rounds", 30))
        # <=0 = 不限工具轮数（与超时参数 <=0 不限制的约定一致），不再 range(0) 零轮即错
        rounds = itertools.count() if max_rounds <= 0 else range(max_rounds)
        empty_retries = 0
        stop_retries = 0
        work_seen = False   # 本次 run 是否动过非 todo 工具（读过/改过 = 真的在执行任务）
        # 用例义务的账只用**本次 run** 的事实，且按栈拆开（ADR-0098）：
        #   changed_arms      写过该栈的行为文件（欠账）
        #   test_touched      写过该栈的用例文件（可抵账，写进文件就是事实、不清零）
        #   tested_after_write 该栈测试档返回过 ok=True（可抵账；该栈之后再写行为文件即作废）
        # 跨 run 累积会让上一轮的自检给这一轮的改动背书，正是补催要防的那类假绿。
        changed_arms: set[str] = set()
        test_touched: set[str] = set()
        tested_after_write: set[str] = set()
        verify_retries = 0
        for _round in rounds:
            if cancel.is_set():
                raise _Cancelled()
            # 边界注入：用户在我们跑工具时说的话，模型下一轮就看得见
            await self._drain_steering(session_id, root, messages)
            llm = await self._llm_for(cfg)
            final = None
            finish_reason = None
            # 停止不能等「下一个流事件」才生效：上游迟迟不吐 token 时 async for 会一直挂着，
            # 所以把 __anext__ 放进可被 cancel 竞速的任务里等（见 _wait_or_cancel）
            stream = llm.chat_stream(messages, tools)
            while True:
                pending = asyncio.ensure_future(stream.__anext__())
                try:
                    ev = await _wait_or_cancel(pending, cancel)
                except StopAsyncIteration:
                    break
                if ev is _CANCEL:
                    await _abort_stream(stream, pending)
                    raise _Cancelled()
                if ev["type"] == "reasoning_delta":
                    await self.send(ev)
                elif ev["type"] == "content_delta":
                    await self.send({"type": "token", "delta": ev["content"]})
                elif ev["type"] == "done":
                    final = ev["message"]
                    finish_reason = ev.get("finish_reason")
            if final is None:
                # 流正常结束但没有 done 事件：不拿 AttributeError 当结论，给一句能定位的错
                raise RuntimeError("模型流结束时没有返回完整消息（缺少 done 事件）")
            if final.get("tool_calls"):
                empty_retries = 0
                stop_retries = 0
                # 凭据遮断（Ticket 010）：三个持久/展示出口（落库、回注、事件推送）共用
                # 同一份净化后的 tool_calls；工具执行 _dispatch 仍收原始 args——会话历史防
                # 泄露 ≠ 破坏工具本意，fs_write 之类得能把用户真正要写的凭据落盘。
                original_calls = final["tool_calls"]
                sanitized_calls, _ = redact_tool_calls_args(original_calls)
                # 参数侧的 sensitive 遮断（裁定 R-33，US-19）：规则表只认凭据**形态**，
                # `{"action":"fill","target":"r7kqmbt","value":"hunter2"}` 里那种不成形态的口令它抓不住，
                # 于是它会原样进 message.tool_args 并被通用折叠块明文打印出来。
                # 判定与 `_step` 写 browser_log 时同口径，但参数侧多两条从严（C-1，裁定 R-34/R-35/R-36/R-38）：
                # ① 未知句柄也遮（`is_sensitive_ref_or_unknown`）；② 位次从严——`browser_refs`
                # 这一份是**本轮开始时**的清单（下面取一次就整轮不变），只有**本条消息在这一步之前
                # 没有别的浏览器调用改写过页面**的那条 `browser_step` 能拿它当权威。改写者不止
                # `_step`：`_open` 同样往 `browser_refs` 写新页清单，`_close` 之后的 step 填不进表单
                # 却照样明文落库，所以同一条消息里排在前面的 open / close 也占位次（R-36）；位次按
                # `function.name` 命中名单就数，
                # **不看它的 `arguments` 能不能解析**（R-38）：下面那行 `exec_args` 把空串与畸形 JSON
                # 一律换成 `{}` 照样派发，而 `browser_open` 的 `"required": []` 让 `_open(ctx, {})`
                # 真的开了一页、真的换了清单。位次 2 起为什么不能再信那份轮初清单——成立的是三支
                # （发现项 F-10：旧说法里的「复用旧编号」那支**已经作废**，令牌每次扫描整批换发，
                # 上一轮的 `e2` 在这一轮的页面上根本不存在，它只会命中「未知即遮」，撑不起位次规则）：
                # 同一条消息里第一条 step 返回的新清单，参数侧这一轮永远读不到；
                # 清单里查得到的那个令牌，指向的节点可能被 Vue 就地改了类型（搜索框翻成口令框，
                # 句柄本身还活着，未知即遮兜不到这一支）；
                # 同一条消息里换过页、或排在前面那条的 args 畸形却仍被派发。
                # 而落库这行写在派发之前，那份中途清单永远写不出来，所以一律按 sensitive 遮。
                # 一处遮一处不遮就是漏，验收口径是「两侧对同一个 value 给同一个结论」。
                # 只改落库/推送那一份（与下面 tool_result 那条同一个形状）：工具执行收
                # original_calls（原值必须送达 sidecar，否则登录根本填不进去），当轮回注模型的
                # assistant tool_calls 也留原值——模型下一步重试同一个表单时不能读回占位符。
                persisted_calls, _ = redact_sensitive_step_args(
                    sanitized_calls, ctx.run_state.get("browser_refs"))
                final["tool_calls"] = persisted_calls
                _row = await add_message(self.sf, session_id, "assistant",
                                         content=final.get("content"),
                                         reasoning=final.get("reasoning"),
                                         tool_args={"tool_calls": persisted_calls})
                self._last_msg_id = _row.get("id") if isinstance(_row, dict) else None
                messages.append({"role": "assistant", "content": final.get("content"),
                                 "tool_calls": sanitized_calls})
                # 轮次收口：本轮的文字必须在派发工具**之前**固化下发。上面那行已经把它存进库了，
                # 缺的只是事件——不补的话这段文字只活在前端的流式缓冲区里，等下一轮收口到达时
                # 被直接抹掉，表现为「问答结束后，提问前那段说明消失了」，而刷新页面又回来。
                # content 为空则不发：发了前端会 push 一条空 assistant 消息，实时与历史条数就此叉开。
                if final.get("content"):
                    await self.send({"type": "message_done", "content": final["content"],
                                     "id": self._last_msg_id})
                # 结构被遮断原样保留（id/type/name 不变、只改 arguments），按位次配对：
                # exec_tc 供工具真实执行，push_tc 供前端事件展示。等长同序是配对成立的前提，
                # 加一道廉价护栏：万一将来给遮断加了过滤分支致列表变短，在这里显式炸，
                # 不要静默丢一个工具调用 / 错位 tool_call_id 配对（OpenAI 兼容 API 会 400）。
                assert len(persisted_calls) == len(original_calls)
                pairs = list(zip(original_calls, persisted_calls))
                for idx, (exec_tc, push_tc) in enumerate(pairs):
                    if cancel.is_set():
                        await self._pair_undispatched(session_id, pairs[idx:])
                        raise _Cancelled()
                    name = exec_tc["function"]["name"]
                    if name != "todo_write":
                        work_seen = True
                    try:
                        exec_args = json.loads(exec_tc["function"]["arguments"] or "{}")
                    except json.JSONDecodeError:
                        exec_args = {}
                    try:
                        push_args = json.loads(push_tc["function"]["arguments"] or "{}")
                    except json.JSONDecodeError:
                        push_args = {}
                    await self.send({"type": "tool_call", "name": name, "args": push_args})
                    started = time.perf_counter()
                    # 在途工具同样要能被停止唤醒：run_check 上限 900s、部署类更久，
                    # 只等它返回再采样 cancel 会让 hub.running 长时间不清（侧栏一直转圈、
                    # 重连补发的 status(running) 又把任务立回来）
                    dispatch = asyncio.ensure_future(
                        self._dispatch(ctx, cfg, session_id, name, exec_args, cancel,
                                       call_id=exec_tc.get("id")))
                    result = await _wait_or_cancel(dispatch, cancel)
                    if result is _CANCEL:
                        # 这条调用已下发过 tool_call 事件：补一条 cancelled 结果并落库，
                        # 配对才完整（ADR-0029：实时事件与刷新后的历史同形）
                        dispatch.cancel()
                        with contextlib.suppress(BaseException):
                            await dispatch
                        result = {"cancelled": True}
                        await self._note_tool_metric(
                            session_id, name, result,
                            int((time.perf_counter() - started) * 1000), _round)
                        sanitized_result = redact_tool_result(result)
                        await add_message(self.sf, session_id, "tool",
                                          tool_call_id=exec_tc.get("id"),
                                          tool_name=name, tool_result=sanitized_result)
                        await self.send({"type": "tool_result", "name": name,
                                         "result": sanitized_result})
                        await self._pair_undispatched(session_id, pairs[idx + 1:])
                        raise _Cancelled()
                    await self._note_tool_metric(session_id, name, result,
                                                 int((time.perf_counter() - started) * 1000),
                                                 _round)
                    # 用例义务记账（ADR-0098）：只在工具**没有失败**时改状态（ToolError 会变成
                    # ok=False 的正常结果，写失败的文件不该欠下一笔用例账）。
                    if isinstance(result, dict) and result.get("ok") is not False:
                        if name in _SNAPSHOT_TOOLS:
                            ctx.run_state["ws_written"] = True   # 版本线：本轮确实写过工作区
                        if name in _WRITE_TOOLS:
                            for p in _write_paths(name, exec_args):
                                arm, is_spec = _test_ledger.classify_write(p)
                                if arm is None:
                                    continue
                                if is_spec:
                                    test_touched.add(arm)      # 补了用例：写进文件就是事实，不清零
                                else:
                                    changed_arms.add(arm)      # 改了行为：欠账，且该栈的已验作废
                                    tested_after_write.discard(arm)
                        elif name == "run_check":
                            arm = _test_ledger.arm_of(result.get("preset"))
                            if arm is not None and result.get("ok"):
                                tested_after_write.add(arm)    # 被拒跑 ok=False 不算跑过
                    # 凭据遮断（Ticket 010 第五出口）：tool_result 落库 / WS 推送走净化版，
                    # 但**当轮回注模型仍用原文**——read_file 的真实内容必须进 messages，
                    # 否则模型看不到文件、edit_file 构造不出 old_string。平台侧库/事件不留
                    # 明文；跨轮从净化库重建历史，回注自然无明文（要再看可 read_file 重读）。
                    sanitized_result = redact_tool_result(result)
                    await add_message(self.sf, session_id, "tool", tool_call_id=exec_tc.get("id"),
                                      tool_name=name, tool_result=sanitized_result)
                    await self.send({"type": "tool_result", "name": name, "result": sanitized_result})
                    # default=str 是最后一道兜底：工具漏回一个 Decimal/datetime 时，宁可模型
                    # 读到字符串形态，也不能在这里抛 TypeError——那会让整轮中止、结果丢失，
                    # 而前端只留一条「重试」，点一次再炸一次。
                    messages.append({"role": "tool", "tool_call_id": exec_tc.get("id"),
                                     "content": json.dumps(result, ensure_ascii=False, default=str)})
                continue
            if not (final.get("content") or "").strip():
                # 空回复不能当「正常答完」：这一分支原本会落一条 content=NULL 的 assistant 行、
                # 发一条 message_done(null) 后返回 idle，前端什么都画不出来——用户看到的就是
                # 「任务跑到一半停了，没有任何报错」。补一句让模型自己续上，连续为空才报错。
                empty_retries += 1
                logger.warning("会话 %s 第 %s 轮：模型返回空回复（finish_reason=%s），补催 %s/%s",
                               session_id, _round + 1, finish_reason,
                               empty_retries, _EMPTY_REPLY_RETRIES)
                if empty_retries > _EMPTY_REPLY_RETRIES:
                    raise RuntimeError(
                        f"模型连续返回空回复（finish_reason={finish_reason or '未知'}），本轮未完成。"
                        "常见原因是输出长度上限耗尽或上游流被提前关闭；可重新发送「继续」重试。")
                messages.append({"role": "user", "content": _EMPTY_REPLY_NUDGE})
                continue
            _row = await add_message(self.sf, session_id, "assistant",
                                     content=final.get("content"),
                                     reasoning=final.get("reasoning"))
            self._last_msg_id = _row.get("id") if isinstance(_row, dict) else None
            await self.send({"type": "message_done", "content": final.get("content"),
                             "id": self._last_msg_id})
            # 答复已出，但期间用户还在说话：不能等下一次提问才被看见 —— 答复先落库/入列，
            # 插话紧随其后，再走一轮让模型回应（队列空了就正常收工）
            messages.append({"role": "assistant", "content": final.get("content")})
            if await self._drain_steering(session_id, root, messages):
                stop_retries = 0
                continue
            unfinished = await self._unfinished_todos(session_id)
            if work_seen and unfinished and stop_retries < _STOP_REPLY_RETRIES:
                stop_retries += 1
                logger.warning("会话 %s：模型以正文收尾但任务清单仍有 %s 项未完成，补催 %s/%s",
                               session_id, len(unfinished), stop_retries, _STOP_REPLY_RETRIES)
                messages.append({"role": "user", "content": _stop_reply_nudge(unfinished)})
                continue
            # 清单勾完、正文也齐了，但改过行为面却没留下对应用例：补催一次点名缺哪一栈。
            # 门只在应用工作区生效——非应用工作区压根没挂 run_check，催它等于逼它烧一轮无果的调用；
            # read_only（群问答）的名单里没有写工具，天然走不到这里；导入工程不在预设覆盖内
            # （ADR-0095），催它同样是空转。催满即放行，不做硬闸。
            arms = _arms_of(app)
            missing = [a for a in ("backend", "frontend")
                       if a in changed_arms and a in arms
                       and a not in tested_after_write and a not in test_touched]
            if (app and not self.read_only and work_seen and missing
                    and verify_retries < _VERIFY_NUDGE_RETRIES):
                verify_retries += 1
                logger.warning("会话 %s：本轮改过行为面（%s）却无用例/测试档兜底，补催 %s/%s",
                               session_id, "/".join(missing), verify_retries,
                               _VERIFY_NUDGE_RETRIES)
                messages.append({"role": "user", "content": _test_obligation_nudge(missing)})
                continue
            return
        raise RuntimeError(f"已达到最大工具轮数（{max_rounds}）")

    async def _pair_undispatched(self, session_id, pairs):
        """中断落在轮中间：给没派发的调用补写配对 tool 行，并补下发同样两个事件。

        库里缺这些行会留下「assistant 行带 N 个 tool_calls、只有 k 条 tool 行」的孤儿。
        _history 只从窗口**头部**修剪孤儿，中间的修不到，回注模型时 OpenAI 兼容 API 会 400；
        前端也会把没人认领的调用画成永远待答的死卡。事件一并补齐，实时流才不与刷新后的历史叉开。"""
        for exec_tc, push_tc in pairs:
            name = exec_tc["function"]["name"]
            try:
                push_args = json.loads(push_tc["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                push_args = {}
            await self.send({"type": "tool_call", "name": name, "args": push_args})
            # 落库与下发共用同一个对象：两处各写一遍字面量，改一处就会让实时与历史叉开
            cancelled = {"cancelled": True}
            await add_message(self.sf, session_id, "tool", tool_call_id=exec_tc.get("id"),
                              tool_name=name, tool_result=cancelled)
            await self.send({"type": "tool_result", "name": name, "result": cancelled})

    async def _note_tool_metric(self, session_id, name, result, duration_ms, round_no):
        """一次工具调用一行度量（2026-11-10）：工具名/成败/耗时/结果体积/截断/拒绝/轮次。

        记录的是 `_dispatch` 的返回值——也就是**模型实际看到的那份**（预算已施加、确认标记
        已写入），所以轮次与体积能与真实上下文成本对上。写入本身是旁路，服务层吞异常。
        `ask_user` 的耗时会包含用户思考/离开的时间，读聚合时按工具分开看，别拿总均值当性能。
        """
        payload = result if isinstance(result, dict) else {}
        denied = payload.get("confirm") == "denied"
        ok = payload.get("ok") is not False and not payload.get("cancelled") and not denied
        try:
            chars = len(json.dumps(result, ensure_ascii=False, default=str))
        except (TypeError, ValueError):
            chars = 0
        truncated = bool((payload.get("_budget") or {}).get("truncated"))
        await _tool_metric.record(
            self.sf, session_id=session_id, tool_name=name, ok=ok, duration_ms=duration_ms,
            result_chars=chars, truncated=truncated, denied=denied, round_no=round_no)

    @staticmethod
    def _denied(cancel, message):
        """确认没通过：区分「用户点了拒绝」与「用户点了停止」。

        hub.cancel 把 confirm future 解成 False，只看这个布尔值会把中断记成拒绝——
        刷新后留痕说用户拒绝了这次写入，其实用户只是停了执行。提问侧早就分了这两种
        （ask future 解成 None → cancelled），确认侧对齐。

        结果里的 confirm 字段是前端已答态确认卡的**唯一**判据：它必须落库，历史里没有
        事件可读。不复用裸 cancelled/ok——中断补写的配对行也是 {cancelled: true}，
        那条属于没派发的普通工具，画成确认卡就是假阳性。"""
        if cancel.is_set():
            return {"cancelled": True, "confirm": "cancelled"}
        return {"ok": False, "error": message, "confirm": "denied"}

    async def _dispatch(self, ctx, cfg, session_id, name, args, cancel, call_id=None):
        if self.read_only:
            # 只读问答模式的硬围栏（规格 2026-12-17-im-group-qa US-07；2026-12-22 修订：ADR-0094
            # 问答专属名单 QA_TOOL_NAMES）：不只靠模型看不见 schema，被注入的 tool_call 点名名单
            # 之外的工具（含 run_python/run_shell/写工具/ask_user/clarify_done/delegate）
            # 一律在分派入口拒掉，绝不执行、绝不进确认挂起。
            spec = _registry.spec_of(name)
            if (spec is None or name not in _registry.QA_TOOL_NAMES
                    or (spec.scope == _registry.SCOPE_APP and not ctx.app)):
                return {"ok": False, "error": f"只读问答模式不可调用工具: {name}"}
        elif ctx.mounted_tools is not None and name not in ctx.mounted_tools:
            # 主 run 分派硬闸（ADR-0097 后果项）：本轮没拼进 schema 的工具被点名也不执行。
            # 堵住三类「模型看不见却调得动」：scope=qa 的执行器、关掉开关的 clarify_done、
            # 无 app 工作区下的应用级工具。判据与挂载同源，不另抄名单。
            return {"ok": False, "error": f"本轮未挂载该工具: {name}", "blocked_by": "not_mounted"}
        if name == "ask_user":
            timeout = cfg.get("agent.ask_timeout_seconds", 0)
            try:
                questions = _normalize_questions(args)
                ans = await asyncio.wait_for(self.ask(session_id, questions, timeout),
                                             None if timeout in (None, 0) else float(timeout))
            except ToolError as e:
                return {"ok": False, "error": str(e)}
            except asyncio.TimeoutError:
                return {"cancelled": True, "reason": "提问超时"}
            if ans is None:
                return {"cancelled": True}
            result = {"answers": ans.get("answers", [])}
            if _cl.enabled(cfg):
                declined = bool(ans.get("declined"))
                _cl.note_ask(ctx.run_state, declined=declined)
                if declined and self.clarify_waived is not None:
                    self.clarify_waived[session_id] = True
            return result
        if name == "clarify_done":
            # 收口声明不派发任何动作，本身就是结果。understanding 是用户对这次「自声明豁免」
            # 唯一看得见的东西——缺了它，豁免就又变回模型说了算（ADR-0032）。
            understanding = str(args.get("understanding") or "").strip()
            if not understanding:
                return {"ok": False,
                        "error": "clarify_done 必须给出 understanding：一句话说清你对本次需求的理解"}
            basis = _cl.note_done(ctx.run_state, args.get("basis"))
            result = {"ok": True, "basis": basis, "understanding": understanding,
                      "asked": int(ctx.run_state.get(_cl.ASKS_KEY) or 0)}
            assumptions = args.get("assumptions")
            if isinstance(assumptions, list) and assumptions:
                result["assumptions"] = [str(a) for a in assumptions][:20]
            return result
        if name == "delegate":
            # 子 run 委派（ADR-0052）：与 ask_user 同列由循环特殊处理——执行器需要 runner 侧的
            # 技能/记忆/应用上下文装配，走不了 execute_tool 的 handler 分派。惰性 import：
            # subrun 模块顶层反向依赖本模块的取消/竞速工具，顶层互相 import 会成环。
            from app.agent import subrun as _subrun
            return await _subrun.run_batch(self, ctx, cfg, args, call_id=call_id)
        # 确认策略读注册表：加一个需要确认的工具不必再回来改这里的 if 链。
        spec = _registry.spec_of(name)
        confirm_policy = spec.confirm if spec is not None else _registry.CONFIRM_NONE
        confirmed = False
        if confirm_policy == _registry.CONFIRM_WRITE:
            # 门禁挡在写入确认**之前**：不能让用户先吃一张确认卡、再告之后端其实没写。
            # 触发集由注册表 clarify_gate 钉（ADR-0097）：沙箱执行类豁免门禁但仍走确认卡，
            # 「收口前可读可算、不可落盘」。
            if _cl.enabled(cfg) and spec.clarify_gate:
                blocked = _cl.gate_block(ctx.run_state)
                if blocked:
                    return {"ok": False, "error": blocked, "blocked_by": "clarify_gate"}
            # docs/ 下的新建文档免二次确认（ADR-0033 故事 14）：用户刚在提问卡里同意写这份文档，
            # 再弹一张「确认写入」就是同一件事确认两次。两个条件都机器可判——本轮确实问过
            # （同意发生在提问卡里），且目标是 docs/ 下的**新建**文件（用户点头的范围是
            # 「新建这一份」，覆盖已有文档仍要确认）。围栏见 clarify.is_new_doc_write。
            doc_free = (_cl.is_new_doc_write(ctx.root, args.get("path"))
                        and int(ctx.run_state.get(_cl.ASKS_KEY) or 0) >= 1)
            if cfg.get("agent.write_confirm") and not doc_free:
                await self.send({"type": "confirm_request", "tool": name, "args": args})
                ok = await self.confirm(session_id, {"tool": name, "args": args})
                if not ok:
                    return self._denied(cancel, "用户拒绝该修改")
                # 批准也要置位：confirmed 是结果里 confirm 标记的唯一来源，漏了它前端就认不出
                # 「这次写入是用户点头放行的」——已答态确认卡与刷新后的留痕都会退化成普通折叠块。
                confirmed = True
        elif confirm_policy == _registry.CONFIRM_PREVIEW_RESTART:
            # 中断运行中的预览要用户点头（§5.6）。AgentRunner 仍是 confirm_request 的唯一发出方；
            # 事件多带一个 summary，前端据此把「写入确认」换成「重启预览」的人话文案。
            # 判据读的是**此刻**的库状态：确认期间状态可能已经变了，handler 侧还有一道兜底。
            try:
                target = await fetch_app(ctx)
            except Exception:
                # 预览是增量能力：读不动应用行就按「没有应用」降级（need_confirm 为 False），
                # 让 handler 自己重读兜底，绝不让一次 DB 抖动把整轮对话打成 error 终态
                logger.warning("预览确认判定读应用行失败，按无需确认处理", exc_info=True)
                target = None
            if need_confirm(ctx, target):
                summary = confirm_summary(target)
                await self.send({"type": "confirm_request", "tool": name, "args": args,
                                 "summary": summary})
                approved = await self.confirm(session_id, {"tool": name, "args": args,
                                                           "summary": summary})
                if not approved:
                    return self._denied(cancel, "用户拒绝重启预览")
                confirmed = True
        elif confirm_policy == _registry.CONFIRM_ALWAYS:
            # 恒确认，不受 agent.write_confirm 开关影响（ADR-0027）：文件写入可 git 回滚，
            # 数据库写入不可回滚。今天只有 db_write 走这条；摘要逐条列 op 与危险标记。
            summary = db_confirm_summary(args.get("statements") or [])
            await self.send({"type": "confirm_request", "tool": name, "args": args,
                             "summary": summary})
            approved = await self.confirm(session_id, {"tool": name, "args": args,
                                                       "summary": summary})
            if not approved:
                return self._denied(cancel, "用户拒绝本次数据库写入")
            confirmed = True
        try:
            result = await execute_tool(ctx, name, args, confirmed=confirmed)
        except ToolError as e:
            result = {"ok": False, "error": str(e)}
        except Exception as e:  # pragma: no cover
            result = {"ok": False, "error": f"工具执行异常: {e}"}
        # 确认留痕：批准也要在结果里留机器可读的标记。前端已答态的确认卡只读得到消息行
        # （历史里没有事件），没有这个标记就分不清「用户点头放行的写入」与普通工具调用。
        if confirmed and isinstance(result, dict):
            result = {**result, "confirm": "approved"}
        return result

class _Cancelled(Exception):
    pass

# 停止竞速的哨兵：cancel.wait() 先完成时由 _wait_or_cancel 返回它
_CANCEL = object()

async def _wait_or_cancel(task, cancel):
    """等 task 完成；cancel 先置位则返回 _CANCEL（task 由调用方取消）。

    停止不能只在「下一个流事件/工具返回后」采样：上游迟迟不吐 token、或工具跑了
    十几分钟（run_check 上限 900s），run 会一直占着 hub.running —— 侧栏角标继续转圈，
    重连补发的 status(running) 又把刚停的任务立回「运行中」。等待侧必须被唤醒。
    """
    if cancel.is_set():
        return _CANCEL
    stop = asyncio.ensure_future(cancel.wait())
    try:
        done, _ = await asyncio.wait({task, stop}, return_when=asyncio.FIRST_COMPLETED)
    except BaseException:
        # 外层（run）自己被取消/出错：先收掉子任务，别留一条继续动工作区的协程
        task.cancel()
        with contextlib.suppress(BaseException):
            await task
        raise
    finally:
        stop.cancel()
        with contextlib.suppress(BaseException):
            await stop
    if task in done:
        return task.result()
    return _CANCEL

async def _abort_stream(stream, pending):
    """停止落在等流事件时：取消在途 __anext__ 并关掉生成器（释放上游连接）。"""
    pending.cancel()
    with contextlib.suppress(BaseException):
        await pending
    aclose = getattr(stream, "aclose", None)
    if aclose is not None:
        with contextlib.suppress(BaseException):
            await aclose()
