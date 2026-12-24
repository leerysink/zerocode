"""Task 10：系统提示词包含新能力约定。"""
from app.agent.prompts import build_system_prompt
from tests.prompt_asserts import has_skills_block

def test_prompt_mentions_new_capabilities():
    p = build_system_prompt("/ws", "2026-09-17")
    assert "todo_write" in p and "in_progress" in p
    assert "<file" in p and "read_file" in p  # @文件内联与分段读取提示
    assert "<context_summary>" in p

def test_prompt_mandates_immediate_todo_updates():
    # 规则6强约束：任务开始/完成必须立即 todo_write，且指向 <current_todos> 回灌锚
    p = build_system_prompt("/ws", "2026-09-17")
    assert "立即" in p and "<current_todos>" in p


def test_available_skills_block_rendered():
    # Ticket 004：已启用技能以 name+description+目录绝对路径注入 <available_skills> 块，
    # 附渐进披露规则（相关时才 read_file 读 SKILL.md 全文）
    p = build_system_prompt("/ws", "2026-09-17", skills=[
        {"name": "PDF 导出", "description": "生成 PDF", "path": "/data/users/1/skills/pdf"}])
    assert has_skills_block(p) and "</available_skills>" in p
    assert "PDF 导出" in p and "生成 PDF" in p and "/data/users/1/skills/pdf" in p
    assert "read_file" in p and "SKILL.md" in p
    assert "run_python" in p and "skill_dir" in p   # ADR-0060：技能脚本执行入口要教会模型


def test_no_available_skills_block_when_empty():
    # 反例守卫：无启用技能不渲染空块（省 token，与 <current_todos> 同惯例）
    assert not has_skills_block(build_system_prompt("/ws", "2026-09-17", skills=[]))
    assert "<available_skills>" not in build_system_prompt("/ws", "2026-09-17")


def test_contract_carries_sqlchange_append_only_discipline(tmp_path):
    """M3-a Task 13：迁移只追加与破坏性变更两步走的纪律进应用契约（商店升级线的地基）。"""
    import json
    from app.deploy.contract import build_app_contract
    (tmp_path / "app.json").write_text(json.dumps({
        "schema": "zc-app/1", "name": "甲", "slug": "aaa", "stack": "vue3-fastapi",
        "ports": {"dev": 8300, "prod": 8301},
        "database": {"dev": {"name": "aaa_dev", "user": "aaa_dev"},
                     "prod": {"name": "aaa_prod", "user": "aaa_prod"}},
        "health": {"backend": "/api/health"}}), encoding="utf-8")
    text_ = build_app_contract(tmp_path)
    assert "不得修改" in text_ or "只追加" in text_
    assert "两步" in text_   # 破坏性变更两步走（新契约还没有这条纪律时安装闸门拦不住人）


def _app_json_for_contract(tmp_path):
    import json
    (tmp_path / "app.json").write_text(json.dumps({
        "schema": "zc-app/1", "name": "甲", "slug": "aaa", "stack": "vue3-fastapi",
        "ports": {"dev": 8300, "prod": 8301},
        "database": {"dev": {"name": "aaa_dev", "user": "aaa_dev"},
                     "prod": {"name": "aaa_prod", "user": "aaa_prod"}},
        "health": {"backend": "/api/health"}}), encoding="utf-8")


def test_contract_carries_add_column_not_null_redline(tmp_path):
    """生产事故回归：结构轨给已有数据的表补裸 NOT NULL 列不可重放，会把 dev 栈永久锁死在
    fold 那一行（fold 不进 history，每次重启红在同一处）。契约必须自带这条红线与出路。"""
    from app.deploy.contract import build_app_contract
    _app_json_for_contract(tmp_path)
    text_ = build_app_contract(tmp_path)
    assert "补列红线" in text_
    assert "contains null values" in text_     # 报错原文，让模型认得自己将撞什么
    assert "gen_random_uuid()" in text_        # 唯一列的默认值出路（常量默认值会撞唯一索引）
    assert "SET NOT NULL" in text_             # fold 先于数据轨的时序红线


def test_schema_template_readmes_carry_add_column_not_null_redline():
    """两栈的 schema/README.md 是应用工作区里的落地副本，红线必须同步在场（两份不得漂移）。"""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "app" / "templates"
    for stack in ("vue3-fastapi", "vue3-springboot"):
        md = (root / stack / "schema" / "README.md").read_text(encoding="utf-8")
        assert "补列红线" in md, stack
        assert "contains null values" in md, stack
        assert "SET NOT NULL" in md, stack


