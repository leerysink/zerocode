# 前端测试档、用例义务软催与测试账本

应用的可观测验证在 ADR-0095 之后只有后端有 `backend_test`：前端一档只有 `vue-tsc` / `vite build`，
模板不带动任何前端测试件，界面类改动的验收面仍只剩「打开预览页看渲染」；基础规则 12 只要求
「至少一次真实信号」，`backend_compile` + `preview_logs` 也算数，模型自然走便宜路径。`run_check`
的结果只回给模型、不落库，用户在界面上看不到这个应用有没有用例、最近跑没跑过、结果如何。

## 决定

- **`run_check` 新增第四档 `frontend_test`**：命令平台写死（`npm install … && npm test`，vitest 组件
  测试），不连库，保持 `--no-deps`；前置判定与 `backend_test` 同口径——缺 `test` 脚本或没有 spec
  文件就拒跑不空跑。
- **前端模板补 vitest 样板**：5 个栈的 `frontend/` 加 vitest（钉 2.x，与 node 后端档同因 Node 20）
  + `@vue/test-utils` + `happy-dom` 与一条组件用例样板；移动栈 `frontend/mobile/`（uni-app）不覆盖，
  契约注明。
- **用例义务写进契约与规则 12，按栈判定**：改过 `backend/` 源码要求 `backend_test`，改过
  `frontend/src` 源码要求 `frontend_test`；满足条件二选一——本轮跑过该栈测试档，或该栈新增/修改过
  用例文件。判定沿用本轮（同一 run）记账口径；未满足注入一次催词，点名缺哪一栈、该补在哪（软催，
  催满放行但要求写明未验原因）。**不是收口硬闸**。
- **测试账本**：新表记每次 `backend_test` / `frontend_test` 运行（app_id、preset、passed、
  exit_code、duration、tested_at、工程源码指纹、输出尾段），旁路落库；只读，不提供手动触发按钮。
- **测试徽章**：应用卡片标题栏加 tag，前后端分列（通过/失败/未跑/已过期）；「已过期」= 最近一次
  测试后工程源码指纹变过；hover 看时间与过期提示。历史明细走查询 API，不新增页面/弹框。
- 存量应用与导入应用不在本轮范围：模板改动只惠及新建应用；导入应用本就不在 `run_check` 覆盖内。

## 备选方案

- **Playwright E2E 跑真栈**（或 vitest + e2e 双轨）：否决——浏览器依赖/镜像、与 dev 栈耦合、分钟级
  更贵且脆；交互路径走查继续由 Agent 的 `browser_step` / `preview_page` 工具承担。
- **用例义务做硬闸**（不改行为面就没用例不让收口）：否决——会拦下「先讲方案别动手」与纯读代码
  会话；与 ADR-0095 的软催取向一致，宁可催一次 + 要求如实说明。
- **账本带「运行测试」按钮**：否决——触发仍需走 Agent 执行器（并发/超时/权限），量不成比例；
  首版只读账本 + 徽章。
- **四档全记**（含 typecheck / compile）：否决——非测试档参考价值低、表增长快。
- **从 `agent_tool_metric` 推导**：否决——无 app 外键、输出不保真、会话删除即失联。

## 后果

- 界面类改动从「只能看预览页」变成有一条可跑的组件用例档；但 vitest 组件测试不覆盖真实接口
  往返与浏览器交互，这两类仍靠 `browser_step` / `preview_page`。
- 新建应用首次 `frontend_test` 要 `npm install` + 装 vitest 依赖，容器冷启动分钟级，与
  `backend_test` 的等待成本同量级。
- 「已过期」判定需在运行时记录工程源码指纹、读徽章时比对；指纹的取样范围与成本见 spec。
- 验收边界：`frontend_test` 本轮只在 fastapi 栈真容器验通 + 账本/徽章浏览器走查；`springboot
  mvn test` 与 `node npm test` 两个至今未在真容器跑过的 `backend_test` 档另列后续票，不卡本轮收口。
