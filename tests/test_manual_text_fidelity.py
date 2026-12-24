"""手册字面量对账守卫（S3 接缝）。

纯静态文本比对，不联网、不碰数据库——分册重写最容易出「手册里写了界面上不存在的工具/按钮」，
这一条把手册里的字面量钉回源码。

两类字面量：
1. 反引号里的 snake_case 标识符：只能是 `app/agent/registry.py` 里 `ToolSpec(...)` 声明过的
   Agent 工具名、`app/agent/check_tools.py` 的 `PRESETS` 档位名，或本文件 `NON_TOOL_LITERALS`
   显式登记的普通字面量（每条写理由）。
2. `### 控件清单` 表第一列里反引号包住的控件文案：必须在 `frontend/src` 的
   `.vue / .js / .ts` 或 `app/agent/prompts.py`、`app/agent/registry.py` 里作为字面量出现过。

不做双向断言：源码里有而手册没写的控件不红——手册只承诺覆盖用户可感知面。
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OVERVIEW = REPO / "docs" / "user-manual.md"
MANUAL_DIR = REPO / "docs" / "manual"
REGISTRY = REPO / "app" / "agent" / "registry.py"
CHECK_TOOLS = REPO / "app" / "agent" / "check_tools.py"
PROMPTS = REPO / "app" / "agent" / "prompts.py"
IM_SERVICE = REPO / "app" / "im" / "service.py"
FRONTEND_SRC = REPO / "frontend" / "src"

_TOOL_DECL = re.compile(r'ToolSpec\("([A-Za-z0-9_]+)"')
_PRESET_DECL = re.compile(r"PRESETS\s*=\s*\(([^)]*)\)")
_FENCE_BLOCK = re.compile(r"```.*?```", re.DOTALL)
_INLINE = re.compile(r"`([^`\n]+)`")
_SNAKE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$")
_CONTROL_HEADING = re.compile(r"^### 控件清单\s*$", re.MULTILINE)
_NEXT_HEADING = re.compile(r"^#{2,3} ", re.MULTILINE)
_WAIVED_MARKERS = ("待拍", "示意图")

# 手册里合法出现、但不是 Agent 工具名的 snake_case 反引号字面量。
# 新增条目要写理由——这是白名单，不是垃圾桶。
NON_TOOL_LITERALS = {
    "clarify_gate": "工具注册表字段名（澄清门禁触发集声明）",
    "confirm_request": "挂起的渠道确认请求记录名（非工具名）",
    "extra_hosts": "docker compose 配置键名",
    "file_change": "变更记录表/记录类型名（非工具名）",
    "git_checkpoint": "ADR-0099 规划的写侧工具名，代码未落地；落地后应移出本白名单由 registry 兜住",
    "git_revert": "ADR-0099 规划的写侧工具名，代码未落地；落地后应移出本白名单由 registry 兜住",
    "information_schema": "MySQL 系统库名",
    "invite_code": "登记字段/配置键名",
    "node_modules": "目录名",
    "sqlchange_history": "平台侧迁移台账表名",
    "sys_menu": "表名",
}


def _manual_docs() -> list[Path]:
    return [OVERVIEW, *sorted(MANUAL_DIR.glob("*.md"))]


def _manual_text() -> str:
    return "\n".join(doc.read_text(encoding="utf-8") for doc in _manual_docs())


def _tool_names() -> set[str]:
    return set(_TOOL_DECL.findall(REGISTRY.read_text(encoding="utf-8")))


def _preset_names() -> set[str]:
    match = _PRESET_DECL.search(CHECK_TOOLS.read_text(encoding="utf-8"))
    if not match:
        return set()
    return set(re.findall(r'"([a-z_]+)"', match.group(1)))


def _source_corpus() -> str:
    parts = [
        PROMPTS.read_text(encoding="utf-8"),
        REGISTRY.read_text(encoding="utf-8"),
        IM_SERVICE.read_text(encoding="utf-8"),
    ]
    if FRONTEND_SRC.exists():
        for pattern in ("**/*.vue", "**/*.js", "**/*.ts"):
            for path in sorted(FRONTEND_SRC.glob(pattern)):
                parts.append(path.read_text(encoding="utf-8"))
    return "\n".join(parts)


def _control_table_labels() -> list[tuple[str, str]]:
    """(文档名, 第一列反引号字面量)：遍历每个 `### 控件清单` 块里的表格数据行。"""
    labels: list[tuple[str, str]] = []
    for doc in _manual_docs():
        text = doc.read_text(encoding="utf-8")
        for heading in _CONTROL_HEADING.finditer(text):
            rest = text[heading.end() :]
            nxt = _NEXT_HEADING.search(rest)
            block = rest[: nxt.start()] if nxt else rest
            for row in block.splitlines():
                row = row.strip()
                if not row.startswith("|") or not row.endswith("|"):
                    continue
                first_cell = row[1:-1].split("|", 1)[0].strip()
                if not first_cell or first_cell == "控件" or set(first_cell) <= set("-: "):
                    continue
                if any(marker in row for marker in _WAIVED_MARKERS):
                    continue
                for token in _INLINE.findall(first_cell):
                    labels.append((doc.name, token))
    return labels


def test_backticked_snake_tokens_are_known_tools_or_presets():
    text = _FENCE_BLOCK.sub("", _manual_text())
    candidates = {token for token in _INLINE.findall(text) if _SNAKE.match(token)}
    known = _tool_names() | _preset_names() | set(NON_TOOL_LITERALS)
    unknown = sorted(candidates - known)
    assert not unknown, (
        f"手册里出现未登记的字面量（不是 registry 里的工具名、也不是 check_tools 的 preset）：{unknown}；"
        "要么是工具名写错了，要么把它加进 NON_TOOL_LITERALS 并写理由"
    )


def test_control_table_labels_exist_in_source():
    corpus = _source_corpus()
    missing = [
        f"{doc_name}: `{token}`"
        for doc_name, token in _control_table_labels()
        if token not in corpus and token not in NON_TOOL_LITERALS
    ]
    assert not missing, (
        "这些控件清单里的文案在 frontend/src、prompts.py 或 registry.py 里都查不到，"
        f"像是写了界面上不存在的东西：{missing}"
    )


def test_control_tables_are_not_empty():
    """每册的 `### 控件清单` 至少有一行数据——表头不算，整表被豁免也不算。"""
    empty_docs = []
    for doc in _manual_docs():
        text = doc.read_text(encoding="utf-8")
        for heading in _CONTROL_HEADING.finditer(text):
            rest = text[heading.end() :]
            nxt = _NEXT_HEADING.search(rest)
            block = rest[: nxt.start()] if nxt else rest
            rows = [
                row.strip()
                for row in block.splitlines()
                if row.strip().startswith("|") and not set(row.strip()) <= set("|-: ")
                and "控件" not in row.replace("|", " ").split()
            ]
            if not rows:
                empty_docs.append(doc.name)
    assert not empty_docs, f"这些册存在空的控件清单表：{empty_docs}"
