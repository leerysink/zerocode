import json
from pathlib import Path
from app.deploy.contract import build_app_contract
from app.agent.prompts import build_system_prompt

def test_contract_present(tmp_path):
    meta = {"schema": "zc-app/1", "name": "来料登记", "slug": "lailiao", "scale": "small",
            "stack": "vue3-fastapi", "ports": {"prod": 8210, "dev": 8211},
            "database": {"dev": {"name": "lailiao_dev", "user": "lailiao_dev"},
                         "prod": {"name": "lailiao_prod", "user": "lailiao_prod"}},
            "health": {"frontend": "/", "backend": "/api/health"}}
    (tmp_path / "app.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    c = build_app_contract(tmp_path)
    assert c and "lailiao" in c and "8211" in c and "sqlchange" in c and "deploy/" in c
    p = build_system_prompt(str(tmp_path), "2026-09-18", app_contract=c)
    assert "【应用契约】" in p

def test_contract_absent(tmp_path):
    assert build_app_contract(tmp_path) is None
    p = build_system_prompt(str(tmp_path), "2026-09-18")
    assert "【应用契约】" not in p

def test_contract_broken_json(tmp_path):
    (tmp_path / "app.json").write_text("{oops", encoding="utf-8")
    assert build_app_contract(tmp_path) is None   # 损坏不注入，不抛异常

def test_contract_malformed_forms_never_raise(tmp_path):
    """异常形态一律静默：合法 JSON 但顶层非对象 / 空文件 / 非法 JSON → None，不抛。"""
    for bad in ("[1,2]", "", "{oops"):
        (tmp_path / "app.json").write_text(bad, encoding="utf-8")
        assert build_app_contract(tmp_path) is None   # 任一形态都不向聊天链路冒泡异常

def test_contract_lists_databases(tmp_path):
    """契约正文补齐库事实：dev/prod 库名与用户（app.json 本无密码）。"""
    meta = {"schema": "zc-app/1", "name": "来料登记", "slug": "lailiao", "scale": "small",
            "stack": "vue3-fastapi", "ports": {"prod": 8210, "dev": 8211},
            "database": {"dev": {"name": "lailiao_dev", "user": "lailiao_dev"},
                         "prod": {"name": "lailiao_prod", "user": "lailiao_prod"}},
            "health": {"frontend": "/", "backend": "/api/health"}}
    (tmp_path / "app.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    c = build_app_contract(tmp_path)
    assert c and "lailiao_dev" in c and "lailiao_prod" in c
    assert "用户 lailiao_dev" in c and "用户 lailiao_prod" in c

VALID_META = {"schema": "zc-app/1", "name": "来料登记", "slug": "lailiao", "scale": "small",
              "stack": "vue3-fastapi", "ports": {"prod": 8210, "dev": 8211},
              "database": {"dev": {"name": "lailiao_dev", "user": "lailiao_dev"},
                           "prod": {"name": "lailiao_prod", "user": "lailiao_prod"}},
              "health": {"frontend": "/", "backend": "/api/health"}}

def test_contract_gate_requires_zc_app_manifest(tmp_path):
    """M-1 准入闸门收紧：非平台清单 schema（含外来 app.json）或缺 slug → 不注入，杜绝占位文本。

    原来这一条拿 `zc-app/2` 当「未来版本」的例子；票 008 起 zc-app/2 是导入应用的一等清单，
    所以例子换成 zc-app/3——**闸门本身没放宽**，只是不再拿一个已支持的版本当反例。
    """
    foreign = {"name": "小程序", "pages": ["pages/index"]}   # 小程序/Electron 同名配置，无 schema
    (tmp_path / "app.json").write_text(json.dumps(foreign, ensure_ascii=False), encoding="utf-8")
    assert build_app_contract(tmp_path) is None
    for tampered in ({**VALID_META, "schema": "zc-app/3"},      # 版本漂移不盲渲染
                     {k: v for k, v in VALID_META.items() if k != "schema"},   # 缺清单标识
                     {**VALID_META, "slug": ""}):               # slug 空 → 不再出「」（，…）占位
        (tmp_path / "app.json").write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
        assert build_app_contract(tmp_path) is None
    (tmp_path / "app.json").write_text(json.dumps(VALID_META, ensure_ascii=False), encoding="utf-8")
    assert build_app_contract(tmp_path)          # 对照：合法清单照常注入，闸门不误伤

def test_contract_sql_and_db_fact_bans(tmp_path):
    """I-2/M-2 文本锚 + P2 双轨口径：第 3 条含单事务建索引禁令；库事实段含库名/用户引用禁令。"""
    (tmp_path / "app.json").write_text(json.dumps(VALID_META, ensure_ascii=False), encoding="utf-8")
    c = build_app_contract(tmp_path)
    assert "单事务内执行" in c and "CREATE INDEX IF NOT EXISTS" in c \
        and "不得使用 CREATE INDEX CONCURRENTLY" in c
    assert "仅供理解，代码与 SQL 不得引用库名/用户名" in c


def test_contract_states_dual_track_model(tmp_path):
    """P2 双轨口径写入契约：结构真相走 schema/schema.sql 目标态、数据变更走 sqlchange/D*。"""
    (tmp_path / "app.json").write_text(json.dumps(VALID_META, ensure_ascii=False), encoding="utf-8")
    c = build_app_contract(tmp_path)
    assert "schema/schema.sql" in c and "sqlchange/D" in c
    assert "数据库变更走双轨" in c and "破坏性" in c


def test_contract_states_three_segment_data_track(tmp_path):
    """ADR-0040：数据轨三段 + 参考/演示划分 + 写 prod 段前先查线上，都得进契约。

    三段是本需求的执行口径，AI 是唯一的写入方——契约里没写就等于「靠人记得」。
    """
    (tmp_path / "app.json").write_text(json.dumps(VALID_META, ensure_ascii=False), encoding="utf-8")
    c = build_app_contract(tmp_path)
    for kw in ("sqlchange/dev/", "sqlchange/prod/", "公共段", "参考数据", "演示数据", "db_query"):
        assert kw in c, kw
    assert "同名合法" in c and "记账" in c      # 记账键改成相对路径后，两段同名不再被判篡改
    assert "线上必须有" in c                  # 参考数据的强约束不能被写成建议


META_SB = {**VALID_META, "scale": "large", "stack": "vue3-springboot",
           "database": {"dev": {"name": "bigapp_dev", "user": "bigapp_dev"},
                        "prod": {"name": "bigapp_prod", "user": "bigapp_prod"}}}


def _contract(tmp_path, meta):
    (tmp_path / "app.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return build_app_contract(tmp_path)


def test_contract_large_stack_carries_baseplate_rules(tmp_path):
    """大型栈多出 8)–11)：三件套 / 不重写 /api / 基座不可重写 / sys_* 不可改形。"""
    c = _contract(tmp_path, META_SB)
    assert c and "8)" in c and "11)" in c
    assert "三件套" in c and "sys_role_menu" in c
    assert "菜单是参考数据" in c                    # ADR-0040：栈专属口径——菜单走顶层公共段，两库同得
    assert "不要再手写一次 /api 前缀" in c
    assert "基座类" in c and "只增不改" in c
    assert "sys_* 表不可改名" in c and "GENERATED BY DEFAULT AS IDENTITY" in c
    assert "admin 口令哈希" in c and "admin123" in c
    assert "SPRING_DATASOURCE_URL" in c            # ENV_HINT 仍指对方向
    assert "Redis 与 JWT_SECRET、UPLOAD_DIR 已由平台注入" in c   # ENV_HINT 新句正向钉
    assert "@PreAuthorize" in c and "@RequiresPermission" not in c  # 10) 指真实存在的注解，不教 AI 写编译不过的符号
    assert "只对「新登录」生效" in c and "退出重登" in c  # 10) 补：数据轨权限不刷旧会话，堵住「为绕 403 去改 SecurityConfig」的失败路径
    assert "\n9)" in c and "\n10)" in c and "\n11)" in c          # 8)–11) 各自成行，与 1)–7) 同层级


def test_contract_small_stack_text_byte_identical(tmp_path):
    """回归钉：fastapi 栈的契约文本不得多出半个字（新段只跟大型栈走）。"""
    c = _contract(tmp_path, VALID_META)
    assert c and "8)" not in c and "三件套" not in c and "sys_menu" not in c
    assert c.rstrip().endswith("正式使用请点「发布」。")     # 1)–7) 尾行未变
    assert "已由平台注入，代码不得自行拼接或硬编码" not in c   # 负向 pin 用真实子串（springboot 专属那句不得漏进小栈）
    assert "退出重登" not in c                                  # 10) 补的 LoginUser 缓存句只跟大型栈走


META_MOBILE = {**META_SB, "stack": "vue3-springboot-mobile"}


def test_mobile_contract_is_the_large_contract_plus_the_mobile_slice(tmp_path):
    """移动栈 = 大栈文案逐字节 + 尾部追加的移动端段（规格 §5：大栈文案不变）。

    除栈标签这一处替换外，两段文本必须完全相等：往共用段或大栈段里顺手塞一句，
    会同时改变所有已生成应用的提示词，而症状只会以「Agent 行为变了」的形式出现。
    """
    from app.deploy import contract
    large = _contract(tmp_path, META_SB)
    mob = _contract(tmp_path, META_MOBILE)
    extra = contract.STACK_EXTRA[contract.MOBILE_STACK]
    base = contract.STACK_EXTRA["vue3-springboot"]
    assert extra.startswith(base)                                       # 基座 8)–11) 一条不少
    mobile_only = extra[len(base):]
    assert mob.endswith(mobile_only)                                     # 移动端段只在尾部追加
    assert mob[:-len(mobile_only)] == large.replace(
        "Vue3 + Spring Boot 3，", "Vue3 + Spring Boot 3 + uni-app 移动端，")


def test_contract_mobile_stack_states_the_uni_app_conventions(tmp_path):
    """US-04 的判据：Agent 读到的契约里必须写清 uni-app 的四个约定与账号口径。"""
    c = _contract(tmp_path, META_MOBILE)
    for anchor in ("frontend/mobile/", "`uni.*` API", "条件编译", "rpx", "相对 `/api`",
                   "/h5/", "h5.router.base", "pages.json", "不要为移动端新增发布端口",
                   "移动端用户", "role_key 为 `mobile`", "POST /auth/register",
                   "后台用户列表默认就按这个角色过滤"):
        assert anchor in c, anchor
    assert "\n12)" in c and "\n13)" in c and "\n14)" in c
    assert c.count("Vue3 + Spring Boot 3 + uni-app 移动端") == 1


def test_mobile_stack_key_agrees_with_the_registry():
    """契约里的栈 key 是字面量：与 compose 登记、栈注册表必须是同一个字符串。"""
    from app.deploy import compose, contract
    from app.services import app_service
    assert contract.MOBILE_STACK == compose.MOBILE_STACK == app_service.MOBILE_STACK


# ==== 本期新栈：vue3-node 与 static 的契约事实（规格 2026-11-13 US-17/US-18/US-20）====

META_NODE = {**VALID_META, "stack": "vue3-node"}
META_STATIC = {**VALID_META, "stack": "static",
               "health": {"frontend": "/", "backend": ""}}


def test_contract_node_stack_states_its_runtime_facts(tmp_path):
    """US-17：Agent 接手 Node 工程时得知道它是 Express 5 + TypeScript + pg-promise 的 ESM 工程。

    `+asyncpg` 这条是本期最贵的一次纠错：pg-promise 只认纯 postgresql://，而契约原来只写
    「DATABASE_URL（pg 连接串）」，模型照着 fastapi 的记忆写 `createPool('postgresql+asyncpg://…')`
    会连不上库——dev 预览照样起得来（vite 只探前端），表征是首页一直「后端未就绪」。
    """
    c = _contract(tmp_path, META_NODE)
    assert c and "Express 5" in c and "TypeScript" in c and "pg-promise" in c
    assert "纯" in c and "+asyncpg" in c                # ENV_HINT 明说方言与反例
    assert "8000" in c                                  # 容器内端口是契约事实，不是猜的
    # ESM + NodeNext 的头号坑：相对 import 漏 .js 后缀，dev 侥幸、build 必红
    assert ".js" in c and "ESM" in c
    assert "\n8)" in c and "\n9)" in c and "\n10)" in c


def test_contract_node_red_lines_are_sql_and_wildcard(tmp_path):
    """US-18：两条栈专属红线——参数化禁拼接、Express 5 通配写 /{*path}。"""
    c = _contract(tmp_path, META_NODE)
    assert "$1" in c and "拼接" in c
    assert "/{*path}" in c and "'*'" in c               # 旧写法要写出来，否则模型不知道禁的是什么
    assert "TypeError" in c                             # 说清后果在启动期，不是运行时才 404


def test_contract_node_does_not_leak_large_stack_paragraphs(tmp_path):
    """Node 是小栈：大栈基座段（三件套/sys_*/Security）一条都不许漏进来（与 fastapi 同待遇）。"""
    c = _contract(tmp_path, META_NODE)
    for anchor in ("三件套", "sys_role_menu", "SPRING_DATASOURCE_URL", "@PreAuthorize"):
        assert anchor not in c, anchor


def test_contract_static_stack_drops_backend_and_data_track(tmp_path):
    """US-20：static 没有后端与数据轨，契约不许再教它写 SQL、建 schema/、等 /api/health。

    平台**确实**给 static 建了库（D-5：provision 保持栈无关），但纯前端够不着它——
    所以库事实也不注入：写了就是邀请模型去设计一套「假装能连库」的前端。
    """
    c = _contract(tmp_path, META_STATIC)
    assert c
    # 义务没了（不是字没了：契约可以明说「本栈没有 sqlchange/」，但不能叫它去写 sqlchange/Dxxx 文件）
    for gone in ("数据库变更走双轨", "sqlchange/D", "schema.sql", "本应用数据库",
                 "/api/health", "后端从环境变量读取", "ON CONFLICT DO NOTHING"):
        assert gone not in c, gone
    for anchor in ("localStorage", "Blob", "跨设备同步"):
        assert anchor in c, anchor
    assert "纯前端静态页" in c
    assert c.rstrip().endswith("正式使用请点「发布」。")   # 尾部不多出任何栈专属段


def test_contract_fastapi_text_is_not_touched_by_the_new_stacks(tmp_path):
    """新栈的分支只认各自 stack：fastapi 正文一个字节都不许变（它是存量应用的提示词）。"""
    before = _contract(tmp_path, VALID_META)
    for stack in ("vue3-node", "static"):
        _contract(tmp_path, {**VALID_META, "stack": stack})
    assert _contract(tmp_path, VALID_META) == before
    for anchor in ("纯", "pg-promise", "localStorage", "{*path}"):
        assert anchor not in before, anchor


# ==== 票 008：导入应用（zc-app/2）的契约 ====

IMPORTED = {"schema": "zc-app/2", "name": "订单中心", "slug": "orderimp",
            "stack": "imported", "ports": {"prod": 8210, "dev": 8211},
            "db_mode": None,
            "database": {"dev": {"name": "orderimp_dev", "user": "orderimp_dev"},
                         "prod": {"name": "orderimp_prod", "user": "orderimp_prod"}},
            "services": [
                {"name": "gateway", "context": "svc/gateway", "expose": True,
                 "container_port": 8080, "health": ["/actuator/health"]},
                {"name": "user", "context": "svc/user", "expose": False,
                 "container_port": 8081},
            ],
            "infra": [{"name": "appredis", "image": "redis:7-alpine"}]}


def _imported(tmp_path, meta=None):
    (tmp_path / "app.json").write_text(
        json.dumps(meta or IMPORTED, ensure_ascii=False), encoding="utf-8")
    return build_app_contract(tmp_path)


def test_imported_contract_is_injected(tmp_path):
    got = _imported(tmp_path)
    assert got and "导入的外部项目" in got
    assert "orderimp" in got and "8211" in got


def test_imported_contract_names_the_services_from_the_manifest(tmp_path):
    got = _imported(tmp_path)
    assert "gateway" in got and "user" in got and "appredis" not in got.split("服务：")[1][:40]


def test_imported_contract_does_not_carry_the_platform_template_rules(tmp_path):
    """v1 的编码规范对外部项目是噪声，更糟的是模型会照着改（把项目 UI 库换成 antd）。"""
    got = _imported(tmp_path)
    for v1_only in ("ant-design-vue", "sys_menu", "三件套", "pg-promise", "vue-tsc"):
        assert v1_only not in got, v1_only


def test_imported_contract_points_structure_truth_at_the_live_db(tmp_path):
    """外部项目没有 schema.sql，权威结构在库里——读活库还永不过期。"""
    got = _imported(tmp_path)
    assert "db_schema" in got and "db_query" in got
    assert "没有 `schema/schema.sql`" in got
    assert "先读 `schema/schema.sql`" not in got


def test_imported_contract_declares_the_manifest_read_only(tmp_path):
    got = _imported(tmp_path)
    assert "服务清单住在 `app.json`" in got
    assert "禁止读写" in got
    # 票 007 / US-22：原来指的「应用页的导入清单」是个不存在的界面；改成真路径
    assert "应用页的「外部组件」区" in got
    assert "应用目录下的 `app.json`" in got
    assert "应用页的导入清单" not in got


def test_imported_contract_lists_declared_components_and_placeholders(tmp_path):
    meta = {**IMPORTED, "comps": {
        "mq": {"dev": {"engine": "rabbitmq", "host": "10.0.0.5", "port": 5672,
                       "user": "app", "vhost": "/dev"},
               "prod": {"engine": "rabbitmq", "host": "10.0.1.5", "port": 5672,
                        "user": "app", "vhost": "/prod"}}}}
    got = _imported(tmp_path, meta)
    assert "外部中间件" in got
    assert "mq" in got and "rabbitmq" in got
    for ph in ("${ZC_MQ_HOST}", "${ZC_MQ_PORT}", "${ZC_MQ_USER}",
               "${ZC_MQ_PASSWORD}", "${ZC_MQ_URL}"):
        assert ph in got, ph
    assert "不得硬编码" in got


def test_imported_contract_without_components_says_nothing_about_them(tmp_path):
    got = _imported(tmp_path)
    assert "外部中间件" not in got
    assert "ZC_" not in got


def test_imported_contract_survives_malformed_comps(tmp_path):
    got = _imported(tmp_path, {**IMPORTED, "comps": "oops"})
    assert got and "外部中间件" not in got


def test_imported_contract_keeps_the_data_track_rules(tmp_path):
    got = _imported(tmp_path)
    assert "sqlchange/D<YYYYMMDD>_" in got
    assert "sqlchange/dev/" in got and "sqlchange/prod/" in got
    # 反向半边：平台不再往导入应用里落基线文件（ADR-0083），契约不许再提它——
    # 留着就是让模型去找一个根本不存在、也不该存在的文件。
    assert "00_baseline" not in got


def test_imported_contract_for_an_external_database_says_so(tmp_path):
    """外部实例的契约（票 010-C 改写过）。

    旧版这里钉的是「不跑迁移、不要生成 DDL」——那是 008 写下、010-B 沿用的语义，
    被票 010-C 推翻：现在平台会在客户的库上执行数据轨文件，只是记账落在平台侧。
    保留不变的是两件仍然成立的事实：**库是客户已有的**、**导入包里自带的历史迁移
    按已执行登记**（不能让模型以为补一个文件就能重建库）。
    """
    got = _imported(tmp_path, {**IMPORTED, "db_mode": "external"})
    assert "外部实例" in got
    assert "sqlchange/D<YYYYMMDD>_" in got                 # 现在可以改结构，走数据轨
    assert "执行记录记在平台侧" in got or "记在平台侧" in got
    assert "不要生成 DDL" not in got                        # 旧裁决不许悄悄回来


def test_imported_contract_states_the_declared_health_path(tmp_path):
    got = _imported(tmp_path)
    assert "/actuator/health" in got and "gateway" in got


def test_unknown_schema_still_injects_nothing(tmp_path):
    (tmp_path / "app.json").write_text(json.dumps({"schema": "zc-app/9", "slug": "x"}),
                                        encoding="utf-8")
    assert build_app_contract(tmp_path) is None


def test_missing_slug_still_injects_nothing(tmp_path):
    (tmp_path / "app.json").write_text(json.dumps({"schema": "zc-app/2"}), encoding="utf-8")
    assert build_app_contract(tmp_path) is None


def test_manifest_write_guard_covers_an_imported_workspace(tmp_path):
    """清单只读不是文案承诺：写保护由 deploy/guard 兜，这里钉它对 zc-app/2 同样生效。"""
    from app.deploy import guard
    _imported(tmp_path)
    assert guard.is_protected(tmp_path, "app.json") is True
    assert guard.is_protected(tmp_path, "deploy/dev-compose.yml") is True
    # 项目自己的文件不在保护区：AI 要能改业务代码
    assert guard.is_protected(tmp_path, "svc/gateway/pom.xml") is False
    # 读面只禁 deploy（凭据），app.json 可读——契约里也说了清单在哪
    assert guard.is_secret_read(tmp_path, "app.json") is False
    assert guard.is_secret_read(tmp_path, "deploy/.env") is True


def test_contract_carries_backend_test_infra_clause(tmp_path):
    """B 票（存量回填走契约）：三栈各自补什么都要点名到文件级。

    「工程没有测试基建」是绝大多数存量应用的真实现状——模板改动只惠及新建应用，
    这一条是让 Agent 在被改的那个应用里就地补齐的唯一出口。
    """
    for stack, kw in (("vue3-fastapi", "requirements-dev.txt"),
                      ("vue3-node", "vitest"),
                      ("vue3-springboot", "src/test/java")):
        c = _contract(tmp_path, {**VALID_META, "stack": stack})
        assert "backend_test" in c, stack
        assert kw in c, (stack, kw)
        assert "run_shell 硬跑" in c, stack          # 反向钉：不许退回那个只读工作区的沙箱
        assert "migrate" in c or "结构轨" in c, stack  # 说清测的是真实库


def test_static_contract_keeps_verification_but_not_backend_obligation(tmp_path):
    c = _contract(tmp_path, META_STATIC)
    assert "backend_test" in c and "没有后端" in c
    assert "requirements-dev.txt" not in c and "src/test/java" not in c


def test_imported_contract_says_backend_test_does_not_cover_it(tmp_path):
    """导入工程：预设不覆盖，且不许为了跑测试改用户资产（工程文件是用户的）。"""
    c = _contract(tmp_path, IMPORTED)
    assert "导入工程不在覆盖范围" in c
    assert "不要为了跑测试往别人工程里新增平台约定" in c
    assert "requirements-dev.txt" not in c and "vitest" not in c


# ==== 前端测试档与用例义务条款（规格 2026-12-24 US-22，ADR-0098）====

def test_contract_carries_the_frontend_test_clause_and_mobile_exception(tmp_path):
    """后端栈的契约 4) 段：前端改动跑 frontend_test、缺基建怎么补、移动 uni-app 不在覆盖内。

    这三句是模型决定「改完前端该做什么」的唯一来源——漏一句就会出现「界面改了只开预览页
    看一眼」的旧形状（软催只在收口前兜一次，补不回来契约没教它的事）。
    """
    c = _contract(tmp_path, META_NODE)
    assert "frontend_test" in c and "frontend/src/" in c and "vitest" in c
    assert "frontend/mobile/" in c and "不在 `run_check` 覆盖内" in c
    assert "二选一即算验过" in c


def test_static_contract_carries_both_frontend_presets(tmp_path):
    """static 栈没有 backend_test：契约要把 typecheck + frontend_test 双档讲全并给补基建指引。"""
    c = _contract(tmp_path, META_STATIC)
    assert "frontend_typecheck" in c and "frontend_test" in c
    assert "vitest" in c and "*.spec.js" in c
    assert "backend_test" not in c.replace("没有 `backend_test` 预设", "")


def test_imported_contract_still_says_presets_do_not_cover_imported(tmp_path):
    """导入工程的豁免口径不变：预设按平台栈写死，导入工程不在覆盖范围内。"""
    got = _imported(tmp_path)
    assert "导入工程不在覆盖范围内" in got
