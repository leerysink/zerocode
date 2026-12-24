"""手册分册与配图完整性守卫。

纯静态断言，不联网、不起浏览器、不碰数据库——手册分册成八册（ADR-0100）后复跑这一条就知道
哪一册退化成纯文字、哪张图成了孤儿、哪册的基线日期声明又过期没人管。
"""

import re
import struct
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DOCS = REPO / "docs"
OVERVIEW = DOCS / "user-manual.md"
MANUAL_DIR = DOCS / "manual"
README = REPO / "README.md"
README_TECH = REPO / "README-tech.md"

EXPECTED_VOLUMES = [
    "01-platform-account.md",
    "02-apps-import.md",
    "03-chat-development.md",
    "04-agent-surface.md",
    "05-data-debug.md",
    "06-publish-distribute.md",
    "07-collab.md",
    "08-governance-settings.md",
]

# 刻意不配图的章：(册文件名, 章号)。每条都要有理由，白名单不是垃圾场。
FIGURELESS_CHAPTERS = {
    ("01-platform-account.md", "1"),  # 上手前三件事：纯概念（旧 §1 亦免图）
    ("03-chat-development.md", "5"),  # 提问导航条与门禁：横杠悬停浮层无独立可拍界面
    ("04-agent-surface.md", "2"),  # 沙箱工作台：Agent 工具面，无独立界面
    ("05-data-debug.md", "6"),  # 工作区版本线：ADR-0099 代码未落地，界面未定
    ("08-governance-settings.md", "1"),  # 治理台：沿用登录后入口指引，无独立配图
    ("08-governance-settings.md", "3"),  # 常见问题：纯表（旧 §19 亦免图）
    ("08-governance-settings.md", "4"),  # 端口与目录约定：纯表（旧 §20 亦免图）
}

# 单张配图允许的最大物理像素宽（与旧口径一致）
MAX_IMAGE_WIDTH_PX = 2048
# 基线日期行 `- 核对：YYYY-MM-DD` 的下限：不得早于手册上一次逐文件核对的日期
BASELINE_MIN_DATE = date(2026, 11, 19)

_IMG_REF = re.compile(r"^!\[([^\]]*)\]\(([^)\s]+)[^)]*\)", re.MULTILINE)
_CHAPTER = re.compile(r"^## (\d+)\. ", re.MULTILINE)
_MD_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")
_BASELINE_LINE = re.compile(r"^- 核对：(\d{4})-(\d{2})-(\d{2})", re.MULTILINE)
_VOLUME_FIGURES_DECL = re.compile(r"^- 本册配图：(\d+) 张", re.MULTILINE)
_OVERVIEW_TOTAL_DECL = re.compile(r"全册共 (\d+) 张")


def _volumes() -> list[Path]:
    return sorted(MANUAL_DIR.glob("*.md"))


def _manual_docs() -> list[Path]:
    return [OVERVIEW, *_volumes()]


def _refs(markdown_path: Path) -> list[tuple[int, str, str]]:
    """该文档里所有本地配图引用：(行号, 目标相对路径, alt 文本)。"""
    text = markdown_path.read_text(encoding="utf-8")
    refs = []
    for match in _IMG_REF.finditer(text):
        alt, target = match.group(1), match.group(2)
        if target.startswith(("http://", "https://")):
            continue
        refs.append((text.count("\n", 0, match.start()) + 1, target, alt))
    return refs


def _chapters_without_figure() -> set[tuple[str, str]]:
    missing = set()
    for vol in _volumes():
        text = vol.read_text(encoding="utf-8")
        marks = [(m.group(1), m.start()) for m in _CHAPTER.finditer(text)]
        marks.append((None, len(text)))
        for i, (number, start) in enumerate(marks[:-1]):
            if not _IMG_REF.search(text[start : marks[i + 1][1]]):
                missing.add((vol.name, number))
    return missing


def test_volume_set_is_the_eight_expected_files():
    actual = [p.name for p in _volumes()]
    assert actual == EXPECTED_VOLUMES, f"docs/manual 下的分册与约定不符：{actual}"


def test_every_manual_and_readme_image_exists():
    broken = [
        f"{doc.name}:{line} -> {target}"
        for doc in (*_manual_docs(), README, README_TECH)
        for line, target, _ in _refs(doc)
        if not (doc.parent / target).resolve().exists()
    ]
    assert not broken, f"手册/README 存在死链配图：{broken}"


