"""@文件指定：解析消息中的 @路径 标记并展开为注入文本（spec §4.3、规格 2026-12-28-mention-expansion-safety）。

只注入一次：展开结果 = 原文 + 展开块，写入 message.context_content（旁路列）——原文永不因引用被
替换或丢弃；UI 与历史原文不受影响；历史组装读 COALESCE(context_content, content)。带引号 @"p"
恒认定为引用（解析失败仍占位）；无引号 @p 仅当路径在工作区真实存在（文件或目录）时才认定，
否则当普通文本、不阻断发送。
"""
import re
from pathlib import Path
from app.agent.tools import BINARY_EXTS, resolve_in_workspace

MENTION_MAX_BYTES = 20 * 1024
MENTION_DIR_MAX_ENTRIES = 200
MENTION_RE = re.compile(r'@"([^"\n]+)"|@([^\s@，。；、）】]+)')
# 无引号候选的尾随标点：句尾/括号里先剥掉再探存在性；带引号路径原样不清理
TRAIL_PUNCT = "，。；、）】」』》,.;:!?'\")]}>"


def _dir_listing(d: Path) -> str:
    """目录条目的注入文本：只列一级条目（目录带尾 /），封顶防超长撑爆上下文。"""
    try:
        entries = sorted(d.iterdir(), key=lambda x: (x.is_file(), x.name.lower()))
    except (PermissionError, OSError):
        return "（目录不可读）"
    total = len(entries)
    lines = [child.name + ("/" if child.is_dir() else "")
             for child in entries[:MENTION_DIR_MAX_ENTRIES]]
    if total > MENTION_DIR_MAX_ENTRIES:
        lines.append(f"…（共 {total} 项，仅列前 {MENTION_DIR_MAX_ENTRIES} 项）")
    if not lines:
        lines.append("（空目录）")
    return "\n".join(lines)


def _mention_candidates(text: str) -> list[tuple[str, bool]]:
    """语法候选 (path, quoted)，保序去重；无引号形式先剥尾标点。不做存在性判断。

    @ 前是单词字符/点视为邮箱，跳过。
    """
    out: list[tuple[str, bool]] = []
    idx: dict[str, int] = {}
    for m in MENTION_RE.finditer(text or ""):
        start = m.start()
        if start > 0 and (re.match(r"[\w.]", text[start - 1] or "")):
            continue
        quoted = m.group(1) is not None
        p = (m.group(1) if quoted else m.group(2)).strip()
        if not quoted:
            p = p.rstrip(TRAIL_PUNCT)
        if not p:
            continue
        if p in idx:
            if quoted and not out[idx[p]][1]:
                out[idx[p]] = (p, True)
            continue
        idx[p] = len(out)
        out.append((p, quoted))
    return out


def extract_mentions(text: str) -> list[str]:
    """提取语法候选路径（保序去重）；纯函数不读文件系统。

    无引号候选只剥尾部常见标点；是否算「有效引用」由 expand_mentions 按存在性判定。
    """
    return [p for p, _ in _mention_candidates(text)]


def _expand_one(root: Path, p: str, quoted: bool, max_bytes: int) -> str | None:
    """单个候选 → 注入块；无引号且解析不到工作区真实条目返回 None（当普通文本）。"""
    try:
        f = resolve_in_workspace(root, p)
        if not f.exists():
            return f"[文件不可用: {p}]" if quoted else None
        if f.is_dir():
            return f'<dir path="{p}">\n{_dir_listing(f)}\n</dir>'
        if not f.is_file():
            return f"[文件不可用: {p}]" if quoted else None
        if f.suffix.lower() in BINARY_EXTS:
            return f"[二进制文件 {p}，无法内联]"
        if f.stat().st_size > max_bytes:
            return f"[大文件 {p}（{f.stat().st_size // 1024} KB），请用 read_file 分段读取]"
        body = f.read_text(encoding="utf-8", errors="replace")
        return f'<file path="{p}">\n{body}\n</file>'
    except Exception:
        return f"[文件不可用: {p}]" if quoted else None


def expand_mentions(root: Path, text: str, max_bytes: int = MENTION_MAX_BYTES) -> str | None:
    """把 @标记 展开为「原文 + 展开块」；无任何有效引用返回 None。"""
    parts = []
    for p, quoted in _mention_candidates(text):
        block = _expand_one(root, p, quoted, max_bytes)
        if block is not None:
            parts.append(block)
    if not parts:
        return None
    return f"{text}\n\n" + "\n\n".join(parts)
