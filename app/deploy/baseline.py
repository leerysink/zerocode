# app/deploy/baseline.py
"""导入项目的初始化 SQL 落成数据轨基线（票 006a / ADR-0081）。

两件事是刻意的，都不是省事：

1. **基线放在 `sqlchange/` 顶层（公共段），不放 `dev/` 也不放 `prod/`**——结构真相两边都得有。
   它一经应用就进 `sqlchange_history` 记账，之后 dev 每次重启都跳过（不是重放），
   prod 在首次发布时跑一次。这正是「跑一次、可篡改检测、不许改」的数据轨语义。
2. **本票不生成 `schema/schema.sql`**。把原样 SQL 塞进数据轨、同时再写一份结构真相，会让
   发布前的 scratch 校验先 fold 结构再跑基线，于是基线里那句不带 `IF NOT EXISTS` 的
   `CREATE TABLE` 撞上已存在的表——闸门红在一个根本没写错的文件上。
   没有结构真相就是 ADR-0081 里「留空并告警」的降级态；对导入应用它是**默认**而不是异常，
   要升级成结构真相得先把 DDL 与数据拆开（票 006b）。
"""
from __future__ import annotations

import datetime
import re
from pathlib import Path

from app.deploy.errors import DeployError

# 与 prod.scan_sqlchange 的命名闸同形（`[VD]\d{8}_\d{2}_<名>.sql`），
# 否则导入应用第一次发布就会红在「文件名不规范」上——那是我们自己造的红灯。
BASELINE_SUFFIX = "00_baseline"
_SQL_NAME_RE = re.compile(r"^V\d{8}_00_baseline\.sql$")


def baseline_name(today: str | None = None) -> str:
    today = today or datetime.date.today().strftime("%Y%m%d")
    if not re.fullmatch(r"\d{8}", today):
        raise DeployError(f"基线文件名的日期形态非法: {today}")
    return f"V{today}_{BASELINE_SUFFIX}.sql"


def read_choice(tree, rel: str) -> str:
    """从探针暂存树里取用户选定的那份 SQL 正文（路径必须留在树内）。"""
    tree = Path(tree)
    if not rel:
        raise DeployError("选定的初始化 SQL 路径为空")
    root = tree.resolve()
    target = (root / rel.replace("\\", "/")).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise DeployError(f"选定的初始化 SQL 越出导入包：{rel}")
    if not target.is_file():
        raise DeployError(f"选定的初始化 SQL 不存在：{rel}")
    if target.suffix.lower() != ".sql":
        raise DeployError(f"初始化 SQL 必须是 .sql 文件：{rel}")
    try:
        return target.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise DeployError(
            f"初始化 SQL 不是 UTF-8 编码，请先转码后重新导入：{rel}（{e}）") from e


def stage(app_dir, sql_text: str, *, today: str | None = None) -> str:
    """写入 `sqlchange/V<今天>_00_baseline.sql`，返回相对 `sqlchange/` 的文件名。

    行尾统一成 LF：`newline=""` 只是「不再翻译」，包里那份 CRLF 会原样留下；归一之后
    用户在工作台里编辑它不会一整篇变红，篡改校验比对的也是同一份字节。
    已存在同名文件时**不覆盖也不静默替换**：内容不同必须响——那份文件已经进了
    `sqlchange_history`，换掉它的正文就是数据轨的篡改语义。
    """
    from app.services.db_admin_service import has_executable_content

    normalized = sql_text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.strip():
        raise DeployError("选定的初始化 SQL 文件是空的")
    if not has_executable_content(normalized):
        # 只有注释/空白 = 大概率选错了文件。放过它的后果是应用建好了、库却全空，
        # 而报错点在第一次预览的迁移日志里，隔着一整个起栈流程。
        raise DeployError("选定的初始化 SQL 里没有任何可执行语句（只有注释或空白），"
                          "请确认选的是建表脚本而不是说明文档")
    d = Path(app_dir) / "sqlchange"
    d.mkdir(parents=True, exist_ok=True)
    name = baseline_name(today)
    dest = d / name
    if dest.exists():
        got = dest.read_text(encoding="utf-8", errors="replace")
        if got != normalized:
            raise DeployError(f"基线文件已存在且内容不同：sqlchange/{name}")
        return name
    dest.write_text(normalized, encoding="utf-8", newline="")
    return name
