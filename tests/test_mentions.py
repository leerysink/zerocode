"""@文件指定解析与展开（规格 2026-12-28-mention-expansion-safety）。

带引号 @"路径" 恒认定为引用（解析失败仍占位）；无引号 @路径 只有工作区真实存在才认定。
"""
from pathlib import Path
from app.agent.mentions import extract_mentions, expand_mentions

def test_extract_basic_and_quoted():
    assert extract_mentions("看下 @a.txt 和 @\"my file.txt\" 再说") == ["a.txt", "my file.txt"]

def test_extract_dedup_and_email_safe():
    # 去重；邮箱 hi@bar.com 不算引用（@ 前是单词字符）
    assert extract_mentions("@a.txt @a.txt hi@bar.com") == ["a.txt"]
    assert extract_mentions("联系 hi@bar.com") == []

def test_expand_small_file_inline(tmp_path):
    (tmp_path / "a.txt").write_text("你好", encoding="utf-8")
    out = expand_mentions(Path(tmp_path), "看 @a.txt")
    assert '<file path="a.txt">\n你好\n</file>' in out
    # 无标记返回 None（不落 context_content）
    assert expand_mentions(Path(tmp_path), "没有引用") is None

def test_expand_big_file_placeholder(tmp_path):
    (tmp_path / "big.txt").write_text("x" * (21 * 1024), encoding="utf-8")
    out = expand_mentions(Path(tmp_path), "@big.txt")
    assert "[大文件 big.txt" in out and "read_file" in out

def test_expand_binary_and_missing(tmp_path):
    (tmp_path / "i.png").write_bytes(b"\x89PNG")
    out = expand_mentions(Path(tmp_path), '@i.png @"nope.txt"')
    assert "[二进制文件 i.png" in out
    assert "[文件不可用: nope.txt]" in out

def test_expand_out_of_workspace_quoted_keeps_placeholder(tmp_path):
    out = expand_mentions(Path(tmp_path), '@"/etc/passwd"')
    assert "[文件不可用:" in out

def test_expand_appends_to_original_verbatim(tmp_path):
    # 原文永不因引用被替换：展开结果 = 原文 + 空行 + 展开块
    (tmp_path / "a.txt").write_text("你好", encoding="utf-8")
    text = "请看 @a.txt，然后修复 bug"
    out = expand_mentions(Path(tmp_path), text)
    assert out == text + "\n\n" + '<file path="a.txt">\n你好\n</file>'

def test_expand_preserves_log_and_appends_only_valid_mentions(tmp_path):
    # 正文含误判 token + 一个正常带引号引用：原文逐字保留，只追加有效引用块
    (tmp_path / "a.txt").write_text("文件内容", encoding="utf-8")
    log = "构建失败:\nfrom '@/utils/request'\nimport x from '@dcloudio/uni-app'"
    text = log + ' @"a.txt"'
    out = expand_mentions(Path(tmp_path), text)
    assert out == text + "\n\n" + '<file path="a.txt">\n文件内容\n</file>'
    assert "文件不可用" not in out

def test_unquoted_missing_or_out_of_workspace_is_plain_text(tmp_path):
    # 无引号：不存在/越界都当普通文本，不产生任何注入
    assert expand_mentions(Path(tmp_path), "@nope.txt") is None
    assert expand_mentions(Path(tmp_path), "@/etc/passwd") is None

def test_unquoted_missing_mixed_with_existing_only_expands_existing(tmp_path):
    (tmp_path / "a.txt").write_text("有", encoding="utf-8")
    text = "看 @a.txt 别管 @nope.txt"
    out = expand_mentions(Path(tmp_path), text)
    assert out == text + "\n\n" + '<file path="a.txt">\n有\n</file>'
    assert "文件不可用" not in out

def test_pasted_build_log_tokens_are_not_mentions(tmp_path):
    # 事故复现：报错日志里的 @/utils/request' 等 import 路径不得被当成文件引用
    log = (
        "发布报错，错误原因如下： 发布失败：镜像构建失败:\n"
        "{ publicRequest } from '@/utils/request'\n"
        "#23 19.09 16: import { clearToken, logged, bindTable } from '@/utils/store'\n"
        "import { onLoad } from '@dcloudio/uni-app'\n"
    )
    assert expand_mentions(Path(tmp_path), log) is None

def test_unquoted_trailing_punctuation_stripped(tmp_path):
    (tmp_path / "a.txt").write_text("好", encoding="utf-8")
    for text in ["（见 @a.txt）", "见 @a.txt)", "see @a.txt,", "见 @a.txt。",
                 "见 @a.txt'", "见 @a.txt!", "见 @a.txt;", "见 @a.txt?", "见 @a.txt]"]:
        out = expand_mentions(Path(tmp_path), text)
        assert out is not None and '<file path="a.txt">' in out, text

def test_quoted_path_not_stripped(tmp_path):
    # 带引号形式路径原样不清理：尾斜杠保留，目录仍命中
    (tmp_path / "docs").mkdir()
    out = expand_mentions(Path(tmp_path), '@"docs/"')
    assert '<dir path="docs/">' in out
    assert extract_mentions('@"a.txt."') == ["a.txt."]

def test_expand_directory_listing(tmp_path):
    (tmp_path / "docs" / "sub").mkdir(parents=True)
    (tmp_path / "docs" / "b.md").write_text("x", encoding="utf-8")
    (tmp_path / "docs" / "a.txt").write_text("y", encoding="utf-8")
    out = expand_mentions(Path(tmp_path), "看 @docs")
    assert '<dir path="docs">' in out
    assert "sub/" in out and "a.txt" in out and "b.md" in out
    # 引号形式与尾斜杠同样落到目录
    out2 = expand_mentions(Path(tmp_path), '@"docs/"')
    assert '<dir path="docs/">' in out2 and "a.txt" in out2


def test_expand_empty_directory(tmp_path):
    (tmp_path / "empty").mkdir()
    out = expand_mentions(Path(tmp_path), "@empty")
    assert '<dir path="empty">' in out
    assert "（空目录）" in out
