# 2026-12-18 自定义组件引擎（外部组件开放清单外中间件）

grill 共识 2026-12-18；术语见 CONTEXT「自定义组件引擎」「外部组件」；决策记录见
`docs/adr/0092-custom-component-engine-placeholder-only.md`。

## 1. 问题陈述

外部组件（`app.json` 的 `comps`）的引擎是写死枚举：后端
[components.py:17](/app/deploy/components.py) `COMP_ENGINES`、前端
[importForm.js:255](/frontend/src/utils/importForm.js) `COMP_ENGINES`，只有
rabbitmq / kafka / elasticsearch / mongodb 四个。清单外中间件（Ollama、RocketMQ、MinIO、
Redis 做非库用途等）导入后平台不认识：应用按默认值连 `localhost`（容器里 localhost 是它
自己）——起栈全绿、业务报错，与 ADR-0090 背景描述同款。使用者不想每遇一种新中间件就等
平台内置支持。

系统的占位符族（`${ZC_<组件名>_…}`）、凭据命名空间（kind=组件名）、TCP 预检、口令拒绝
本就按**组件名**走，与引擎无关。引擎只影响三件事：默认端口、隔离单位字段、Spring 标准
键自动注入。把引擎从布尔枚举改成两档制，改动面收敛在三处单点。

## 2. 方案概述（接缝）

引擎两档制：**内置引擎**（现有四引擎，全套判据与注入不变）+ **自定义引擎**（使用者
登记的任意标识，只发占位符四件 + 凭据管理 + TCP 预检 + 同实例告警）。应用侧接线由
服务清单环境变量引用占位符完成——这条链现状已通（`compose_imported._zc_map` 把
`_comp_placeholders` 并进同一张表，`_resolve` 解析服务 env 里的 `${ZC_*}`）。

落点（全部是既有单点，无新缝）：

| 层 | 文件 | 改动 |
|----|------|------|
| 后端判据 | `app/deploy/components.py` | 放行合法自定义标识；新增标识形状校验；`component_warnings` 增自定义同实例告警分支；自定义引擎 port 两侧必填 |
| 后端渲染 | `app/deploy/compose_imported.py` | `_comp_placeholders` 的 URL 键从「无条件进表」改为「引擎有已知 URL 形状才进表」（自定义引擎不发） |
| 前端表单 | `frontend/src/utils/importForm.js` | `COMP_ENGINES` 增「自定义」项；`engineOf` 未知值回退改自定义形状描述；`emptyCompConn`/payload 适配 |
| 前端视图 | `ExternalComponentsModal.vue`、`ImportWizard.vue` | 下拉增「自定义」选项 + 引擎标识输入框（选中时显示）；占位符提示只列四件 |

零改动（现状已满足）：`auto_comp_env`（if/elif 落空分支 → 自定义零注入）、
`allowed_keys`（未知引擎 → BASE_KEYS）、`conn_key_problems` 共用判据、凭据 kind=组件名、
失败回滚 `forget_cred(kind=…)`、预检 `probe_all_components`（引擎只影响默认端口回退）、
前端浅校验 `compProblems`（不含引擎枚举）。

## 3. 用户故事

- **US-1 自定义引擎登记**：应用页 / 导入向导组件区块选「自定义」→ 填引擎标识（如
  `ollama`）→ 两侧填 host / port / user / password（端口必填）→ 校验通过，
  `comps` 落盘 `engine: "ollama"`；PUT `/api/apps/{id}/components` 端到端可走通。
- **US-2 标识形状拦**：引擎标识空、大写或符号开头、含空格/斜杠、超 32 字符 → 拦下，
  文案点名非法处并给合法形状（小写字母开头的小写标识符段）。
- **US-3 内置名照内置**：引擎填内置名（如 `rabbitmq`）→ 按内置引擎全套判据处理（含
  vhost 隔离硬校验），不拦、不降档。撞名即内置，检查只会更强。
- **US-4 占位符四件**：服务清单 env 引用 `${ZC_<组件名>_HOST|PORT|USER|PASSWORD}` →
  渲染为该侧容器视角真值（PASSWORD 指向 `.env` 的组件口令键，真值不进清单）。
- **US-5 URL 不发**：`${ZC_<组件名>_URL}` 对自定义引擎不在占位符表 → 渲染当场报
  「不认识的平台占位符」并列出可用占位符，不渲染空串。
- **US-6 自动注入落空**：自定义引擎不产生任何 `SPRING_*` 自动键；清单显式声明的同名键
  优先的现有规则不变。
- **US-7 同实例只告警**：自定义引擎 dev/prod 同 host:port → 不拦，返回告警文案
  （平台不了解该引擎的隔离能力，请自行确认预览期读写不会进生产数据）。
- **US-8 dev/prod 引擎一致**：两侧引擎标识不一致 → 拦（现有判据对任意引擎字符串泛化
  适用，零改动，钉测试）。
