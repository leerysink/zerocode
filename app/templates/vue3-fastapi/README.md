# {{APP_NAME}}

zerocode 应用（小型 · Vue3 + FastAPI）。

- 本机访问（dev 预览）：http://localhost:{{DEV_PORT}}
- 数据库：dev = {{DEV_DB}}，prod = {{PROD_DB}}（由平台自动供给，连接串走环境变量 `DATABASE_URL`，代码里不写口令）

## 后端分层（加接口照这个形状）

- `app/main.py` —— 装配：FastAPI 实例、health、启动 banner、`BizError` 的统一翻译。不放业务。
- `app/routes/` —— HTTP 边界：pydantic 入参模型（形状校验在这里挡）与状态码，只调 service。
- `app/services/` —— 业务规则：语义校验（trim 后是否为空）、编排数据访问、把「查不到」翻成 404。不 import FastAPI、不写 SQL。
- `app/repositories/` —— SQL 只住这里（具名参数），行→字典；表结构权威见 `schema/schema.sql`。
- `app/core/` —— 连接（`db.py`，engine/Session 全工程只有这一个入口）与业务错误（`errors.py`）。

测试在 `backend/tests/`：`run_check(preset=backend_test)` 跑的就是它——先重放结构轨与数据轨，
测的是真实库上的真实行为。`tests/test_notes_api.py` 走完整 HTTP 入口，`tests/test_notes_service.py`
只验规则本身（repository 替成探针，不连库）。
前端在 `frontend/src/`（`*.spec.js`，vitest + happy-dom，接口用 `vi.mock` 挡住）：
`run_check(preset=frontend_test)` 跑的就是它（与 `npm test` 同一条命令）；`App.spec.js` 是样板。

## 变更纪律

- 改表结构 = 编辑 `schema/schema.sql` 的目标态；补列写法红线见 `schema/README.md`。
- 数据变更（种子/回填/刷值）写 `sqlchange/D<日期>_<序号>_<说明>.sql`，**只追加**：已应用到库的
  文件**不得修改也不得删除**（平台按相对路径 + 校验和记账，改了会被拒启动预览）。
- 需要改列类型/拆表/删列时**分两个版本两步走**：第一版加新列并双写，第二版迁数据后删旧列。
- 上架到应用商店后，本应用的迁移序列就是其他实例的升级基线，破坏性变更未走两步会让订阅实例无法升级。
- `deploy/` 目录由 zerocode 平台生成与管理，请勿手改。