def test_contract_carries_unique_index_redline(tmp_path):
    """生产事故回归：给已有数据的表加唯一索引，fold 先于数据轨执行，存量重复（常见为空串）
    会让每次启动都红在建索引那一行。契约必须自带这条红线与两步走出路。"""
    from app.deploy.contract import build_app_contract
    _app_json_for_contract(tmp_path)
    text_ = build_app_contract(tmp_path)
    assert "唯一索引红线" in text_
    assert "could not create unique index" in text_   # 报错原文，让模型认得自己将撞什么
    assert "is duplicated" in text_
    assert "空串" in text_ and "NULL" in text_        # () 是空串不是 NULL：多个 NULL 合法、多个空串不合法
    assert "两步" in text_                             # 存量有重复时先清理、下一版再加索引


def test_schema_template_readmes_carry_unique_index_redline():
    """两栈的 schema/README.md 与契约同步携带唯一索引红线，不得漂移。"""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "app" / "templates"
    for stack in ("vue3-fastapi", "vue3-springboot"):
        md = (root / stack / "schema" / "README.md").read_text(encoding="utf-8")
        assert "唯一索引红线" in md, stack
        assert "could not create unique index" in md, stack
        assert "is duplicated" in md, stack
        assert "空串" in md and "NULL" in md, stack
        assert "两步" in md, stack


# ---- Ticket 009：基线 prompt 记忆时机规则 ----

def test_prompt_carries_memory_timing_rule():
    """规则 9 存在性断言：票面要求的“三问”关键语句均在 prompt 内。"""
    p = build_system_prompt("/ws", "2026-10-01")
    # 什么值得记
    assert "跨会话仍成立" in p and "主动沉淀" in p
    # 什么不该记
    assert "凭据密钥" in p and "一次性调试输出" in p
    # 记几次
    assert "同义条目用 update 不重复 create" in p
    # 锚点指向
    assert "<memories>" in p


def test_memory_rule_does_not_break_injection_order():
    """规则 9 提到 <memories> 标签，但只是文本说明；实际注入块仍在基线 prompt 之后追加，
    不破坏 <context_summary> < <current_todos> < <memories> 的顺序红线（rindex 取末尾块）。"""
    p = build_system_prompt("/ws", "2026-10-01")
    # 基线 prompt 里提到的标签名（规则文本）
    assert "<context_summary>" in p
    assert "<current_todos>" in p
    assert "<memories>" in p
    # 它们都是说明文字，不是真正的注入块（真正的注入块由 loop 追加，位置在后）
    # 模拟 loop 追加：
    p += "\n\n<context_summary>\n摘要\n</context_summary>"
    p += "\n\n<current_todos>\n[]\n</current_todos>"
    p += "\n\n<memories>\n- [fact] 示例\n</memories>"
    assert (p.rindex("<context_summary>") < p.rindex("<current_todos>")
            < p.rindex("<memories>"))


def test_prompt_builds_without_memory_config():
    """无技能、无契约、纯基线的常见场景下 prompt 仍能正常拼接（规则 9 不引入外部依赖）。"""
    p = build_system_prompt("/ws", "2026-10-01")
    assert isinstance(p, str) and len(p) > 50
    # 规则 9 在基线文本里，不因缺配置而丢失
    assert "memory_write" in p


# ---- 预览工具指引 <preview>（规格 2026-10-29-agent-preview-tools §9）----

def test_preview_block_appended_after_app_contract():
    p = build_system_prompt("/ws", "2026-10-29", app_contract="\n\n【应用契约】slug=aaa\n",
                            preview="\n\n<preview>\n改完要验证\n</preview>")
    assert "<preview>" in p and "改完要验证" in p
    assert p.index("【应用契约】") < p.index("<preview>")     # 契约在前，预览指引在后


def test_no_preview_block_by_default():
    assert "<preview>" not in build_system_prompt("/ws", "2026-10-29")
    assert "<preview>" not in build_system_prompt("/ws", "2026-10-29", app_contract="【应用契约】")



def test_clarify_prompt_orders_plan_before_implementation():
    """文档时机（ADR-0033 复盘补的裁定）：计划先行、ADR 可后补，且只征询一次。

    只钉三处短语与它们的先后，不比对整段文案——否则改一个字就得回来修测试。
    """
    from app.agent.prompts import build_clarify_prompt
    p = build_clarify_prompt()
    assert "<clarify_mode>" in p
    assert p.index("先落计划再动代码") < p.index("允许在实现之后补")  # 先后本身要成立
    assert "共用第 8 步那一次征询" in p                              # 不为 ADR 再打断一轮