def test_cross_doc_links_resolve():
    broken = []
    for doc in _manual_docs():
        text = doc.read_text(encoding="utf-8")
        for match in _MD_LINK.finditer(text):
            target = match.group(1)
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            path_part = target.split("#", 1)[0]
            if path_part and not (doc.parent / path_part).exists():
                broken.append(f"{doc.name} -> {target}")
    assert not broken, f"手册分册间存在死链：{broken}"


def test_only_deliberately_textual_chapters_lack_figures():
    missing = _chapters_without_figure()
    regressed = missing - FIGURELESS_CHAPTERS
    assert not regressed, f"这些章退化成纯文字且不在免图名单：{sorted(regressed)}"
    stale = FIGURELESS_CHAPTERS - missing
    assert not stale, f"免图名单里有条目已不再缺图（该移除白名单）：{sorted(stale)}"


def test_no_unreferenced_image_lurks_in_docs_images():
    referenced = {
        (doc.parent / target).resolve()
        for doc in (*_manual_docs(), README, README_TECH)
        for _, target, _ in _refs(doc)
    }
    orphans = [
        p.name
        for p in sorted((REPO / "docs" / "images").glob("*.png"))
        if p.resolve() not in referenced
    ]
    assert not orphans, f"未被任何文档引用的孤儿图：{orphans}"


def _png_size(path: Path) -> tuple[int, int]:
    """从 IHDR 读尺寸：不为一条断言往 venv 里塞 Pillow。"""
    with path.open("rb") as fh:
        head = fh.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n", f"{path.name} 不是 PNG"
    width, height = struct.unpack(">II", head[16:24])
    return width, height


def test_manual_figures_stay_readable_at_column_width():
    for doc in _manual_docs():
        for line, target, _ in _refs(doc):
            path = (doc.parent / target).resolve()
            width, _height = _png_size(path)
            assert width % 2 == 0, f"{path.name}（{doc.name}:{line}）宽度不是 @2x 的偶数倍"
            assert width <= MAX_IMAGE_WIDTH_PX, (
                f"{path.name}（{doc.name}:{line}）宽 {width}px 超过 {MAX_IMAGE_WIDTH_PX}px，"
                "缩进正文栏后字号会低于可读下限"
            )


def test_each_volume_declares_the_figure_count_it_actually_has():
    for vol in _volumes():
        text = vol.read_text(encoding="utf-8")
        declared = _VOLUME_FIGURES_DECL.search(text)
        assert declared, f"{vol.name} 元信息里没写 `- 本册配图：N 张`"
        actual = len(_refs(vol))
        assert int(declared.group(1)) == actual, (
            f"{vol.name} 声明 {declared.group(1)} 张配图，实际引用 {actual} 张"
        )
    overview = OVERVIEW.read_text(encoding="utf-8")
    total_decl = _OVERVIEW_TOTAL_DECL.search(overview)
    assert total_decl, "总览页没写 `全册共 N 张` 配图声明"
    total_actual = sum(len(_refs(vol)) for vol in _volumes())
    assert int(total_decl.group(1)) == total_actual, (
        f"总览页声明全册共 {total_decl.group(1)} 张，实际 {total_actual} 张"
    )


def test_every_manual_figure_explains_itself():
    blank = [
        f"{doc.name}:{line}"
        for doc in _manual_docs()
        for line, _, alt in _refs(doc)
        if not alt.strip()
    ]
    assert not blank, f"手册这些配图 alt 为空，读图无法知道是哪一屏：{blank}"


def test_each_manual_doc_carries_a_fresh_baseline_date():
    for doc in _manual_docs():
        text = doc.read_text(encoding="utf-8")
        match = _BASELINE_LINE.search(text)
        assert match, f"{doc.name} 缺 `- 核对：YYYY-MM-DD` 基线日期行"
        baseline = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        assert BASELINE_MIN_DATE <= baseline <= date.today(), (
            f"{doc.name} 基线日期 {baseline} 不在 [{BASELINE_MIN_DATE}, 今天] 内——"
            "既不早于上次逐文件核对，也不该是未来日期"
        )
