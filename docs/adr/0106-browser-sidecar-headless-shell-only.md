# 0106 浏览器 sidecar 镜像改只装 Chromium headless shell（--only-shell）

- 状态：Accepted
- 日期：2026-12-30
- 关联：ADR-0031（sidecar 隔离，镜像内容沿革）、ADR-0105（沙箱镜像同一选项）、
  `CONTEXT.md`「浏览器 sidecar」

## 背景

browser sidecar 镜像 1.94GB，`playwright install --with-deps chromium` 层 1.06GB 里同时装了
full chromium（约 403MB）与 chromium-headless-shell（约 273MB）。sidecar 唯一启动方式是
`chromium.launch(headless=True, ...)`（browser/app.py），Playwright 1.49+ 的无头模式默认选
chromium-headless-shell 二进制——full chromium 在这套服务里从不上场。沙箱镜像扩浏览器时已用
`--only-shell` 省掉这份重复（ADR-0105）。

## 决定

- `browser/Dockerfile` 改为 `playwright install --with-deps --only-shell chromium`：只装 headless
  shell 与 ffmpeg；其余不动（基础镜像代号钉死、playwright==1.64.1 与 sandbox 同钉、下载源
  PLAYWRIGHT_DOWNLOAD_HOST、uid 10001、依赖层与 COPY 白名单）。
- 镜像体积实测 1.94GB → **1.33GB**（-610MB；`/ms-playwright` 从 681MB 缩到 278MB，full chromium
  403MB 与只为它装的那批系统依赖一起去掉）。

## 边界

- 不改变工具面、端点、安全闸、资源配额与交互/渲染语义。
- 不保留 headed 路径：将来若要做有头走查或 `channel="chromium"` 的 headless，必须去掉
  `--only-shell` 重建镜像。

## 备选方案

- 维持全量 chromium：多约 400MB 镜像与交付快照（`zerocode-browser:demo` 在 BUILT_IMAGE_REFS 里，
  `--images` 包同步变大），换不到任何能力。被否。

## 后果

- 交付快照 tar 与部署机 browser 镜像构建的体积/下载量同减约 610MB（下载产物从两件
  — 403MB full chromium + 273MB headless shell — 变一件）。
- 回归面：`tests/test_browser_*` 为纯单测不依赖二进制；本轮用新镜像按 compose 同款围栏
  （read_only / tmpfs / cap_drop / no-new-privileges / 1g / 1cpu / 256 pids）跑通真实 sidecar 冒烟：
  healthz、`/inspect`（device=iPhone 14 设备模拟，截图 1170×1991）、`/sessions` 开→step 点击→
  截图→关、交互元素清单（password 标 sensitive），并确认实际进程是 chrome-headless-shell。
- 新增事实核对测试把 `--only-shell` 钉在 browser/Dockerfile（与沙箱那条同款）。
