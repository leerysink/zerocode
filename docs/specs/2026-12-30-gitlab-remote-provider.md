# GitLab 远端仓库（含自建实例）：实例地址绑定令牌与自动识别

- 日期：2026-12-30
- 状态：共识已定（2026-12-30 grill 收口，决策记录见 ADR-0104）；待拆票实现
- 关联：ADR-0104（本规格的决策记录）、ADR-0103（远端仓库基线，被本规格扩展）、ADR-0099（工作区
  版本线）、ADR-0102（协作者 = 协作方）、ADR-0079（平台不修改导入项目文件）、ADR-0066（沙箱
  只读挂载）；规格 `docs/specs/2026-12-29-workspace-git-remote.md`（基线功能口径）；
  `CONTEXT.md`「远端仓库」「远端凭据」「GitLab 实例地址」「代建仓」「远端推送 / 远端拉取」

## 1. 结论摘要

基线（ADR-0103）的远端仓库只支持 Gitee / GitHub 两行用户级令牌，custom 主机强制二选一使用
Gitee / GitHub 令牌；自建 GitLab（含公司内网实例）不认这两家令牌，实际上完全用不了远端能力。
本规格新增第三个托管平台 **GitLab**，覆盖 gitlab.com 与任意自建实例，能力与 Gitee / GitHub
全量对齐；因为自建实例主机名不固定（可带 relative_url_root 子路径），GitLab 令牌按**单实例**与
「GitLab 实例地址」成对保存，绑定远端时按已存实例地址自动识别。

| 块 | 内容 | 核心约束 |
|---|---|---|
| 凭据扩展 | 用户级 GitLab 令牌 + 实例地址成对提交、成对验证；Fernet 加密沿用 | 单实例；明文永不落库、不回显、不进日志 |
| 实例识别 | 仓库 URL 主机 + 路径前缀匹配已存实例地址 → `provider=gitlab` | 不探测 API；不改 custom 主机逻辑 |
| 代建仓 | GitLab API 建仓（默认私有，可勾选公开，不含 internal） | 个人命名空间；失败不落任何配置 |
| 传输与编排 | 推送 / 拉取 / 状态 / 自动推零改动 | 传输层只吃 `用户名:令牌` Basic 头 |

**硬约束不变**：不配置远端（或不配 GitLab 令牌）时一切按原功能运行、不受影响；Gitee / GitHub
既有能力零回归。

## 2. 问题陈述

### 2.1 事实基线

- 实现现状（`app/services/git_remote.py`）：`PROVIDERS = ("gitee", "github")`；
  `verify_token` / `create_repo` 按 provider 分支硬编码 API 地址（gitee.com/api/v5、
  api.github.com）；`provider_of(url)` 只看主机名（gitee.com / github.com / 其它 custom）；
  `put_remote_config` 对 custom 主机强制 `auth_provider ∈ PROVIDERS`；令牌 key =
  `gitcred.<uid>.<provider>`，value = `{ciphertext, username, token_hint, updated_at}`。
- 前端：`SettingsView.vue` 的 `GIT_PROVIDERS` 两行（Gitee / GitHub）；`WorkbenchRemote.vue` 绑定
  表单的令牌单选两项 + 代建仓平台下拉两项；`utils/gitRemote.js` 的 `PROVIDER_LABELS` /
  `tokenProviderLabel` 两平台文案。
- 凭据命名空间：`app/deploy/creds.py::is_cred_key` 以 `*cred.` 前缀 + 两段判定，`gitcred.<uid>.gitlab`
  天然命中；`config_service.get_all` 已排除 `gitremote.` 前缀（不变）。
- 传输层：`workspace_git._auth_env` 只把 `用户名:令牌` 做 Basic 头经子进程环境注入，对平台无感。
- ADR-0103 明确留口：「如需第三行『其它托管』令牌，需先补设计再做」——ADR-0104 已补完设计。

### 2.2 为什么值得做