def test_clarify_prompt_has_no_question_budget():
    """拷问不设数字预算（ADR-0093）：轮数只由「是否还有真实疑问」驱动。

    旧口径「3~5 题收口 + 停止追问」是刻意删除的行为，钉住关键短语防止回潮。
    """
    from app.agent.prompts import build_clarify_prompt
    p = build_clarify_prompt()
    assert "3~5" not in p
    assert "十几题" in p                    # 复杂需求问十几题也正常：明说轮数不封顶
    assert "真实疑问" in p                  # 继续拷问的唯一驱动条件
    assert "停止追问" not in p              # 旧止损指令不得回潮


def test_prompt_splits_image_and_file_attachments():
    """ADR-0076 决策 3 / 7：两档附件各有各的说法——图片＝消息里的 image_url，
    文件＝平台不代解析，须经 inputs 物化后自行解析，并点名办公三件的库。"""
    p = build_system_prompt("/ws", "2026-09-17")
    assert "image_url" in p and "不要假装看过" in p          # 图片档原有告诫不失
    assert "文件附件" in p and "不代解析" in p
    assert "inputs" in p and "/scratch/inputs" in p
    for lib in ("python-docx", "openpyxl", "python-pptx"):
        assert lib in p
    assert ".doc" in p and "另存" in p                        # 老 OLE 格式引导另存
    assert "read_file" in p                                   # 别去工作区找附件


def test_run_python_inputs_description_teaches_file_attachments():
    """工具描述侧同步：inputs 不只收截图，也收文件附件的 upload: 引用。"""
    import json

    from app.agent import registry
    spec = registry.spec_of("run_python")
    assert "upload:" in json.dumps(spec.schema, ensure_ascii=False)
    assert "文件附件" in json.dumps(spec.schema, ensure_ascii=False)
    shell = registry.spec_of("run_shell")
    assert "文件附件" in json.dumps(shell.schema, ensure_ascii=False)


def test_prompt_teaches_delegation():
    """ADR-0052 / 规格 §2.6：基础规则里的「委派」小节——何时用、任务书三要素、
    三条禁令（串行依赖/需确认/写盘）与「子 agent 看不到本会话聊天历史」这一硬事实。"""
    p = build_system_prompt("/ws", "2026-09-17")
    assert "delegate" in p
    assert "≥2 个互不依赖" in p
    for kw in ("任务书", "目标", "范围", "验收"):
        assert kw in p
    assert "串行依赖" in p and "确认" in p and "写盘" in p
    assert "看不到本会话聊天历史" in p
    assert "合并回执" in p


def test_prompt_carries_backend_depth_rules():
    """A 票：规则 5 从「完整可运行」一句扩成后端深浅要求。

    钉的是可判定的动作，不是形容词——追调用链、定位到产生点、分层落位、边界与失败路径、
    按证据抽象。只断言「深度」「认真」这类词会绿得没有信息量。
    """
    p = build_system_prompt("/ws", "2026-12-24")
    for anchor in ("调用链", "search(content)", "产生它的那一层", "服务层", "数据访问层",
                   "越权", "唯一约束冲突", "重复到三处"):
        assert anchor in p, anchor
    assert "完整可运行只是底线" in p          # 旧的单句质量线不该再是唯一一条


def test_prompt_requires_observation_before_closing():
    """规则 12：改过行为面就要留对应用例（按栈，ADR-0098）；补不了就说清没验到什么，
    而不是静默收尾。"""
    p = build_system_prompt("/ws", "2026-12-24")
    assert "run_check(preset=backend_test)" in p
    assert "run_check(preset=frontend_test)" in p
    assert "改了行为面就要留下对应用例" in p
    assert "编译过" in p and "行为对" in p
    assert "不要静默收尾" in p


def test_prompt_teaches_read_only_history_lookup():
    """规则 13（ADR-0099 / 票 011）：版本线可查，但只教只读命令与两个语义化工具。

    路径必须是沙箱内的 /workspace——宿主那套 apps/<slug> 在沙箱里不存在，写错等于给模型
    一条必然失败的命令。反向断言守的是别把 C3（模型自己敲写命令）从提示词后门带进来。
    """
    p = build_system_prompt("/ws", "2026-12-24")
    assert "版本线" in p and "/workspace" in p
    assert "git -C /workspace log" in p
    assert "git_checkpoint" in p and "git_revert" in p
    assert "不要自己跑 git commit" in p and "reset" in p
    assert "deploy/" in p


def test_qa_prompt_does_not_teach_history_lookup():
    """问答档没有 run_shell，也不该被引导去查历史（ADR-0091/0094 的可达面口径）。"""
    from app.agent.prompts import build_qa_prompt

    q = build_qa_prompt()
    assert "git -C /workspace log" not in q and "git_revert" not in q
