# GitLab 远端仓库（含自建实例）：实例地址绑定令牌与自动识别

- 状态：Accepted（2026-12-30 grill 定稿）
- 日期：2026-12-30
- 关联：ADR-0103（工作区版本线远端仓库，本 ADR 扩展其平台范围与令牌模型）、ADR-0099（工作区版本线）、
  ADR-0102（协作者 = 协作方）；`CONTEXT.md`「远端凭据」「GitLab 实例地址」「代建仓」

## 背景

ADR-0103 的远端仓库只支持 Gitee / GitHub 两行用户级令牌（`PROVIDERS = ("gitee", "github")`），
custom 主机强制二选一使用 Gitee / GitHub 令牌；ADR-0103 明言「如需第三行『其它托管』令牌，需先补
设计再做」。自建 GitLab（公司内网实例、gitlab.com 亦同）不认这两家令牌，实际上完全用不了远端能力。
GitLab 与 Gitee / GitHub 的关键差异：主机名不固定（自建实例任意 HTTPS 域名，可带 relative_url_root
子路径），令牌天然属于某个实例而非某个全局域名。

## 决定

- **平台范围**：新增 GitLab（含 gitlab.com 与任意自建实例），能力与 Gitee / GitHub 全量对齐——令牌
  验证、绑定已有仓、API 代建仓、推送 / 拉取 / 状态、自动推。
- **单实例令牌 + 实例地址**：设置页 GitLab 卡 =「实例地址 + 令牌」成对提交、成对验证；存储复用
  `app_config` 账户行 key = `gitcred.<uid>.gitlab`（命中 `creds.is_cred_key`），value 增 `instance`
  字段；默认实例地址 `https://gitlab.com`。已有令牌时实例地址未变可留空保留旧令牌，实例地址变了
  必须重填令牌（换实例即换令牌，不拿旧令牌去新实例试探）。一个账号同一时间只有一份 GitLab 令牌
  和一个实例地址。
- **实例地址语义**：仅 https，只许主机 + 可选路径前缀（覆盖 relative_url_root 子路径部署），禁
  query / fragment / URL 内嵌凭据，规范化去尾斜杠；API 基址 = 实例地址 + `/api/v4`。
- **自动识别**：绑定远端时，仓库 URL 主机 + 路径前缀匹配当前 GitLab 实例地址（未配置时默认
  `https://gitlab.com`）→ `provider = gitlab`、`auth_provider = gitlab`；不匹配仍走原
  gitee / github / custom 逻辑。不做 API 探测，绑定表单不加平台选择；custom 主机令牌单选仍只有
  Gitee / GitHub（GitLab 令牌实例专属，放 custom 里无意义）。单实例模型下实例改为自建后
  gitlab.com 不再自动认作 gitlab。
- **平台 API**：验证 `GET {instance}/api/v4/user`（`PRIVATE-TOKEN` 头，账号名取响应 `username`，
  供推送 Basic 认证）；代建仓 `POST {instance}/api/v4/projects`（`name` / `visibility` /
  `initialize_with_readme=false`，落个人命名空间，默认私有、可显式勾选公开，只 private / public
  两档不含 internal；返回 `http_url_to_repo`）。仓库名校验与错误映射沿用现有规则。
- **传输与迁移**：推送 / 拉取 / 状态 / 自动推编排零改动（`workspace_git` 只吃 `用户名:令牌`
  Basic 头，对平台无感）；无新表、无迁移；存量以 custom 绑定的自建 GitLab 配置不迁移，重新保存
  地址即自动切 gitlab。

## 备选方案

- **多实例（按实例分存令牌）**：同一账号可在多个自建 GitLab 各存令牌。存储、列表 API、设置页与
  主机匹配逻辑复杂一档；单实例改地址即换实例已够用。否。
- **绑定表单显式选平台**：多一步手选但错误提示更直接；按已存实例地址自动识别与既有 `provider_of`
  风格一致，且不受理无效组合。否。
- **自动探测 `{origin}/api/v4/version`**：不依赖先配实例地址，但多一次外发请求、探测可被拦或
  误判、识别了没令牌也用不了。否。
- **实例地址仅根路径**：实现最简，但拒绝 relative_url_root 子路径部署的自建实例。否（路径前缀
  归一化成本低）。
- **代建仓加 internal 可见性档**：功能更全但表单要按平台分支渲染。否（保持私有 / 公开两档）。

## 后果

- ADR-0103「Gitee / GitHub 两行令牌」「custom 二选一 Gitee / GitHub 令牌」被扩展为三行
  （GitLab 带实例地址）。
- provider 识别从纯静态 host 函数变为需读操作者已存 GitLab 实例地址（缺省 gitlab.com）；单实例
  模型下 gitlab.com 与自建实例互斥。
- 不处理自签 / 私有 CA 证书的特殊信任配置，依赖系统 / 公开信任链；代建仓仍落个人命名空间，不做
  命名空间选择。
- 需补测试：实例地址归一化与匹配、验证 / 建仓 mock httpx、GitLab 令牌成对保存语义、前端 GitLab
  卡与标签。