- 自建 GitLab 是团队常见的私有代码托管形态（内网实例、relative_url_root 子路径部署都可能出现）。
- 当前这些团队只能把自建 GitLab 仓绑定为 custom 主机，而 custom 只接受 Gitee / GitHub 令牌，
  推送必然鉴权失败——等于 GitLab 团队完全用不了版本线远端能力（异地备份、交接、带走代码）。

## 3. 方案总览

### 3.1 定位（在基线五条定位上扩展）

1. **GitLab 是第三个托管平台**：含 gitlab.com 与自建实例，验证 / 绑定 / 代建仓 / 推拉状态 /
   自动推全量对齐 Gitee / GitHub。
2. **令牌归属从「平台」扩为「平台 + 实例地址」**：GitLab 单实例——一个账号同时只有一份 GitLab
   令牌和一个实例地址；设置页 GitLab 卡 = 实例地址 + 令牌，成对提交、成对验证。
3. **识别沿用自动判定风格**：仓库 URL 主机 + 路径前缀落在已存实例地址之下即 `provider=gitlab`；
   不探测 API、绑定表单不加平台选择；custom 主机单选仍只 Gitee / GitHub。
4. **传输语义保守不变**：仅快进、绝不 force、推前扫描告警等基线口径原样适用 GitLab 远端。
5. **纯旁路不变**：未配置 GitLab 时零变化；远端 / 网络 / 密钥故障只回可读错误。

### 3.2 数据流

```
设置页 GitLab 卡：填实例地址（默认 https://gitlab.com）+ 令牌
  → GET {instance}/api/v4/user（PRIVATE-TOKEN 头）验证并取 username
  → Fernet 加密 → app_config 账户行 gitcred.<uid>.gitlab = {ciphertext, username, instance,
    token_hint, updated_at}
绑定远端：PUT /api/fs/git/remote {url}
  → URL 主机 + 路径前缀匹配当前实例地址（未配置时默认 https://gitlab.com）
  → provider=gitlab, auth_provider=gitlab（不匹配仍走原 gitee/github/custom 规则）
代建仓：POST {instance}/api/v4/projects（visibility=private|public, initialize_with_readme=false）
  → 返回 http_url_to_repo → 绑定（自动判为 gitlab）
推送 / 拉取 / 状态 / 自动推：沿用基线；凭据取 gitlab 令牌（Basic username:token 经环境注入）
```

## 4. 交付范围（功能口径）

### 4.1 远端凭据（GitLab 新增）

- `PROVIDERS` 扩为 `("gitee", "github", "gitlab")`；令牌 key = `gitcred.<uid>.gitlab`（命中
  `is_cred_key`）；value = `{ciphertext, username, instance, token_hint, updated_at}`
  （`instance` 归一化后的实例地址，非密文）。
- 设置页「Git 托管」增 GitLab 卡：**实例地址**输入框（未配置时预填 `https://gitlab.com`，已配置
  回显已存地址）+ 令牌密码框 + 保存 / 清除，沿用现有卡片形态与状态展示（已验证 / 用户名 / 掩码）。
- 实例地址校验与归一化（独立纯函数，供保存与识别共用）：
  - 仅 `https://`；拒绝 http、ssh / scp、URL 内嵌用户名口令（authority 含 `@`）、query、fragment、
    缺主机名；长度上限 500（同 `validate_remote_url`）。
  - 允许可选端口（netloc 原样保留）与**可选路径前缀**（覆盖 relative_url_root 子路径部署，如
    `https://example.com/gitlab`）；规范去掉尾部 `/`，scheme / host 小写。
- 保存语义（**实例地址与令牌成对**）：
  - 未配置（无已存 gitlab 行）：`instance` 与 `token` 都必填，成对验证后保存。
  - 已配置：`instance` 与已存一致且 `token` 留空 → **保留旧令牌、不重验**，直接返回现状；
    `instance` 变了且 `token` 留空 → 400 `invalid`「更换实例地址需重新填写令牌」；`token` 非空 →
    用提交的 `instance + token` 成对验证，通过后覆盖整行（新密文 / username / instance / hint /
    updated_at）。
  - 验证不过（令牌无效、网络不通）不保存（同基线）。
