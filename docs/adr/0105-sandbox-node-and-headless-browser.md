# 0105 沙箱镜像扩入 Node.js 与 Playwright headless Chromium：渲染断言能力与边界

- 状态：Accepted
- 日期：2026-12-30
- 关联：ADR-0056（沙箱）、ADR-0066（沙箱工作台；本 ADR 修订其「不预留其他语言运行时」与镜像内容）、
  ADR-0031（browser sidecar 隔离范式）、ADR-0072（镜像快照名单）；`CONTEXT.md`「Python 沙箱」「沙箱依赖安装」

## 背景

沙箱里没有 JS 引擎也没有浏览器：Agent 生成的静态 HTML/前端页面只能做结构校验（XML 解析、正则、
手写分词器），「渲染与真实点击效果」亲自验证不了，只能列几条交互请用户自己去浏览器点。典型现场：
Agent 给一个项目管理看板 HTML 补了数据与交互，验证段明说「沙箱里没有浏览器，也没有 JS 引擎
（node、chromium 都没有）」并请用户手验。

平台已有 browser sidecar（playwright + chromium，1.94GB 镜像）与 preview_page / browser_open /
browser_step 工具链，但它只服务「运行中的应用 dev 预览 / 公网地址」：没有访问工作区文件的通道，
且 ADR-0066 明确否决了与沙箱合并（私网访问权与脚本隔离只能二选一）。

## 决定

- **沙箱镜像预装 Node.js + npm**（Debian 包，大版本对齐 app 模板的 node:20）：可跑 `node`、`npm`、
  `npx vitest` 这类 JS 逻辑验证。
- **预装 Playwright（`playwright==1.64.1`，与 browser 镜像同版本钉死）+ Chromium headless shell**：
  `playwright install --with-deps --only-shell chromium`——只装无头 shell，省掉 full chromium
  约 400MB；`PLAYWRIGHT_BROWSERS_PATH=/ms-playwright` 与 browser 镜像同布局（含 wqy-zenhei 中文字体）。
- **Chromium 下载源沿用 `PLAYWRIGHT_DOWNLOAD_HOST`**（默认 npmmirror）：交付 compose 的
  `sandbox-image` build args 透传同款三级取值（与 browser 服务同源）。
- **`_sandbox_argv` 加 `--shm-size 512m`**：与 browser sidecar 的 `/dev/shm:size=512m` 对齐
  （Docker 默认 64m）；其余资源上限不动（1g / 1 cpu / 256 pids——sidecar 同参数已在跑 chromium）。
- **npm 换源透传**：平台环境里有 `ZEROCODE_NPM_REGISTRY` 时给沙箱容器注 `NPM_CONFIG_REGISTRY`
  （与 `_pypi_env` → `PIP_INDEX_URL` 同款；消费方是预装后的 npm）。
- **提示词（`build_python_prompt`）同步教口径与边界**：可用 node/npm 与 Playwright；页面走 `file://`
  或公网 URL；`npm install` 装 `/tmp`（`/scratch` 100MB 上限会被 node_modules 撞穿）；截图是二进制
  产物、模型看不到（断言读 DOM/console），给人看走 `import_artifact`。

## 边界（明确不做）

- **loopback 例外不开**：egress nft 规则把 `127.0.0.0/8` 一并 drop（`internal_networks()` 实测含它），
  沙箱内 `python -m http.server` + chromium 访问 `127.0.0.1` 不通。单文件 `file://` 不依赖网络，够覆盖
  生成 HTML 的验证场景；「起本地 server 再点」要 lo 例外 + 安全规则评审，另议。
- **不能替代 browser sidecar**：沙箱 chromium 同样访问不到应用 dev 预览/宿主（私网照样被 nft 拒，
  ADR-0066 既定边界）。验证运行中的应用页面仍是 preview_page / browser_open / browser_step 的事。
- **不装 full chromium**（`--only-shell`）：沙箱只跑无头渲染。
- **不引入 cairosvg 等 SVG 转换依赖**。

## 备选方案

- **只装 node**：+约 150–300MB，解决 JS 逻辑级验证；不做布局渲染与真点击，且与 run_check
  frontend_test（app dev-compose 里 node:20-alpine 跑 vitest）重叠大。被否：本轮的痛点是渲染。
- **node + full chromium（--with-deps 全量）**：多约 400MB，无消费场景。被否。
- **改 browser sidecar 加「渲工作区单文件」工具**：0 新镜像，但在有 host-gateway 访问权的浏览器里
  跑任意 Agent HTML = 给私网开 SSRF 口子，与 ADR-0066 否决合并的理由直接冲突。被否。
- **egress 放行 loopback 以支持沙箱内本地 server**：本轮不做（见边界）；安全面虽只是 netns 本地，
  但要改规则 + 等价性比对测试，需求未证实。

## 后果

- **镜像与交付包变重（明确接受的取舍）**：sandbox 镜像 588MB → **2.09GB**（实测；apt 层
  nodejs/npm +342MB——Debian 的 npm 依赖树就有 204 个包，playwright pip 层 +156MB，
  headless shell 及系统依赖层 +632MB）；`--images` 快照 tar 同步变大（BUILT_IMAGE_REFS 含
  zerocode-sandbox:demo）；无快照部署机 Step7 构建多下载一份 headless shell（npmmirror，
  可用 PLAYWRIGHT_DOWNLOAD_HOST 换源）。
- **安全面不扩大**：沙箱本就支持任意代码执行（run_shell 任意 argv），加浏览器/JS 运行时不是新执行面；
  Chromium 以非 root（1000）在容器内跑（沿 browser sidecar 的 --no-sandbox 姿态）；egress 仍仅公网。
- **QA 离线档（qa_run_python，--network none / 60s / 32MB）不受功能影响**，只是同一镜像更胖。
- CONTEXT「Python 沙箱」的「不预留其他语言运行时」口径修订；「沙箱依赖安装」的预装清单补 node/npm。
- 测试新增：argv 的 `--shm-size`、npm 换源透传正反两例、提示词口径与反向断言、compose 透传
  PLAYWRIGHT_DOWNLOAD_HOST、仓库 Dockerfile/requirements 事实核对（playwright 版本与 browser 同钉）。