- **US-9 白名单红线**：自定义引擎连接描述含口令形态键 → 拒（文案不回显值）；内置隔离
  字段名（vhost / database / index_prefix）对自定义引擎不是合法键 → 拒。
- **US-10 预检**：`probe-components` 对自定义引擎走两侧 × 两环境 TCP 级；端口缺失或
  非法按现有文案（自定义引擎无默认端口可回退）。
- **US-11 凭据与回滚**：自定义引擎组件的口令照常登记 `ZC_COMP_<组件名>_<ENV>_PASSWORD`、
  进 `deploy/.env`、失败回滚 `forget_cred(kind=组件名)`——机制零改动，钉一条自定义路径。
- **US-12 前端回显**：打开已保存自定义引擎组件 → 下拉显示「自定义」，引擎标识与端口
  回填；切换引擎仍按现状重填两侧（不新增保留承诺）。
- **US-13 存量零感知**：未声明 comps 的应用与内置四引擎行为完全不变；既有测试零改动
  全绿（`test_import_components.py` 的 redis 用例除外，见 §5）。

## 4. 已定决策

用户拍板（grill 2026-12-18）：

1. **义项2**：自定义引擎只发占位符与凭据管理，不做 Spring 自动注入；不做组件级键模板。
2. **隔离只告警**（学 ES 档）：平台不了解自定义引擎的隔离语义，硬拦制造假阳性且无豁免
   途径（不像 ES 能把索引前缀写进连接描述）。
3. **URL 不发**：不发比发错诚实；引用了缺的键当场报错好过渲染空串静默流进应用。
4. **应用内临时填**：不做平台级引擎资产与管理面，每个应用各自登记。

我拍板（可否决，已在共识确认）：

5. 内置四引擎行为完全不变，存量应用零感知零迁移。
6. 引擎标识形状约束：`^[a-z][a-z0-9_-]{0,31}$`；填内置名即按内置引擎处理（修正共识
   第 2 条「防伪装」表述：撞名即内置，检查更强，无需拦）。
7. 「默认端口」仅作表单预填（不落盘）；校验面自定义引擎 **port 两侧必填**（新增）——
   无默认端口可回退时，缺端口会在预检（探 0 端口）与渲染（PORT 空串）处变成含糊失败，
   不如在校验面一次说清。
8. AI 契约不动：自定义引擎信息随 comps 清单对 AI 同路可见。
9. 文档：本 spec + ADR-0092；CONTEXT 术语已写。

## 5. 测试决策（接缝）

- **主缝（后端纯函数，最高）**：`components.component_problems` / `component_warnings`
  ——US-2/3/7/8/9 全部判据在此测，不连库，与清单校验/创建前校验共用。
- **渲染缝**：`_comp_placeholders` + `_resolve` ——US-4/5/6（`auto_comp_env` 零注入
  也在该层钉住）。
- **API 集成缝**：PUT `/api/apps/{id}/components` 收一个自定义引擎端到端一条
  （放行 + 落盘 + 回读）。
- **预检缝 / 凭据缝**：`probe_all_components`、凭据登记与回滚各一条
  （US-10/11，参照既有 test_cred_namespace 形状）。
- **前端缝**：`importForm.js` 纯函数（自定义项、`engineOf` 回退、`emptyCompConn`）+
  `ExternalComponentsModal` 组件测试（自定义入口、回显）。
- **变异钉子**：对「自定义放行」与「同实例告警」各做一次变异（删守卫 / 删告警分支）
  确认对应测试变红——防「纯函数有测试 ≠ 被调用」的历史假绿。
- **既有用例更新**：`tests/test_import_components.py:50` redis 从「引擎不认识」翻转为
  「作为自定义引擎放行」；`:88`（`sneaky` 非法标识）保留仍拦。

## 6. 明确不做

- 组件级键模板 / Spring 标准键自动注入（义项3）
- 平台级引擎资产与管理面（义项3 的入口形态）
- 自定义引擎的 URL 占位符（任何形状，含 host:port）
- 隔离单位字段声明（记为未来可加，本次不做）
- 协议级 / 凭据级预检（仍 TCP 级，文案不承诺）
- 内置清单扩充（义项1）
- 外接配置中心（CONTEXT 既有口径不动）

## 7. 补充说明

- `engineOf` 回退 `|| COMP_ENGINES[0]` 是隐患点：已保存自定义引擎打开会被错渲染成
  RabbitMQ（冒出 vhost 输入框、端口预填 5672）。必须改为返回自定义形状描述，本次一并修。
- URL 键发放条件改变只影响自定义引擎：kafka 的 `host:port`（bootstrap）是已知形状，
  保留。
- 自定义引擎标识只进清单与校验，不进环境变量名、不进凭据键（凭据 kind=组件名），
  形状约束是防含糊，非安全边界。
- 「默认端口」预填不落盘：下次打开不记得预填值，属可接受简化（端口本身已落盘）。