- 平台 API 验证：`GET {instance}/api/v4/user`，请求头 `PRIVATE-TOKEN: <token>` + `User-Agent`
  （**不进 URL 查询串**）；200 取响应 `username` 作账号名（推送 Basic 认证用户名）；缺失按
  「未取到账号信息」`auth` 错误。状态码映射沿用基线（401/403 → `auth`；其它 → `unknown` /
  网络分类）。
- 接口：`PUT /api/git/tokens` 请求体增可选 `instance` 字段（gitlab 用；gitee / github 忽略）；
  `GET /api/git/tokens` 响应增 `gitlab` 项且带 `instance`（未配置为 `null`），gitee / github
  响应形状不变；`DELETE /api/git/tokens?provider=gitlab` 可用。响应永不回显明文，同基线。
- 前端保存按钮：GitLab 卡在「实例地址非空且（令牌非空 或 已配置且实例地址未变）」时可点；实例
  地址一改、令牌框为空时给出「更换实例地址需重新填写令牌」提示。

### 4.2 平台 API（GitLab）

- `verify_token(provider, token, *, instance=None, transport=None)`：gitlab 分支要求归一化
  `instance`，请求 `{instance}/api/v4/user`（`PRIVATE-TOKEN` 头）。gitee / github 分支与调用
  签名不变（不传 `instance`），既有测试桩零改动。
- `create_repo(provider, token, name, *, instance=None, private=True, transport=None)`：gitlab
  分支请求 `POST {instance}/api/v4/projects`，头 `PRIVATE-TOKEN`，JSON
  `{name, visibility: "private"|"public", initialize_with_readme: false}`；**落个人命名空间**
  （不带 `namespace_id`）；成功（200/201）取 `http_url_to_repo`（兜底 `web_url + ".git"`）经
  `validate_remote_url` 返回；401/403 → `auth`；400/409（重名 / 名称不合规）→ `invalid`；网络
  异常按基线分类。
- `create_and_bind`：`provider=gitlab` 时从操作者已存 gitlab 凭据取 `instance` 调 `create_repo`，
  再 `put_remote_config` 绑定。
- `get_cred(sf, uid, "gitlab")` 返回值附带 `instance`（`username` / `token` 之外）；`workspace_git`
  只读 `username` / `token`，多出的键无害。

### 4.3 识别与绑定

- provider 判定（`put_remote_config` 保存 URL 时）：
  - 先按**操作者已存 GitLab 实例地址**匹配：未配置 gitlab 令牌行时默认 `https://gitlab.com`；
    仓库 URL 与实例地址 **netloc（host+端口）相同且路径落在实例路径前缀之下**（实例路径为空则
    任意路径；否则 path 等于前缀或以 `前缀/` 开头）→ `provider="gitlab"`、`auth_provider="gitlab"`。
  - 不匹配则按原规则：`gitee.com` → gitee、`github.com` → github、其它 → custom（仍强制
    `auth_provider ∈ {gitee, github}`，报错文案不变）。
  - 单实例互斥：实例地址改为自建后，`gitlab.com` 的 URL 不再自动判为 gitlab（按 custom 处理）；
    实例地址未改 / 未配置时为 `gitlab.com` 默认值。
  - 判定只读实例地址（明文 `instance` 字段），不要求令牌可解密。
- 绑定表单不变（radios 仍 Gitee / GitHub 两项；提示文案补一句「GitLab 实例按其已存实例地址自动
  识别」）；提交时后端自动判 `gitlab`。
- 存量配置不迁移：已存 `gitremote.*` 保持原 `provider` / `auth_provider`；重新保存 URL 即按新
  规则重判。
