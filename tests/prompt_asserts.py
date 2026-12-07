"""提示词里「技能清单块在不在」的判定助手。

为什么不能用子串 `in`：ADR-0060 起，run_python 的提示词正文会把 `<available_skills>`
当字面量写在句子里（`app/agent/python_tools.py` 的 skill_dir 说明），于是——
- 「块未注入」的缺席断言恒假（无论注没注入都命中，误杀产品）；
- 「块已注入」的存在断言恒真（没注入也命中，假绿）。
两个方向都失真。渲染器 `prompts._render_available_skills` 以 `"\n\n<available_skills>"`
起块并按行 join，所以开标签必然独占一行；行首锚定即可只判结构、不判散文。
"""
import re

SKILLS_BLOCK = re.compile(r"(?m)^<available_skills>$")


def has_skills_block(text: str) -> bool:
    return bool(SKILLS_BLOCK.search(text or ""))
