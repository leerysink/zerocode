# 平台小栈模板的后端分层样板（fastapi / node）

ADR-0095 的诊断续篇：生成应用的「后端结构深度」上限由脚手架决定——AI 写新接口时抄的是
模板里最近的样板。三栈里 `vue3-springboot` 自带完整分层（controller / dto / entity / mapper /
security / service / vo），而 `vue3-fastapi` 后端只有 `main.py` + `__init__.py`（SQL 直接写在
路由函数里），`vue3-node` 只有 `index.ts` + `db.ts` + `routes/notes.ts`（业务与 SQL 内联在路由）。
于是同一平台出来的应用，springboot 线有样学样有层次，fastapi / node 线每次现场即兴，
几轮之后就长成「route 里堆 SQL」。

## 决定

- **`vue3-fastapi` 模板重排为四层**：`app/routes/`（HTTP 边界：pydantic 入参模型、路径参数类型、
  状态码，只调 service）→ `app/services/`（业务规则与语义校验：trim、列宽、「查不到」翻 404；
  不 import FastAPI、不写 SQL）→ `app/repositories/`（SQL 唯一居所，具名参数，行→字典）；
  `app/core/` 收连接（`db.py`，engine/Session 全工程唯一入口）与业务错误（`errors.py` 的
  `BizError`）。`main.py` 只剩装配 + health + 启动 banner + `BizError` 的统一翻译
  （启动 banner 的文本形状被 `test_scaffold` 钉着，原样保留）。
- **`vue3-node` 模板重排为三层 + 独立错误出口**：`src/routes/`（把 unknown 归一成字符串、
  校验路径参数形状、定状态码）→ `src/services/`（语义校验与编排）→
  `src/repositories/`（SQL，`$1/$2` 参数化红线不因搬家松动）；`src/errors.ts` 收 `AppError`
  与 `toHttpError`——错误到 HTTP 形状的映射全工程只有这一份，index.ts 的中间件与
  测试替身共用它。
- **每层职责写在各层模块的 docstring 里**：模板教「往哪放」靠的是样板自身的注释，
  不是另一份说明书。
- **测试样板跟着分层走**：fastapi 拆成 `tests/test_notes_api.py`（走完整 HTTP 入口连真实库）与
  `tests/test_notes_service.py`（repository 替成探针，只验规则）；node 的 `src/notes.test.ts`
  探针替的是 repository 依赖的 db.js，路由 → service → repository 全链照跑。
- **红线随代码搬家**：node 的 `$1` 参数化断言从 `routes/notes.ts` 挪到 `repositories/notes.ts`，
  拼接形态禁令升级为扫整棵 `src/` 树；`test_small_stacks_template` 的形状清单补三个新文件。
- **契约点名职责**：fastapi 的分层条款作为基座 1) 目录条款的**无编号续段**（原因见后果）；
  node 以 11) 追加进栈专属段。README 目录段两栈同步改写。

## 备选方案

- **保持单文件骨架，靠契约文字教分层**：否决——AI 抄的是样板不是说明书，模板里没有的形状
  契约教不会（US-18「红线要长在样板上」的同一教训）。
- **照搬 springboot 的完整分层（dto/vo/entity/mapper）**：否决——demo_notes 只有一张表，
  七层套壳是仪式不是结构；两栈各取「边界 / 规则 / 数据」三层加统一错误出口，每层都有真实职责。
- **错误映射留在 index.ts 不抽 toHttpError**：否决——测试替身必须与生产同一份映射，
  否则 AppError→状态码的翻译改了测试也不会红。

## 后果

- 新建应用的第一个接口就有三层落位与统一错误形状；存量应用由契约续段引导在被改到的应用里就地分层。
- **fastapi 契约的分层条款刻意不编号**：`8)` 在 `test_contract` 里是「大型栈段落」的代理锚，
  fastapi 长出自己的 8) 会误红——短代理锚（`8)`、单字「纯」）都会被合法文本误伤，
  新增锚点时宁可指认完整短语。
- 已接受的代价：单表小业务也走三层，最小接口从 1 个文件变 3 个——这是刻意的：模板教的是
  「往哪放」，删层比加层容易。
- 验证边界：fastapi 渲染产物在真实 PostgreSQL 上连跑通过（10 用例，含 404 与纯空白两个新边界，
  两轮无残留数据）；node 栈 vitest 5 用例与全量 `tsc --noEmit`（strict + NodeNext，
  含测试文件）在本机带真实依赖实跑通过；两栈的 **docker 镜像内执行仍未做**，
  待下次真实创建应用时顺带验证。