- 展示与文案：后端 `_TOKEN_LABELS` 增 `gitlab: "GitLab 令牌"`（推送 / 状态缺令牌提示用）；
  前端 `PROVIDER_LABELS` 增 `gitlab: "GitLab"`、`tokenProviderLabel` 增 gitlab → "GitLab 令牌"；
  `authLabel` 不变（仅 custom 展示令牌归属，gitlab 主机本身即令牌归属）。

### 4.4 代建仓（GitLab）

- 表单：托管平台下拉增 GitLab；选 GitLab 时用当前账号已配置的 GitLab 令牌 + 其已存实例地址调用
  建仓 API（不另填实例地址）；未配置 → 提示「请先在「设置 → Git 托管」配置 GitLab 令牌」。
- 仓库名派生、公开勾选框（**默认不勾 = 私有**）、只做「新建后绑定」、失败不落配置均沿用基线；
  GitLab 只 private / public 两档（不提供 internal）。
- 建成功返回 `http_url_to_repo` → `put_remote_config` 绑定 → 因 URL 落在已存实例之下自动判
  `provider=gitlab`。

### 4.5 推送 / 拉取 / 状态 / 自动推

- 编排与传输**零改动**（`workspace_git` 只吃 `用户名:令牌` Basic 头；`_cred_for_workspace` /
  `workspace_status` 按 `auth_provider` 取凭据的既有逻辑直接支持 gitlab）。
- 仅标签文案新增 GitLab（见 4.3）；错误分类、仅快进、绝不 force、推前扫描、自动推确认卡全部
  沿用基线口径。

### 4.6 权限、降级与不配置不受影响

- 权限同基线：所有者与协作者都可用自己的 GitLab 令牌配远端 / 推拉 / 代建仓；非成员 404；A 的
  令牌与实例地址对 B 不可见。
- 失败降级同基线：实例地址非法 / 令牌无效 / 网络不通只回可读错误（`code` + `detail`），不阻断
  对话、写盘、提交、回滚、预览与发布；解密失败按未配置处理提示重填。
- 未配置 GitLab 令牌、未绑定 gitlab 远端时，一切行为与现状一致；`/api/config` 与
  `/api/admin/config` 仍不外显 `gitcred.` / `gitremote.` 键。

## 5. 已定决策（2026-12-30 grill 收口，逐条对应 ADR-0104）

| # | 决策点 | 结论 |
|---|---|---|
| 1 | 平台范围 | 新增 GitLab（含 gitlab.com 与任意自建实例），令牌验证 / 绑定 / 代建仓 / 推拉状态 / 自动推全量对齐 |
| 2 | 令牌粒度 | 单实例：设置页 GitLab 卡 =「实例地址 + 令牌」，key `gitcred.<uid>.gitlab`，value 含 `instance`；一个账号同时只有一份 GitLab 令牌 + 一个实例地址 |
| 3 | 识别方式 | 按已存实例地址自动识别（主机 + 路径前缀）；未配置时默认 `https://gitlab.com`；不做 API 探测、绑定表单不加平台选择；custom 单选仍只 Gitee / GitHub；实例改为自建后 gitlab.com 不再自动认作 gitlab |
| 4 | 子路径部署 | 支持 relative_url_root：实例地址可带路径前缀，API 基址 = 实例地址 + `/api/v4` |
| 5 | 建仓可见性 | 保持私有 / 公开两档（映射 `visibility=private|public`），不提供 internal |
| 6 | 保存语义 | 实例地址与令牌成对提交、成对验证；实例未变令牌可留空保留旧令牌；实例变必须重填令牌（不拿旧令牌去新实例试探） |
| 7 | 自拍实现口径（已确认未否决） | 验证 `GET {instance}/api/v4/user`（`PRIVATE-TOKEN` 头，取 `username`）；建仓 `POST {instance}/api/v4/projects`（`name` / `visibility` / `initialize_with_readme=false`，个人命名空间，返回 `http_url_to_repo`）；无新表、无迁移；传输层与编排零改动；存量 custom 配置不迁移；不做自签 / 私有 CA 特殊信任 |

