"""Agent 工具注册表：schema、挂载范围、确认策略、handler、结果预算的唯一真值。

以前加一个工具要同时改五处：`tools.execute_tool` 的 if 链、工具模块的 handler、
`llm.py` 的 schema 与名字元组、`loop.py` 的挂载拼接、前端 `ChatMessages.vue` 的卡片名单。
现在 schema/名字/挂载/预算都从这里派生；前端拿不到后端常量，仍保留一份数组，
但 `tests/test_agent_registry.py` 会钉住两边同名同序。

设计边界与既有约定一致：
- 应用身份由服务端解析，schema 里没有 app_id/slug/url（ADR-0037/38）；
- handler 用**惰性引用**，注册表本身不 import 预览/数据库/浏览器模块，避免成环；
- `ask_user` / `clarify_done` 由会话循环处理（要拿 ask/confirm/run_state），没有 handler。
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Callable

from app.agent.result_budget import DEFAULT_POLICY, ResultPolicy

SCOPE_ALWAYS = "always"
SCOPE_APP = "app"
SCOPE_CLARIFY = "clarify"
# 问答专属执行器（ADR-0094）：不进主 run 的 build_tools 也不进子 run 名单，只由 QA 名单按名挂载
SCOPE_QA = "qa"

CONFIRM_NONE = "none"
CONFIRM_WRITE = "write"                  # 受 agent.write_confirm 控制
CONFIRM_ALWAYS = "always"                # 恒确认（不可回滚的写）
CONFIRM_PREVIEW_RESTART = "preview_restart"  # 仅当预览正在运行时确认

# read_file 的上限契约是 200KB **字节**（204800 UTF-8 字节，纯 ASCII 即 204800 字符）；
# 预算上限必须高过它，否则「能读的文件」会被预算误判成需要截断。
READ_FILE_POLICY = ResultPolicy(max_chars=230_000, max_items=200, max_str_chars=230_000)
# list_dir 一页最多 500 条，预算的条目上限必须跟得上，否则「允许翻 500 条」会被预算再砍回 200。
LIST_DIR_POLICY = ResultPolicy(max_chars=32_000, max_items=500, max_str_chars=2_000)
SEARCH_POLICY = ResultPolicy(max_chars=32_000, max_items=200, max_str_chars=2_000)
SMALL_POLICY = ResultPolicy(max_chars=8_000, max_items=100, max_str_chars=2_000)
LOG_POLICY = ResultPolicy(max_chars=20_000, max_items=300, max_str_chars=2_000)
DB_POLICY = ResultPolicy(max_chars=32_000, max_items=500, max_str_chars=8_000)
BROWSER_POLICY = ResultPolicy(max_chars=32_000, max_items=300, max_str_chars=8_000)
# 自检输出只留尾部几 KB 的报错，够模型定位 file:line，不把整段构建日志塞回上下文。
CHECK_POLICY = ResultPolicy(max_chars=16_000, max_items=200, max_str_chars=16_000)
# 委派的合并回执最多 8 条子任务回执、每条正文 12k 字符：整批一次回来，不能把主上下文淹掉。
DELEGATE_POLICY = ResultPolicy(max_chars=48_000, max_items=8, max_str_chars=12_000)
# web_fetch 的正文与链接预算（正文 12k 字符在工具里再裁一道，这里兜结构体上限）。
WEB_POLICY = ResultPolicy(max_chars=48_000, max_items=100, max_str_chars=16_000)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    schema: dict
    group: str
    scope: str = SCOPE_ALWAYS
    confirm: str = CONFIRM_NONE
    # 是否参与澄清门禁触发集（ADR-0097）：仅对 CONFIRM_WRITE 档有意义。门禁钉的是「写盘」，
    # 沙箱执行类（工作区只读、离线、产物落盘另有闸）豁免门禁但仍走写入确认卡。
    clarify_gate: bool = True
    handler_ref: tuple[str, str] | None = None
    pass_name: bool = False
    pass_confirmed: bool = False
    result_policy: ResultPolicy = DEFAULT_POLICY
    # 数据件类型声明（规格 2026-12-01 US-28）：吃哪些引用类型、产哪些；空=未声明
    input_artifacts: tuple[str, ...] = ()
    output_artifacts: tuple[str, ...] = ()


def _fn(name: str, description: str, properties: dict | None = None,
        required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties or {},
                       "required": required or []}}}


# 基础文件工具：描述保持一句话（随每次请求发送，教程在 system prompt）
_LIST_DIR = _fn("list_dir", "列出工作区内目录内容（单层，忽略隐藏文件）；result.next_offset 非空表示还有下一页", {
    "path": {"type": "string", "description": "相对工作区的目录路径，空为根目录"},
    "offset": {"type": "integer", "description": "从第几个条目开始（0 基，缺省 0）"},
    "limit": {"type": "integer", "description": "本页条目数（缺省 200，上限 500）"}})
_READ_FILE = _fn("read_file", "读取工作区内文本文件；长文件用 offset/limit 按行分段，结果恒带 total_lines 与剩余行", {
    "path": {"type": "string", "description": "相对路径"},
    "offset": {"type": "integer", "description": "起始行号（1 基，缺省 1）"},
    "limit": {"type": "integer", "description": "读取行数（缺省读到文件末；单次仍受 200KB 限制）"}}, ["path"])
_SEARCH = _fn("search", "在工作区内检索：mode=content 搜内容（字面子串、不区分大小写），mode=files 按文件名/路径 glob（如 *.vue）", {
    "mode": {"type": "string", "enum": ["content", "files"],
             "description": "content=搜内容；files=找文件"},
    "pattern": {"type": "string", "description": "content 为字面子串；files 为 glob 模式"},
    "path": {"type": "string", "description": "可选的子目录起点，缺省整个工作区"}}, ["mode", "pattern"])
_WRITE_FILE = _fn("write_file", "新建或整体覆盖工作区内文件（UTF-8）", {
    "path": {"type": "string", "description": "相对路径"},
    "content": {"type": "string", "description": "完整文件内容"}}, ["path", "content"])
_EDIT_FILE = _fn("edit_file", "对文件做精确唯一匹配替换；old_string 必须在文件中恰好出现一次", {
    "path": {"type": "string"},
    "old_string": {"type": "string"},
    "new_string": {"type": "string"}}, ["path", "old_string", "new_string"])
_DELETE_FILE = _fn(
    "delete_file",
    ("删除工作区里的一个文件（真删盘；删除前留存原文，可用 revert_change 复原）。"
     "只删文件、不递归删目录；app.json 与 deploy/ 不可删；二进制或超 200KB 的文件不留原文、不可回滚"),
    {"path": {"type": "string", "description": "要删除的文件相对路径"}}, ["path"])
_MOVE_FILE = _fn(
    "move_file",
    "重命名或移动文件（old_path → new_path）。目标已存在一律拒绝，不会覆盖；只移动文件、不移动目录",
    {"old_path": {"type": "string", "description": "原相对路径"},
     "new_path": {"type": "string", "description": "目标相对路径（不得已存在）"}},
    ["old_path", "new_path"])
_REVERT_CHANGE = _fn(
    "revert_change",
    ("回滚某路径在本会话内最近一次改动（把当时的原文写回）。"
     "磁盘当前内容与该记录不符时拒绝，避免覆盖之后的改动；撤销新建会把文件删掉"),
    {"path": {"type": "string", "description": "要回滚的文件相对路径"}}, ["path"])
# 版本线写侧（ADR-0099）：只暴露语义与提交号，命令面与 argv 一律不进模型视野。
_GIT_CHECKPOINT = _fn(
    "git_checkpoint",
    "把工作区当前状态存进版本线（动手前先存一版）。平台执行 git，你只给说明文字。",
    {"label": {"type": "string", "description": "这一版的说明（如「改登录之前」）"}})
_GIT_REVERT = _fn(
    "git_revert",
    ("把工作区回滚到指定提交（整仓或单个文件）。平台执行，生成一条新提交、不删历史；"
     "不影响数据库，prod 需重新发布才变化。提交号用 run_shell 跑只读 git 命令查。"),
    {"sha": {"type": "string", "description": "目标提交号（git log 里的短/长 sha）"},
     "path": {"type": "string", "description": "可选：只回滚这一个文件（工作区相对路径）"}},
    ["sha"])
_ASK_USER = _fn(
    "ask_user",
    ("当需求不明确、有多种实现方案或信息缺失时，向用户提一个问题；"
     "一次只问一个，得到回答并思考后再决定是否继续提问。"
     "用户明确表示不要再提问时不要调用此工具"),
    {"question": {"type": "string", "description": "要问用户的问题"},
     "options": {"type": "array", "items": {"type": "object", "properties": {
         "label": {"type": "string"},
         "description": {"type": "string", "description": "选项说明"},
         "recommended": {"type": "boolean", "description": "推荐标注"}},
         "required": ["label"]},
         "description": "可选项（可为空，空则用户自由输入）"},
     "multi_select": {"type": "boolean", "description": "是否多选"}},
    ["question"])
_TODO_WRITE = _fn(
    "todo_write", "写入/全量替换当前任务清单。多步任务开始前先建清单，每完成一步即更新状态",
    {"todos": {"type": "array", "items": {"type": "object", "properties": {
        "content": {"type": "string", "description": "任务描述"},
        "status": {"type": "string", "enum": ["pending", "in_progress", "completed"],
                   "description": "状态：待办/进行中/已完成"}},
        "required": ["content", "status"]}}}, ["todos"])
_MEMORY_WRITE = _fn(
    "memory_write",
    ("沉淀/维护当前工作区的长期记忆（下一次任务起自动注入上下文）。"
     "记：用户明确的偏好与决策、项目事实与命名约定、踩过的坑（原因+规避方式）；"
     "不记：一次性任务细节、代码/文档里本就能看出来的内容、密钥与个人信息。"
     "一条只讲一件事；已有相似记忆请改用 update 而不是重复 create；"
     "记忆归属由当前会话自动判定，不接受 workspace_id 参数。"),
    {"op": {"type": "string", "enum": ["create", "update", "delete"],
            "description": "create 新增 / update 就地改既有条目 / delete 停用既有条目"},
     "type": {"type": "string", "enum": ["preference", "decision", "fact", "pitfall"],
              "description": "记忆分类：偏好/决策/事实/踩坑（create 必填，update 可选）"},
     "content": {"type": "string", "description": "记忆正文，单条只讲一件事（create 必填，update 可选）"},
     "title": {"type": "string", "description": "可选短标题（不超过 200 字），便于检索"},
     "id": {"type": "string", "description": "update/delete 必填：create 返回的字符串 id"}},
    ["op"])

_WEB_FETCH = _fn(
    "web_fetch",
    ("读取任意公网 URL 的内容（HTML 正文/JSON/文本），返回标题、正文与页面链接；"
     "不执行脚本，需要点击/填表时改用 web_open"),
    {"url": {"type": "string", "description": "完整 http(s) 地址"}}, ["url"])
_WEB_DOWNLOAD = _fn(
    "web_download",
    ("下载任意公网直链的资源（图片/字体/压缩包等，不限类型）到工作区指定路径，流式写盘、不回正文；"
     "目标已存在则覆盖且不可回滚。先用 web_fetch 读页面拿 links，再逐个下载"),
    {"url": {"type": "string", "description": "完整 http(s) 直链"},
     "path": {"type": "string",
              "description": "相对工作区的目标文件路径，如 frontend/public/images/a.png"}},
    ["url", "path"])

_DELEGATE = _fn(
    "delegate",
    ("把互不依赖的调研/检查/验证任务一次派给多个只读子 agent 并行执行，全部落定后返回合并回执。"
     "每项任务给 title（≤40 字短名）与 brief（完整任务书：目标/范围/验收）。"
     "子 agent 看不到本会话聊天历史，背景必须写进 brief；它们只读，不能写文件、"
     "不能提问或请求确认。串行依赖、需要用户确认或写盘的活不要委派，自己按顺序做。"
     "一次最多 5 条（账户可配），超限请拆成多批；失败会逐个计入回执，不影响其余任务。"),
    {"tasks": {"type": "array", "items": {"type": "object", "properties": {
        "title": {"type": "string", "description": "任务短名（不超过 40 字），显示在委派卡上"},
        "brief": {"type": "string",
                  "description": "完整任务书：目标、范围、验收口径；建议不超过 500 字"}},
        "required": ["title", "brief"]},
        "description": "要并行执行的子任务列表（1..N，默认上限 5）"}},
    ["tasks"])

_CLARIFY_DONE = _fn(
    "clarify_done",
    ("声明需求澄清已收口、可以开工。本轮第一次写文件前必须调用它，否则写入会被门禁挡回。"
     "understanding 必填：一句话说清你最终理解的需求，它会原样展示给用户；"
     "basis=clarified 表示已通过 ask_user 与用户对齐，"
     "basis=already_clear 表示用户消息本身已把目标、范围与约束说清、无需提问"),
    {"understanding": {"type": "string", "description": "你对本次需求的理解，展示给用户"},
     "basis": {"type": "string", "enum": ["clarified", "already_clear"],
               "description": "收口依据，缺省 clarified"},
     "assumptions": {"type": "array", "items": {"type": "string"},
                     "description": "采用的假设（停止追问但仍有未确认点时给出）"}},
    ["understanding"])

_PREVIEW_STATUS = _fn("preview_status", "查看当前应用 dev 预览的状态与可用性（只读）")
_PREVIEW_LOGS = _fn("preview_logs", "读取当前应用 dev 预览的最近日志（平台步骤行 + 容器输出，只读）", {
    "tail": {"type": "integer", "description": "最近多少行，默认 80，最大 300"}})
_PREVIEW_RESTART = _fn(
    "preview_restart",
    ("启动或重启当前应用的 dev 预览，等待就绪后返回最终状态与日志。"
     "改了依赖清单/配置、或预览未运行时使用；纯代码改动通常会自动热更新，"
     "先看 preview_status/preview_logs"),
    {"wait_seconds": {"type": "integer",
                      "description": "最多等待多少秒，默认 240；超时返回 starting，预览仍在后台继续"}})

_DB_QUERY = _fn(
    "db_query", "对当前应用的库执行一条只读 SELECT 查询并返回结果表（dev/prod 均只读）",
    {"sql": {"type": "string", "description": "单条 SELECT 语句"},
     "env": {"type": "string", "enum": ["dev", "prod"], "description": "查哪套库，默认 dev"},
     "expect": {"type": "object", "properties": {
         "type": {"type": "string", "enum": ["count", "scalar", "rows"],
                  "description": "断言档：行数/单值/全行比对"},
         "value": {"description": "期望值：count=整数，scalar=单值，rows=行对象数组"}},
         "required": ["type"],
         "description": "可选机器断言；给出后由工具判定 passed，不给则模型自己看结果"}},
    ["sql"])
_DB_WRITE = _fn(
    "db_write",
    ("对当前应用的 dev 库执行写入 SQL（灌测试数据/修数据），需用户确认后执行；"
     "同一连接按序串行、遇错即停，已成功的不回滚。prod 库不可写"),
    {"statements": {"type": "array", "items": {"type": "string"},
                    "description": "按执行顺序的 SQL 语句（INSERT/UPDATE/DELETE/表级 DDL）"}},
    ["statements"])
_DIAG_PREFLIGHT = _fn(
    "release_preflight",
    "发布前只读体检：列出阻断项与发布时会自动补齐的可自修项（不写盘、不构建、不起容器）")
_DIAG_DB_SCHEMA = _fn(
    "db_schema", "查看当前应用库结构（只读）：不带 table 回表清单，带 table 回该表列/主键/索引",
    {"env": {"type": "string", "enum": ["dev", "prod"], "description": "看哪套库，默认 dev"},
     "table": {"type": "string", "description": "可选；给出则回该表详情"}})
_DIAG_SQLCHANGE = _fn(
    "sqlchange_status",
    "查看数据轨各环境已执行/未执行的迁移文件（只读，dev 与 prod 各自列出 pending 与 failed）")
_RUN_CHECK = _fn(
    "run_check",
    "在一次性容器里跑平台写死的自检项（只报告，不阻断发布）："
    "frontend_typecheck 前端类型/编译检查；backend_compile 后端编译；"
    "backend_test 跑工程自己的后端测试（会先重放迁移，测的是真实库上的行为）；"
    "frontend_test 跑工程自己的前端用例（vitest，不连库）。不能传命令或参数",
    {"preset": {"type": "string", "enum": ["frontend_typecheck", "backend_compile",
                                           "backend_test", "frontend_test"],
                "description": "检查项（平台写死的白名单，见 ADR-0046）"}},
    ["preset"])

_PREVIEW_PAGE = _fn(
    "preview_page",
    ("用无头浏览器打开当前应用 dev 预览页，返回标题、可见文本、控制台错误、"
     "失败请求、截图与视觉诊断（只读）；默认以模板 admin 身份打开，"
     "结果里的 identity 标注本次身份"),
    {"path": {"type": "string",
              "description": "同源相对路径，默认 /；只能以 / 开头，不能是绝对 URL"},
     "device": {"type": "string",
                "description": ("视口设备名（Playwright 设备名，如 iPhone 14）：验证 /h5/ "
                                "移动端页面时用；不传为桌面 1280×800")}})

# open 与 step 共用同一个 expect 形状（抄第二份会让某一侧加档时另一侧静默漂移）
BROWSER_EXPECT_SCHEMA = {"type": "object", "properties": {
    "type": {"type": "string", "enum": ["text_contains", "element_visible",
                                        "url_matches", "no_new_console_error"]},
    "value": {"type": "string"}}, "required": ["type"],
    "description": ("可选机器断言：给了就由工具轮询等到满足或超时（open 等首屏文案、step 等这一步的"
                    "结果），不给则只等一个短窗口，可能读到中间态")}

_BROWSER_OPEN = _fn(
    "browser_open",
    ("在当前应用 dev 预览开一个可交互浏览器会话，返回标题、可见文本与"
     "可交互元素清单（ref 只在最近一次返回内有效）；expect 给了就等首屏满足再返回"),
    {"path": {"type": "string", "description": "同源相对路径，默认 /"},
     "device": {"type": "string",
                "description": ("视口设备名（Playwright 设备名，如 iPhone 14）：走查 /h5/ "
                                "移动端页面时用；不传为桌面 1280×800")},
     "expect": BROWSER_EXPECT_SCHEMA,
     "screenshot": {"type": "boolean",
                    "description": "是否附首屏截图，默认 false；expect 未通过时自动附一张"}})
_BROWSER_STEP = _fn(
    "browser_step", "对当前浏览器会话执行一个动作并返回新状态；expect 给了就由工具判定",
    {"action": {"type": "string", "enum": ["click", "fill", "press", "select",
                                          "scroll_into_view", "navigate"]},
     "target": {"type": "string", "description": "上一次清单里的 ref；navigate 时填同源相对路径"},
     "value": {"type": "string", "description": "fill 的文本 / press 的键名 / select 的选项值"},
     "expect": BROWSER_EXPECT_SCHEMA,
     "screenshot": {"type": "boolean", "description": "是否附截图，默认 false"}},
    ["action", "target"])
_BROWSER_CLOSE = _fn("browser_close", "关闭当前浏览器会话，返回本次路径走查的收口报告")

# 公网走查三件套（2026-11-18 联网能力）：与 browser_* 同一套会话引擎，差别只在目标是任意
# 公网站点、navigate 要完整地址、不注入应用登录态；身份与地址由模型显式给出。
_WEB_OPEN = _fn(
    "web_open",
    ("在任意公网站点开一个可交互浏览器会话，返回标题、可见文本与可交互元素清单"
     "（ref 只在最近一次返回内有效）；expect 给了就等首屏满足再返回"),
    {"url": {"type": "string", "description": "完整 http(s) 地址"},
     "device": {"type": "string",
                "description": "视口设备名（Playwright 设备名，如 iPhone 14）；不传为桌面 1280×800"},
     "expect": BROWSER_EXPECT_SCHEMA,
     "screenshot": {"type": "boolean",
                    "description": "是否附首屏截图，默认 false；expect 未通过时自动附一张"}},
    ["url"])
_WEB_STEP = _fn(
    "web_step",
    ("对当前公网浏览器会话执行一个动作并返回新状态；navigate 的 target 填完整 http(s) 地址；"
     "expect 给了就由工具判定"),
    {"action": {"type": "string", "enum": ["click", "fill", "press", "select",
                                          "scroll_into_view", "navigate"]},
     "target": {"type": "string",
                "description": "上一次清单里的 ref；navigate 时填完整 http(s) 地址"},
     "value": {"type": "string", "description": "fill 的文本 / press 的键名 / select 的选项值"},
     "expect": BROWSER_EXPECT_SCHEMA,
     "screenshot": {"type": "boolean", "description": "是否附截图，默认 false"}},
    ["action", "target"])
_WEB_CLOSE = _fn("web_close", "关闭当前公网浏览器会话，返回本次走查的收口报告")

INPUTS_MAX_ITEMS = 10
INPUTS_PATH_MAX_CHARS = 256

_INPUTS_SCHEMA = {"type": "array", "maxItems": INPUTS_MAX_ITEMS,
                  "items": {"type": "object",
                            "properties": {"ref": {"type": "string"},
                                           "path": {"type": "string",
                                                    "maxLength": INPUTS_PATH_MAX_CHARS}},
                            "required": ["ref"]},
                  "description": "输入件（≤10 条）：本会话数据引用——截图 shot:<文件名>、"
                                 "聊天附件 upload:<附件ID>（图片附件与文件附件都可；"
                                 "文件附件平台不代解析，物化后自行读），"
                                 "平台在容器启动前物化到 /scratch/inputs/；path 为可选相对目标名"}

_RUN_PYTHON = _fn(
    "run_python",
    "在隔离一次性容器里执行 Python 脚本（工作区只读、写只进 scratch、离线无网络、无库凭据）；"
    "回退出码与输出，文本产物经 write_file 落盘。两种模式二选一：code 跑自由代码；"
    "skill_dir+script（+argv）跑技能母本里的 .py 脚本（技能目录只读挂进容器）。改完跑一次不反复跑",
    {"code": {"type": "string",
              "description": "要执行的 Python 源码（自由代码模式，与 skill_dir/script 互斥）"},
     "skill_dir": {"type": "string",
                   "description": "技能脚本模式：<available_skills> 索引给的技能目录绝对路径"},
     "script": {"type": "string",
                "description": "技能目录内相对路径的 .py 脚本（如 scripts/run.py），与 skill_dir 成对"},
     "argv": {"type": "array", "items": {"type": "string"},
              "description": "传给脚本的命令行参数（≤32 个、单个 ≤2000 字符），可选"},
     "inputs": _INPUTS_SCHEMA},
    [])

_RUN_SHELL = _fn(
    "run_shell",
    "在隔离一次性容器里执行终端命令（与 run_python 同一沙箱：工作区只读、写只进 scratch、"
    "离线无网络、无库凭据）；经 sh -c 跑，管道与重定向可用。可用命令以镜像内已装的为限，"
    "运行期不支持 apt（系统包由平台预装）。回退出码与输出，文本产物经 write_file 落盘",
    {"command": {"type": "string",
                 "description": "要执行的命令行（经 sh -c，支持管道与重定向）"},
     "inputs": _INPUTS_SCHEMA},
    ["command"])

_QA_INPUTS_SCHEMA = {"type": "array", "maxItems": INPUTS_MAX_ITEMS,
                     "items": {"type": "object",
                               "properties": {"ref": {"type": "string"},
                                              "path": {"type": "string",
                                                       "maxLength": INPUTS_PATH_MAX_CHARS}},
                               "required": ["ref"]},
                     "description": "输入件（≤10 条）：本会话数据引用——聊天附件 upload:<附件ID>；"
                                    "平台在容器启动前物化到 /scratch/inputs/；path 为可选相对目标名"}

_QA_RUN_PYTHON = _fn(
    "qa_run_python",
    ("在离线一次性沙箱里执行 Python 脚本，用于解析群附件、统计/对账/核对等只读加工"
     "（无网络、不能 pip install；工作区只读挂载、写只进 /scratch，产物不写回工作区；"
     "单次 60s、每轮最多 5 次）。预装 openpyxl（xlsx）、pandas、numpy、python-docx（docx）、"
     "python-pptx（pptx）；老 .doc/.xls 旧格式不支持，遇到如实说明。群附件用 inputs 的 "
     "upload:<附件ID> 物化到 /scratch/inputs/ 再解析；脚本异常看 output 里的 traceback 自己修"),
    {"code": {"type": "string", "description": "要执行的 Python 源码"},
     "inputs": _QA_INPUTS_SCHEMA},
    ["code"])

_IMPORT_ARTIFACT = _fn(
    "import_artifact",
    "把本次 run_python/run_shell 生成的产物（含 docx/xlsx/pptx 等二进制）落进工作区，"
    "落盘后用户可在文件树看到并下载。name 只能填本次产物清单里的相对名，不接受绝对路径或内容直传；"
    "二进制未存原文、不可回滚。文本产物仍优先用 write_file",
    {"name": {"type": "string",
              "description": "本次执行 artifacts 清单里的相对名（如 报告.docx）"},
     "path": {"type": "string", "description": "工作区内的目标相对路径（如 out/报告.docx）"}},
    ["name", "path"])


SPECS: tuple[ToolSpec, ...] = (
    ToolSpec("list_dir", _LIST_DIR, "fs", handler_ref=("app.agent.tools", "_handle_list_dir"),
             result_policy=LIST_DIR_POLICY),
    ToolSpec("read_file", _READ_FILE, "fs", handler_ref=("app.agent.tools", "_handle_read_file"),
             result_policy=READ_FILE_POLICY),
    ToolSpec("search", _SEARCH, "fs", handler_ref=("app.agent.tools", "_handle_search"),
             result_policy=SEARCH_POLICY),
    ToolSpec("write_file", _WRITE_FILE, "fs", confirm=CONFIRM_WRITE,
             handler_ref=("app.agent.tools", "_handle_write_file"), result_policy=SMALL_POLICY),
    ToolSpec("edit_file", _EDIT_FILE, "fs", confirm=CONFIRM_WRITE,
             handler_ref=("app.agent.tools", "_handle_edit_file"), result_policy=SMALL_POLICY),
    # Week 4 写面：与 write/edit 同走写入确认（文件写入可回滚，但仍要先让用户看见改什么）。
    ToolSpec("delete_file", _DELETE_FILE, "fs", confirm=CONFIRM_WRITE,
             handler_ref=("app.agent.tools", "_handle_delete_file"), result_policy=SMALL_POLICY),
    ToolSpec("move_file", _MOVE_FILE, "fs", confirm=CONFIRM_WRITE,
             handler_ref=("app.agent.tools", "_handle_move_file"), result_policy=SMALL_POLICY),
    ToolSpec("revert_change", _REVERT_CHANGE, "fs", confirm=CONFIRM_WRITE,
             handler_ref=("app.agent.tools", "_handle_revert_change"), result_policy=SMALL_POLICY),
    # 沙箱产物导入（ADR-0066 决策 7）：写语义，与 write_file 同列同档，套同一套落盘围栏。
    ToolSpec("import_artifact", _IMPORT_ARTIFACT, "fs", scope=SCOPE_ALWAYS, confirm=CONFIRM_WRITE,
             handler_ref=("app.agent.python_tools", "import_artifact_tool"),
             pass_confirmed=True, result_policy=CHECK_POLICY,
             input_artifacts=("artifact",)),
    ToolSpec("ask_user", _ASK_USER, "chat"),
    ToolSpec("todo_write", _TODO_WRITE, "chat",
             handler_ref=("app.agent.tools", "_handle_todo_write"), result_policy=SMALL_POLICY),
    ToolSpec("memory_write", _MEMORY_WRITE, "memory",
             handler_ref=("app.agent.tools", "_handle_memory_write"), result_policy=SMALL_POLICY),
    # 联网（ADR-0053）：基础面恒挂载——非应用工作区也该能读公开网页；web_* 会话工具共用
    # browser sidecar，但目标是任意公网站点，不依赖应用身份。
    ToolSpec("web_fetch", _WEB_FETCH, "web",
             handler_ref=("app.agent.web_tools", "run_web_tool"),
             pass_name=True, result_policy=WEB_POLICY),
    # 资源下载（ADR-0054）：与 web_fetch 同组同守卫，差别是字节落盘；确认沿 write_file 档。
    ToolSpec("web_download", _WEB_DOWNLOAD, "web", confirm=CONFIRM_WRITE,
             handler_ref=("app.agent.web_tools", "run_web_download"),
             pass_confirmed=True, result_policy=SMALL_POLICY),
    ToolSpec("web_open", _WEB_OPEN, "web_session",
             handler_ref=("app.agent.browser_session_tools", "run_browser_session_tool"),
             pass_name=True, result_policy=BROWSER_POLICY),
    ToolSpec("web_step", _WEB_STEP, "web_session",
             handler_ref=("app.agent.browser_session_tools", "run_browser_session_tool"),
             pass_name=True, result_policy=BROWSER_POLICY),
    ToolSpec("web_close", _WEB_CLOSE, "web_session",
             handler_ref=("app.agent.browser_session_tools", "run_browser_session_tool"),
             pass_name=True, result_policy=BROWSER_POLICY),
    # 子 run 委派（ADR-0052）：与 ask_user 同列，由会话循环特殊处理（要拿 runner 侧装配），
    # 不走 execute_tool 的 handler 分派；合并回执由执行器显式套 apply_budget。
    ToolSpec("delegate", _DELEGATE, "chat", result_policy=DELEGATE_POLICY),
    # Python 沙箱（ADR-0056）：红线改写后的第二个执行载体。基础面恒挂载（不依赖应用身份）；
    # 确认沿 write_file 档；不收录子 run 只读白名单（执行能力，非只读语义）。
    # 澄清门禁豁免（ADR-0097）：工作区只读 + 离线，产物落盘走 import_artifact 仍被门禁拦，
    # 收口前放行「读附件/分析」不构成写盘；确认卡保留。
    ToolSpec("run_python", _RUN_PYTHON, "python", scope=SCOPE_ALWAYS, confirm=CONFIRM_WRITE,
             clarify_gate=False,
             handler_ref=("app.agent.python_tools", "run_python_tool"),
             pass_confirmed=True, result_policy=CHECK_POLICY,
             input_artifacts=("shot", "upload"), output_artifacts=("artifact",)),
    # 沙箱命令面（ADR-0066）：与 run_python 同镜像同围栏，接任意命令行。组 id 沿用 python
    # 不改名——改组 id 会牵动前端分组与 llm 名单的同名同序钉法。门禁豁免同 run_python（ADR-0097）。
    ToolSpec("run_shell", _RUN_SHELL, "python", scope=SCOPE_ALWAYS, confirm=CONFIRM_WRITE,
             clarify_gate=False,
             handler_ref=("app.agent.python_tools", "run_shell_tool"),
             pass_confirmed=True, result_policy=CHECK_POLICY,
             input_artifacts=("shot", "upload"), output_artifacts=("artifact",)),
    # 问答离线执行器（ADR-0094）：只读问答 run 专用（scope=qa 不进主 run build_tools），
    # 无 confirm、独立 group 不扰动主 run 的 python 分组钉法。
    ToolSpec("qa_run_python", _QA_RUN_PYTHON, "qa", scope=SCOPE_QA,
             handler_ref=("app.agent.python_tools", "qa_run_python_tool"),
             result_policy=CHECK_POLICY, input_artifacts=("upload",)),
    ToolSpec("clarify_done", _CLARIFY_DONE, "clarify", scope=SCOPE_CLARIFY),
    ToolSpec("preview_status", _PREVIEW_STATUS, "preview", scope=SCOPE_APP,
             handler_ref=("app.agent.preview_tools", "run_preview_tool"),
             pass_name=True, pass_confirmed=True),
    ToolSpec("preview_logs", _PREVIEW_LOGS, "preview", scope=SCOPE_APP,
             handler_ref=("app.agent.preview_tools", "run_preview_tool"),
             pass_name=True, pass_confirmed=True, result_policy=LOG_POLICY),
    ToolSpec("preview_restart", _PREVIEW_RESTART, "preview", scope=SCOPE_APP,
             confirm=CONFIRM_PREVIEW_RESTART,
             handler_ref=("app.agent.preview_tools", "run_preview_tool"),
             pass_name=True, pass_confirmed=True),
    ToolSpec("db_query", _DB_QUERY, "db", scope=SCOPE_APP,
             handler_ref=("app.agent.db_tools", "run_db_tool"),
             pass_name=True, pass_confirmed=True, result_policy=DB_POLICY),
    ToolSpec("db_write", _DB_WRITE, "db", scope=SCOPE_APP, confirm=CONFIRM_ALWAYS,
             handler_ref=("app.agent.db_tools", "run_db_tool"),
             pass_name=True, pass_confirmed=True, result_policy=DB_POLICY),
    ToolSpec("preview_page", _PREVIEW_PAGE, "browser", scope=SCOPE_APP,
             handler_ref=("app.agent.browser_tools", "run_browser_tool"),
             pass_name=True, result_policy=BROWSER_POLICY),
    ToolSpec("browser_open", _BROWSER_OPEN, "browser_session", scope=SCOPE_APP,
             handler_ref=("app.agent.browser_session_tools", "run_browser_session_tool"),
             pass_name=True, result_policy=BROWSER_POLICY),
    ToolSpec("browser_step", _BROWSER_STEP, "browser_session", scope=SCOPE_APP,
             handler_ref=("app.agent.browser_session_tools", "run_browser_session_tool"),
             pass_name=True, result_policy=BROWSER_POLICY),
    ToolSpec("browser_close", _BROWSER_CLOSE, "browser_session", scope=SCOPE_APP,
             handler_ref=("app.agent.browser_session_tools", "run_browser_session_tool"),
             pass_name=True, result_policy=BROWSER_POLICY),
    # 只读诊断（Week 2）：判据复用 prod.preflight_checks / db_admin_service / sqlrun，不另起一套。
    ToolSpec("release_preflight", _DIAG_PREFLIGHT, "diag", scope=SCOPE_APP,
             handler_ref=("app.agent.diag_tools", "run_diag_tool"),
             pass_name=True, result_policy=SMALL_POLICY),
    ToolSpec("db_schema", _DIAG_DB_SCHEMA, "diag", scope=SCOPE_APP,
             handler_ref=("app.agent.diag_tools", "run_diag_tool"),
             pass_name=True, result_policy=DB_POLICY),
    ToolSpec("sqlchange_status", _DIAG_SQLCHANGE, "diag", scope=SCOPE_APP,
             handler_ref=("app.agent.diag_tools", "run_diag_tool"),
             pass_name=True, result_policy=DB_POLICY),
    # 预设自检（Week 3，ADR-0046）：工具面无通用命令执行能力，只允许平台写死的 preset。
    ToolSpec("run_check", _RUN_CHECK, "check", scope=SCOPE_APP,
             handler_ref=("app.agent.check_tools", "run_check_tool"),
             pass_name=True, result_policy=CHECK_POLICY),
    # 版本线写侧（ADR-0099）：语义化工具、与写盘面同确认档；只挂应用工作区，
    # 不进子 run 白名单与 IM 问答名单——那两条通道没有确认交互，群成员消息属不可信输入（ADR-0091）。
    ToolSpec("git_checkpoint", _GIT_CHECKPOINT, "git", scope=SCOPE_APP, confirm=CONFIRM_WRITE,
             handler_ref=("app.agent.git_tools", "git_checkpoint_tool"),
             result_policy=SMALL_POLICY),
    ToolSpec("git_revert", _GIT_REVERT, "git", scope=SCOPE_APP, confirm=CONFIRM_WRITE,
             handler_ref=("app.agent.git_tools", "git_revert_tool"),
             result_policy=SMALL_POLICY),
)

SPEC_BY_NAME: dict[str, ToolSpec] = {spec.name: spec for spec in SPECS}


def spec_of(name: str) -> ToolSpec | None:
    return SPEC_BY_NAME.get(name)


def schemas(group: str | None = None, scope: str | None = None) -> list[dict]:
    """按分组/挂载范围筛 schema；两个维度互不干扰（group 是功能簇，scope 是挂载条件）。"""
    return [spec.schema for spec in SPECS
            if (group is None or spec.group == group)
            and (scope is None or spec.scope == scope)]


def names(group: str) -> tuple[str, ...]:
    return tuple(spec.name for spec in SPECS if spec.group == group)


def tool_names(schemas: list[dict]) -> frozenset[str]:
    """从本轮实际挂载的 schema 清单派生名字集合——分派硬闸与发给模型的 schema 同源。

    判据直接读 build_*_tools 的产出而非另抄一份名单：将来挂载条件怎么改，闸门都跟着走，
    不会出现「schema 没给但调得动」或「给了却被闸拦」的叉开。
    """
    return frozenset(t["function"]["name"] for t in schemas)


def build_tools(*, app: bool = False, clarify: bool = False) -> list[dict]:
    """按 基础 → 应用 → 澄清 的固定顺序拼接本轮挂载的工具（既有测试钉住这个顺序）。"""
    active = [SCOPE_ALWAYS]
    if app:
        active.append(SCOPE_APP)
    if clarify:
        active.append(SCOPE_CLARIFY)
    return [spec.schema for scope in active for spec in SPECS if spec.scope == scope]


# 子 run 只读白名单（ADR-0052）：按 SPECS 既有顺序过滤挂载。禁：写盘五件、ask_user、
# clarify_done、todo_write、memory_write、db_write、preview_restart/preview_logs、
# browser_* 走查，以及 delegate 自身（禁递归——树深恒 1 由工具面保证，不靠提示词）。
SUBRUN_TOOL_NAMES = ("list_dir", "read_file", "search", "web_fetch", "preview_status",
                     "db_query", "preview_page", "release_preflight", "db_schema")


def build_subrun_tools(*, app: bool = False) -> list[dict]:
    """子 run 的挂载清单：白名单 ∩ 与主 run 相同的 app 判据。

    非应用工作区只剩 fs 三件套（应用级四项与主 run 同生同灭）；顺序沿用 SPECS。
    """
    return [spec.schema for spec in SPECS
            if spec.name in SUBRUN_TOOL_NAMES and (spec.scope != SCOPE_APP or app)]


# 问答只读名单（ADR-0094）：与 SUBRUN_TOOL_NAMES 分开——问答扩名单不连带 delegate 子 run。
# 挂载、分派门禁与提示词共用这一份；qa_run_python 独立 scope=qa，不进主 run build_tools。
QA_TOOL_NAMES = ("list_dir", "read_file", "search", "web_fetch", "qa_run_python",
                 "preview_status", "preview_logs", "db_query", "preview_page",
                 "release_preflight", "db_schema")


def build_qa_tools(*, app: bool = False) -> list[dict]:
    """只读问答 run 的挂载清单：QA_TOOL_NAMES ∩ app 判据（应用级工具同生同灭）；顺序沿用 SPECS。"""
    return [spec.schema for spec in SPECS
            if spec.name in QA_TOOL_NAMES and (spec.scope != SCOPE_APP or app)]


def resolve_handler(spec: ToolSpec) -> Callable | None:
    """把惰性引用解析成 `(ctx, args, *, confirmed=False)` 形状的协程函数。

    handler 在**每次调用时**才 import 对应模块：注册表被 `llm.py` 导入，而
    preview/db/browser 模块又反过来 import `llm.py`，顶层 import 会成环。
    刻意不缓存 handler：缓存会在模块属性被替换（测试 monkeypatch、热更新）后继续调用旧函数。
    """
    if spec.handler_ref is None:
        return None
    module_name, fn_name = spec.handler_ref
    fn = getattr(importlib.import_module(module_name), fn_name)

    async def _handler(ctx, args, *, confirmed: bool = False):
        if spec.pass_name and spec.pass_confirmed:
            return await fn(ctx, spec.name, args, confirmed=confirmed)
        if spec.pass_name:
            return await fn(ctx, spec.name, args)
        if spec.pass_confirmed:
            return await fn(ctx, args, confirmed=confirmed)
        return await fn(ctx, args)

    return _handler
