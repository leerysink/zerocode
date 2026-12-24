# 收口前的可观测验证补催与 backend_test 自检档

Agent 的验收面此前只有两个预设：`frontend_typecheck` 与 `backend_compile`——后者 Java 走
`mvn -DskipTests compile`、Python 走 `python -m compileall`（连 import 都不做）。提示词全文
从没出现过「写测试/跑测试」，`<app_checks>` 还明说「结果只作参考，不是发布闸门」。于是智能体
能自证的只有「编译过 + 预览起得来」，而这个反馈面天然把改动推向表层：加一张表格一个弹窗就能拿到
「通过」，改数据模型、抽公共层、收权限边界却不带来任何正向信号。

三套脚手架也不带测试基建（`vue3-fastapi` 后端只有 `main.py` 与 `__init__.py`），模型即便想测
也无处可跑；`run_shell` 是工作区只读、无库凭据的沙箱，替不了这条通道。

## 决定

- **`run_check` 新增第三档 `backend_test`**，命令仍由平台按栈写死（ADR-0046 的白名单机制不变，
  模型只能选 preset）：fastapi `python -m pytest -q`、node `npm test`、springboot `mvn -B test`。
- **这一档去掉 `--no-deps`**：compose run 会按 `depends_on` 先把 migrate 跑到
  `service_completed_successfully`，测试容器面对的是重放过结构轨与数据轨的真实 dev 库
  （连接串本来就在渲染进 compose 的 `environment` 里）。编译与类型检查两档保持 `--no-deps`。
- **缺测试基建时拒跑，不空跑**：surefire 零用例是 BUILD SUCCESS、pytest 零用例是退出码 5，
  前者会把「什么都没测」报成一个绿。前置判定落在起容器之前，错误信息点名缺哪一样文件。
- **三套模板随附最小测试基建**：fastapi 加 `requirements-dev.txt` + `pytest.ini` +
  `tests/test_notes_api.py`；node 加 vitest 与 `src/notes.test.ts`；springboot 加
  `src/test/java/.../DataScopeResolverTest.java`。vitest 钉 2.x——5.x 要求 Node 22+，
  而本栈 dev 容器是 `node:20-alpine`。
- **提示词侧**：基础规则 5 从「完整可运行」一句扩成五条可判定的深浅要求（追调用链、定位到
  产生点、分层落位、边界与失败路径、按证据抽象），新增规则 12 要求收口前留一次可观测证据。
- **loop 侧是软催不是硬闸**（`_VERIFY_NUDGE_RETRIES = 1`）：应用工作区里本轮落盘改过文件、
  且最后一次写之后没有任何观测类调用（`run_check` / `db_query` / `db_schema` / `preview_logs` /
  `preview_page` / `browser_step`），就注入一次平台提示；催满仍坚持收尾就放行。非应用工作区
  不催（没挂 run_check），只读问答不催（没有写工具），只读代码后交付方案不催。
  只给一次而非两次：每催一趟是一轮分钟级容器，代价与清单补催不同形。
- **存量应用靠契约回填，不靠迁移**：契约 4) 追加测试基建条款，让 Agent 在被改的那个应用里就地补齐；
  模板改动只惠及新建应用。导入应用（`zc-app/2`）明确写「`run_check` 预设不覆盖导入工程」，
  并禁止为跑测试往别人工程里新增平台约定。

## 备选方案

- **硬闸（写过没验过就不让收口）**：否决——会把用户「先讲方案别动手」和纯读代码的会话一起拦下，
  而验证本身是分钟级容器，拦死等于替用户决定这几分钟花不花。
- **拆成 `backend_test` 与 `backend_test_db` 两档**：否决——纯单测在带 migrate 的环境里同样能跑，
  两档只是把「要不要真连库」的选择丢回模型，而这个选择权本来就该在平台。
- **允许模型传测试命令**：ADR-0046 已论证命令面外溢的代价（注入面与不可审计），不重开。
- **写脚本批量给 `apps/` 下的存量应用补测试文件**：与「导入包工程文件是用户资产」原则相冲，
  且平台应用与导入应用得分两套判据，收益不抵风险。

## 后果

- 改后端的最小闭环从「编译过」变成「用例过」，且模板用例本身就在钉各栈红线：SQL 参数化、
  部门数据范围的越权与 fail-closed、入参边界校验、写入读回的真实落库。
- 已接受的代价：`backend_test` 要等 migrate 与依赖安装，比编译档慢一档（超时预算单独给到 1800s）；
  导入应用仍不在覆盖范围内；`run_shell` 依旧不能替它。
- 记账口径：写与验的先后只按**本次 run** 算，先验后写会把验证清零——跨 run 累积会让上一轮的自检
  给这一轮的改动背书，正是这道闸要防的那类假绿。
- IM 私聊运行同受此闸约束（同一 AgentRunner）：全量 pytest 暴露出三个 IM 夹具的剧本只有
  「写文件→答完」两轮，补催后剧本无词即 `pop from empty list`，「任务完成」回执不再发出。
  夹具各补一轮「核对改动面」的应答后收口——这不是测试妥协：真实模型被催后要么去验证、
  要么说明理由，剧本缺的正是这一轮。
- 验证边界：fastapi 那条已在真实 PostgreSQL 上用渲染后的模板连跑两轮通过（含清理，不留测试垃圾行）；
  springboot 的 `mvn test` 与 node 的 `npm test` 两条只做过静态对账与 vitest 版本核实，
  **未在真容器里跑过**。