## 6. 用户故事

US-01 **配置自建 GitLab 令牌**：设置页 GitLab 卡填实例地址 `https://gitlab.corp.example` 与有效
PAT 保存 → 调 `{instance}/api/v4/user` 验证成功，回显 username、掩码与实例地址；刷新后仍在；
库里该行只有密文与 `instance`，无明文令牌。

US-02 **gitlab.com 默认实例**：未配置时 GitLab 卡实例地址预填 `https://gitlab.com`；直接保存令牌
（无需改地址）成功；绑定 `https://gitlab.com/u/r.git` 自动判 `provider=gitlab`。

US-03 **坏输入不落库**：无效令牌或网络不通 → 保存被拒并说明原因，仍为未配置；实例地址填
`http://…`、内嵌凭据、带 query / fragment → 被拒并说明原因。

US-04 **实例与令牌成对保存**：已配置后改实例地址但令牌框留空 → 保存被拒「更换实例地址需重新
填写令牌」，旧行不变；实例地址未变、令牌留空保存 → 保留旧令牌不重验；换实例 + 新令牌 → 成对
验证通过后整行覆盖。

US-05 **子路径实例**：实例地址 `https://example.com/gitlab` → 验证与建仓请求走
`https://example.com/gitlab/api/v4/...`；绑定 `https://example.com/gitlab/team/app.git` 自动判
gitlab；同域 `https://example.com/other/app.git` 不匹配，仍按 custom 处理。

US-06 **自动识别绑定**：已配自建实例 `https://gitlab.corp.example` 时绑定其下仓库 URL → 自动
`provider=gitlab`、`auth_provider=gitlab`，无需手选令牌；不匹配的主机仍须二选一 Gitee / GitHub
令牌。

US-07 **单实例互斥**：实例地址设为自建后，绑定 `https://gitlab.com/u/r.git` 不再自动判 gitlab
（按 custom 处理）；实例改回 `https://gitlab.com` 后恢复自动识别。

US-08 **自建 GitLab 代建仓**：代建仓平台选 GitLab、填仓库名、不勾公开 → 调
`{instance}/api/v4/projects` 建出私有仓（`visibility=private`）并绑定，provider=gitlab；勾选公开
则 `visibility=public`；只落个人命名空间。

US-09 **代建仓失败不落配置**：未配置 GitLab 令牌 → 提示先去设置页；权限不足（401/403）→ 鉴权
错误；重名 / 名称不合规（400/409）→ invalid 报错；远端区仍是未配置。

US-10 **自建 GitLab 推送**：绑定自建 GitLab 仓后点推送 → 以该账号 `username:token` Basic 头
推送成功；`.git/config` 查不到 remote 与令牌；状态刷新为已同步。

US-11 **推拉能力同权**：快进拉取、分叉拒绝、推前凭据二次确认、每轮收口自动推确认卡对 gitlab
远端照常工作，无需任何额外配置。

US-12 **无令牌提示**：远端 provider=gitlab 而当前账号未配 GitLab 令牌 → 推送报错与状态查询均
提示「请先在「设置 → Git 托管」配置 GitLab 令牌」。

US-13 **令牌隔离**：账号 A 的 GitLab 令牌、实例地址对 B 不可见；任何接口响应全文不含令牌明文；
验证请求的令牌只走 `PRIVATE-TOKEN` 头，不进 URL 查询串与日志。

US-14 **存量零回归**：Gitee / GitHub 令牌、绑定、代建仓、推拉、自动推全部照旧；custom 主机表单
仍只有 Gitee / GitHub 两选项；`/api/config` 与 `/api/admin/config` 无新增外显键。

US-15 **权限同基线**：协作者可用自己的 GitLab 令牌绑定自建仓 / 推送 / 拉取 / 代建仓；非成员一律
404；删除令牌（`provider=gitlab`）后按未配置处理。

## 7. 测试决策

### 7.1 接缝

| 接缝 | 位置 | 用途 |
|---|---|---|
| **扩**：远端服务 | `app/services/git_remote.py`：`PROVIDERS` 增 gitlab；实例地址归一化 / 匹配纯函数；`verify_token` / `create_repo` 增 gitlab 分支（mock httpx transport）；令牌成对保存语义；`put_remote_config` 的 provider 识别；`_TOKEN_LABELS` | 核心单测都落在 mock transport 与纯函数上，不依赖外网；实例匹配与保存语义以函数级用例钉住 |
| **扩**：HTTP 端点 | `app/api/git_remote.py`：`PUT/GET /api/git/tokens` 带 `instance`；`POST /api/fs/git/remote/create` 受理 `provider="gitlab"` | 端点级校验、成对保存、错误码、不回显明文 |
| **扩**：前端展示纯函数 | `frontend/src/utils/gitRemote.js`：`PROVIDER_LABELS` / `tokenProviderLabel` 增 gitlab | 既有单测补 gitlab 文案断言 |
| **扩**：设置页 | `frontend/src/views/SettingsView.vue`：GitLab 卡（实例地址输入 + 成对保存 / 清除 / 状态回显） | 组件测：实例地址预填与回显、按钮可用条件、实例变更留空令牌提示 |
| **扩**：工作台远端区 | `frontend/src/components/workbench/WorkbenchRemote.vue`：代建仓平台加 GitLab 选项；绑定提示文案 | 组件测：下拉选项与提交载荷 |
| **回归**：既有远端用例 | `tests/test_git_remote_*.py`、`tests/test_workspace_git_remote_service.py`、`frontend/src/**/gitRemote*.test.js`、`WorkbenchRemote.test.js`、`SettingsView.test.js` | 全部既有用例保持绿 |

### 7.2 红线用例（缺一不算完成）

1. **实例地址校验红线**：仅 https；拒绝 http / ssh / 内嵌凭据 / query / fragment / 空主机；允许
   端口与路径前缀；归一化去尾斜杠；`gitcred.<uid>.gitlab` 命中 `is_cred_key` 不外显。
2. **令牌永不外泄**：接口响应、日志、DB 三处无明文；GitLab 请求令牌只走 `PRIVATE-TOKEN` 头，
   URL 不带令牌（mock 断言查询串无 token）。
3. **成对保存红线**：实例变更 + 令牌留空 → 400 且旧行不变；实例未变 + 令牌留空 → 保留旧令牌且
   不调验证；新令牌 + 新实例 → 成对验证后覆盖；验证失败不落库。
4. **识别边界红线**：URL 落在实例地址（同 netloc + 路径前缀）下 → gitlab；同主机不同前缀 /
   不同主机 → 原 gitee / github / custom 逻辑；单实例互斥（实例为自建时 gitlab.com 不自动判
   gitlab）；未配置时默认 gitlab.com 生效。
5. **子路径拼接红线**：实例 `https://example.com/gitlab` 的验证与建仓 URL 分别为
   `https://example.com/gitlab/api/v4/user` 与 `.../gitlab/api/v4/projects`（无缺段 / 双斜杠）。
6. **建仓边界红线**：默认 `visibility=private`；公开须显式勾选；不含 internal；失败不落任何配置；
   返回 `http_url_to_repo` 经 `validate_remote_url` 后绑定为 provider=gitlab。
7. **既有零回归红线**：Gitee / GitHub 调用签名与行为不变（既有测试桩零改动全绿）；custom 单选仍
   只 Gitee / GitHub；未配置 GitLab 时设置页 / 工作台 / 配置读取面零变化。
8. **权限与隔离红线**：A 的 GitLab 令牌与实例地址 B 不可见；协作者用自己令牌可配 / 可推 / 可代建
   仓；非成员 404。

### 7.3 完成定义

配置自建 GitLab（含子路径部署）令牌与实例地址 → 绑定已有仓或代建仓 → 推送 / 拉取 / 状态 / 自动推
全链路打通；`gitlab.com` 默认实例可用；实例与令牌成对保存语义成立；Gitee / GitHub 既有功能与
测试零回归。

## 8. 明确不做

- **不做多实例令牌**：同一账号同时只能有一份 GitLab 令牌 + 一个实例地址（改地址即换实例）。
- **不做 GitLab 组 / 命名空间选择**：代建仓落个人命名空间。
- **不做 internal 可见性**：只有私有 / 公开两档。
- **不做自动探测**（`/api/v4/version`）、绑定表单平台选择、GitLab OAuth / SSH。
- **不做自签 / 私有 CA 证书特殊信任配置**：依赖系统 / 公开信任链；内网私有 CA 需部署层解决。
- **不做存量 custom 配置自动迁移**：重新保存地址即按新规则重判。
- **不扩大基线「明确不做」清单**：不删除远端仓、不改已有仓可见性、不做 PR / 分支管理 / 自动
  合并 / 定时推 / 推送队列，不写 `.git/config`，不新增表 / 迁移，不改发布链路。

## 9. 补充说明

### 9.1 工作量

预计 3~5 张票：后端凭据与 GitLab API 适配、识别与保存语义、前端（设置页 + 工作台 + 文案）、
测试与文档（操作手册 Git 托管一节补 GitLab 说明）。

### 9.2 风险

| 风险 | 说明 | 缓解 |
|---|---|---|
| 自建实例差异 | API 基址依赖实例地址；relative_url_root 拼接错会 404 | 归一化 / 匹配独立纯函数 + 子路径用例（红线 1 / 5） |
| 单实例互斥困惑 | 实例切到自建后 gitlab.com 不再自动识别 | 表单提示文案 + 规格口径；重保存地址即按新实例重判 |
| 自建证书 | 私有 CA / 自签会表现为 network 错误 | 错误分类透出（不做特殊信任，见 §8） |
| GitLab API 差异 | 可见性字段（`visibility` 而非 `private`）、响应字段（`http_url_to_repo`）、错误码（400/409 vs 422） | 实现期对 gitlab.com 或自建实例实测一次验证 / 建仓 / 首推 |
| 既有用例签名 | 现有 `verify_token` / `create_repo` 测试桩签名不含 `instance` | 仅 gitlab 分支传 `instance`，gitee / github 调用签名不变 |

### 9.3 实现期口径（未在 grill 逐条拍板，可审阅调整）

- 实例地址复用 `validate_remote_url` 同款长度上限（500）与 netloc 规则（允许可选端口）。
- `get_cred` 对 gitlab 返回值附带 `instance`；`workspace_git` 忽略该键。
- 识别判定读操作者令牌行的明文 `instance` 字段，不触发令牌解密；缺行时用默认
  `https://gitlab.com`。
- 既有用例 `tests/test_git_remote_tokens_api.py` 用 `gitlab` 当「非法 provider」样例，需改为
  其它不存在的平台名（如 `bitbucket`）。
- 设置页 GitLab 卡额外给出令牌获取提示（GitLab → 个人访问令牌，需要 `api` 权限）与清除确认
  沿用现有卡片行为。
- `CONTEXT.md` 与 ADR-0104 已记录术语与决策；操作手册 `docs/manual/05-data-debug.md` 相关小节
  实现后补 GitLab 一句。

### 9.4 留到后续的细节

- 多实例令牌（若出现同账号同时用多个自建实例的需求，另立规格）。
- GitLab 组命名空间 / 子组选择、internal 可见性、项目级 webhook / PR 等（明确不做或另立规格）。
- 自建实例私有 CA 信任配置（部署层问题，暂不做产品内开关）。

