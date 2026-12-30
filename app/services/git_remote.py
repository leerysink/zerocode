# app/services/git_remote.py
"""工作区版本线远端仓库的服务接缝（ADR-0103）：用户级令牌、代建仓、远端配置与推拉编排。

边界约定：

- 令牌只以密文落 `app_config` 账户行（key=`gitcred.<uid>.<provider>`），明文只在内存里停留；
  `secret_box` 负责加解密与密钥来源。
- 远端配置落 `app_config` 平台行（key=`gitremote.<workspace_id>`），不在通用配置读取面外显
  （`config_service.INTERNAL_PREFIXES`）；**不写工作区 `.git/config`**。
- 与平台 API 的交互（验证令牌 / 代建仓）失败一律抛 `GitRemoteError(code, detail)`，由端点译成
  可读响应；不把令牌拼进错误信息。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy import text

from app.services import secret_box, workspace_git

logger = logging.getLogger(__name__)

PROVIDERS = ("gitee", "github", "gitlab")
CUSTOM_AUTH_PROVIDERS = ("gitee", "github")
DEFAULT_GITLAB_INSTANCE = "https://gitlab.com"
REMOTE_KEY_PREFIX = "gitremote."
_HTTP_TIMEOUT = 10.0
_USER_AGENT = "zerocode-git-remote"

_TOKEN_QUERY_RE = re.compile(r"(access_token|private_token)=([^&\s\"']+)")


def _redact_token_query(value):
    if isinstance(value, str):
        return _TOKEN_QUERY_RE.sub(r"\1=<redacted>", value)
    try:
        text = str(value)
    except Exception:
        return value
    redacted = _TOKEN_QUERY_RE.sub(r"\1=<redacted>", text)
    return redacted if redacted != text else value


class _TokenLogFilter(logging.Filter):
    """httpx 的 INFO 请求日志会带完整 URL：查询串里的 access_token/private_token 一律遮掉。"""

    def filter(self, record):
        try:
            if isinstance(record.msg, str):
                record.msg = _TOKEN_QUERY_RE.sub(r"\1=<redacted>", record.msg)
            if isinstance(record.args, tuple):
                record.args = tuple(_redact_token_query(a) for a in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: _redact_token_query(v) for k, v in record.args.items()}
        except Exception:
            pass
        return True


def _install_httpx_log_redaction() -> None:
    for name in ("httpx", "httpx2"):
        lg = logging.getLogger(name)
        if not any(isinstance(f, _TokenLogFilter) for f in lg.filters):
            lg.addFilter(_TokenLogFilter())


_install_httpx_log_redaction()


class GitRemoteError(Exception):
    """远端能力的可读失败：`code` 给调用方分流，`detail` 给人看（绝不含令牌）。"""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_provider(provider: str) -> str:
    if provider not in PROVIDERS:
        raise GitRemoteError("invalid", f"不支持的托管平台：{provider}")
    return provider


def token_key(uid: int, provider: str) -> str:
    """用户级令牌在 `app_config` 的 key（命中 creds.is_cred_key 凭据命名空间）。"""
    return f"gitcred.{uid}.{_check_provider(provider)}"


# ---------- GitLab 实例地址（ADR-0104）：校验归一化与匹配 ----------

def normalize_gitlab_instance(raw: str | None) -> str:
    """仅 https、可带端口与路径前缀（relative_url_root），规范化去尾部 `/`；非法抛 invalid。"""
    value = (raw or "").strip()
    if not value:
        raise GitRemoteError("invalid", "请填写 GitLab 实例地址")
    if len(value) > 500:
        raise GitRemoteError("invalid", "GitLab 实例地址过长（上限 500 字符）")
    parts = urlsplit(value)
    if parts.scheme.lower() != "https":
        raise GitRemoteError("invalid", "GitLab 实例地址必须是 https:// 开头（不支持 http / ssh）")
    if "@" in parts.netloc or parts.username or parts.password:
        raise GitRemoteError("invalid", "实例地址不要写进凭据：请把令牌填在令牌输入框")
    if not parts.hostname:
        raise GitRemoteError("invalid", "GitLab 实例地址缺少主机名")
    if parts.query or parts.fragment:
        raise GitRemoteError("invalid", "GitLab 实例地址不能带查询参数或锚点")
    path = parts.path.rstrip("/")
    return urlunsplit(("https", parts.netloc.lower(), path, "", ""))


def url_under_instance(url: str, instance: str) -> bool:
    """仓库 URL 是否落在实例地址之下：netloc（host+端口）相同且路径前缀匹配。"""
    u = urlsplit(url)
    inst = urlsplit(instance)
    if not u.hostname or u.netloc.lower() != inst.netloc.lower():
        return False
    prefix = inst.path.rstrip("/")
    if not prefix:
        return bool(u.path) and u.path != "/"
    upath = u.path.rstrip("/")
    return upath == prefix or upath.startswith(prefix + "/")


# ---------- 平台 API：验证令牌 ----------

def _pname(provider: str) -> str:
    return "GitLab" if provider == "gitlab" else provider


def _http_err_detail(provider: str, what: str, status: int | None = None) -> str:
    name = _pname(provider)
    if status in (401, 403):
        return f"{name} 令牌无效或权限不足（{what}）"
    if status == 404:
        return f"{name} 上找不到对应资源（{what}）"
    if status == 422:
        return f"{name} 拒绝了请求：名称可能已存在或不合规"
    if status is not None:
        return f"{name} 返回异常（HTTP {status}，{what}）"
    return f"连接 {name} 失败（{what}），请检查网络"


def _request_error(provider: str, e: Exception) -> GitRemoteError:
    name = _pname(provider)
    if isinstance(e, httpx.TimeoutException):
        return GitRemoteError("network", f"连接 {name} 超时，请检查网络后重试")
    return GitRemoteError("network", f"连接 {name} 失败，请检查网络后重试")


async def verify_token(provider: str, token: str, *, instance: str | None = None,
                       transport=None) -> str:
    """调平台 `/user` 验证令牌并返回账号登录名；失败抛 `GitRemoteError`。"""
    _check_provider(provider)
    token = (token or "").strip()
    if not token:
        raise GitRemoteError("invalid", "令牌不能为空")
    headers = {"User-Agent": _USER_AGENT, "Authorization": f"Bearer {token}"}
    if provider == "gitee":
        url = "https://gitee.com/api/v5/user"
    elif provider == "github":
        url = "https://api.github.com/user"
        headers["Accept"] = "application/vnd.github+json"
    else:
        norm = normalize_gitlab_instance(instance)
        url = f"{norm}/api/v4/user"
        headers = {"User-Agent": _USER_AGENT, "PRIVATE-TOKEN": token}
    try:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT, transport=transport) as client:
            resp = await client.get(url, headers=headers)
    except httpx.HTTPError as e:
        raise _request_error(provider, e) from e
    if resp.status_code != 200:
        raise GitRemoteError("auth" if resp.status_code in (401, 403) else "unknown",
                             _http_err_detail(provider, "验证令牌", resp.status_code))
    try:
        data = resp.json()
    except ValueError as e:
        raise GitRemoteError("unknown", f"{_pname(provider)} 返回格式异常") from e
    if provider == "gitlab":
        login = str((data or {}).get("username") or "").strip()
    else:
        login = str((data or {}).get("login") or (data or {}).get("name") or "").strip()
    if not login:
        raise GitRemoteError("auth", f"{_pname(provider)} 令牌无效（未取到账号信息）")
    return login


# ---------- 令牌存储（app_config 账户行） ----------

def _masked(hint: str | None) -> str:
    return f"…{hint}" if hint else "已配置"


def _public_token(provider: str, value: dict | None) -> dict:
    if not value:
        out = {"provider": provider, "configured": False, "username": None,
               "masked": None, "updated_at": None}
    else:
        out = {"provider": provider, "configured": True,
               "username": value.get("username"),
               "masked": _masked(value.get("token_hint")),
               "updated_at": value.get("updated_at")}
    if provider == "gitlab":
        out["instance"] = value.get("instance") if value else None
    return out


def _empty_tokens() -> dict:
    return {p: _public_token(p, None) for p in PROVIDERS}


async def _read_token_value(sf, uid: int, provider: str) -> dict | None:
    key = token_key(uid, provider)
    async with sf() as s:
        row = (await s.execute(text(
            "SELECT value FROM app_config WHERE owner_user_id = :o AND key = :k"),
            {"o": uid, "k": key})).first()
    return dict(row[0]) if row and isinstance(row[0], dict) else None


async def stored_gitlab_instance(sf, uid: int) -> str:
    """操作者已存 GitLab 实例地址（明文 instance 字段，不要求令牌可解）；缺省 gitlab.com。"""
    try:
        value = await _read_token_value(sf, uid, "gitlab")
    except GitRemoteError:
        return DEFAULT_GITLAB_INSTANCE
    inst = (value or {}).get("instance")
    if isinstance(inst, str) and inst.strip():
        try:
            return normalize_gitlab_instance(inst)
        except GitRemoteError:
            pass
    return DEFAULT_GITLAB_INSTANCE


async def _read_token_rows(sf, uid: int) -> dict[str, dict]:
    keys = {token_key(uid, p): p for p in PROVIDERS}
    async with sf() as s:
        rows = (await s.execute(text(
            "SELECT key, value FROM app_config WHERE owner_user_id = :o"), {"o": uid})).all()
    out: dict[str, dict] = {}
    for key, value in rows:
        provider = keys.get(key)
        if provider and isinstance(value, dict):
            out[provider] = value
    return out


async def list_tokens(sf, uid: int) -> dict:
    """当前账号各平台的令牌状态（只回掩码、账号名与实例地址，永不回显明文）。"""
    rows = await _read_token_rows(sf, uid)
    return {p: _public_token(p, rows.get(p)) for p in PROVIDERS}


async def save_token(sf, uid: int, provider: str, token: str, *,
                     instance: str | None = None) -> dict:
    """验证令牌 → 加密 → upsert 账户行；验证不过不保存。GitLab 与实例地址成对保存。"""
    provider = _check_provider(provider)
    token = (token or "").strip()
    norm_instance = normalize_gitlab_instance(instance) if provider == "gitlab" else None
    existing = await _read_token_value(sf, uid, provider)
    if not token:
        if provider == "gitlab" and existing:
            if existing.get("instance") == norm_instance:
                return _public_token(provider, existing)
            raise GitRemoteError("invalid", "更换实例地址需重新填写令牌")
        raise GitRemoteError("invalid", "令牌不能为空")
    if provider == "gitlab":
        username = await verify_token(provider, token, instance=norm_instance)
    else:
        username = await verify_token(provider, token)
    try:
        cipher = secret_box.encrypt(token)
    except secret_box.SecretBoxError as e:
        raise GitRemoteError("key_invalid", f"{e}（请检查部署环境 ZEROCODE_GIT_TOKEN_KEY）") from e
    value = {
        "ciphertext": cipher,
        "username": username,
        "token_hint": token[-4:] if len(token) >= 8 else "",
        "updated_at": _now_iso(),
    }
    if norm_instance is not None:
        value["instance"] = norm_instance
    key = token_key(uid, provider)
    async with sf() as s:
        await s.execute(text(
            "INSERT INTO app_config (key, value, owner_user_id) VALUES (:k, CAST(:v AS JSONB), :o) "
            "ON CONFLICT (owner_user_id, key) DO UPDATE SET value = CAST(:v AS JSONB), updated_at = now()"),
            {"k": key, "v": json.dumps(value, ensure_ascii=False), "o": uid})
        await s.commit()
    return _public_token(provider, value)


async def delete_token(sf, uid: int, provider: str) -> dict:
    provider = _check_provider(provider)
    async with sf() as s:
        await s.execute(text(
            "DELETE FROM app_config WHERE owner_user_id = :o AND key = :k"),
            {"o": uid, "k": token_key(uid, provider)})
        await s.commit()
    return {"ok": True, "provider": provider}


async def get_cred(sf, uid: int, provider: str) -> dict | None:
    """取操作者可用的凭据（`{username, token}`）；未配置或解不开都按 None。"""
    try:
        key = token_key(uid, provider)
    except GitRemoteError:
        return None
    async with sf() as s:
        row = (await s.execute(text(
            "SELECT value FROM app_config WHERE owner_user_id = :o AND key = :k"),
            {"o": uid, "k": key})).first()
    if not row or not isinstance(row[0], dict):
        return None
    value = row[0]
    cipher = value.get("ciphertext")
    if not cipher:
        return None
    try:
        token = secret_box.decrypt(cipher)
    except secret_box.SecretBoxError as e:
        raise GitRemoteError("key_invalid", f"{e}（请检查部署环境 ZEROCODE_GIT_TOKEN_KEY）") from e
    if not token:
        return None
    out = {"username": value.get("username") or "", "token": token}
    if provider == "gitlab":
        out["instance"] = value.get("instance") or ""
    return out


# ---------- 远端配置（app_config 平台行，不进通用配置读取面） ----------

def remote_key(workspace_id: int) -> str:
    return f"{REMOTE_KEY_PREFIX}{int(workspace_id)}"


def provider_of(url: str, gitlab_instance: str | None = None) -> str:
    if url_under_instance(url, gitlab_instance or DEFAULT_GITLAB_INSTANCE):
        return "gitlab"
    host = (urlsplit(url).hostname or "").lower()
    if host == "gitee.com":
        return "gitee"
    if host == "github.com":
        return "github"
    return "custom"


def validate_remote_url(url: str) -> str:
    """仅 https、不得内嵌凭据、规范化去尾部 `/`；非法抛 GitRemoteError(invalid)。"""
    raw = (url or "").strip()
    if not raw:
        raise GitRemoteError("invalid", "请填写远端仓库地址")
    if len(raw) > 500:
        raise GitRemoteError("invalid", "远端仓库地址过长（上限 500 字符）")
    parts = urlsplit(raw)
    if parts.scheme.lower() != "https":
        raise GitRemoteError("invalid",
                             "远端地址必须是 https:// 开头（不支持 http / ssh / 本地路径）")
    if "@" in parts.netloc or parts.username or parts.password:
        raise GitRemoteError("invalid", "令牌不要写进地址：请把凭据配在设置页「Git 托管」的令牌里")
    if not parts.hostname:
        raise GitRemoteError("invalid", "远端地址缺少主机名")
    if parts.query or parts.fragment:
        raise GitRemoteError("invalid", "远端地址不能带查询参数或锚点")
    path = parts.path.rstrip("/")
    if not path:
        raise GitRemoteError("invalid", "远端地址缺少仓库路径")
    netloc = parts.netloc.lower()
    return urlunsplit(("https", netloc, path, "", ""))


def public_remote(cfg: dict | None) -> dict:
    if not cfg:
        return {"ok": True, "configured": False}
    return {
        "ok": True, "configured": True,
        "url": cfg.get("url"), "provider": cfg.get("provider"),
        "auth_provider": cfg.get("auth_provider"),
        "auto_push": bool(cfg.get("auto_push")),
        "updated_at": cfg.get("updated_at"),
    }


async def get_remote_config(sf, workspace_id: int) -> dict | None:
    async with sf() as s:
        row = (await s.execute(text(
            "SELECT value FROM app_config WHERE owner_user_id IS NULL AND key = :k"),
            {"k": remote_key(workspace_id)})).first()
    return dict(row[0]) if row and isinstance(row[0], dict) else None


async def put_remote_config(sf, workspace_id: int, actor_id: int, *, url: str | None = None,
                            auth_provider: str | None = None,
                            auto_push: bool | None = None) -> dict:
    """保存 / 局部更新远端配置：给 url 即绑定（或改绑）；缺省 url 时仅改开关/令牌归属。"""
    existing = await get_remote_config(sf, workspace_id)
    if url is not None:
        norm = validate_remote_url(url)
        provider = provider_of(norm, await stored_gitlab_instance(sf, actor_id))
        if provider in PROVIDERS:
            auth = provider
        else:
            auth = (auth_provider or "").strip()
            if auth not in CUSTOM_AUTH_PROVIDERS:
                raise GitRemoteError("invalid", "自定义主机需选择使用 Gitee 或 GitHub 令牌")
        cfg = {"url": norm, "provider": provider, "auth_provider": auth, "auto_push": False}
    else:
        if existing is None:
            raise GitRemoteError("invalid", "请先填写远端仓库地址")
        cfg = dict(existing)
        if auth_provider is not None and cfg.get("provider") == "custom":
            auth = auth_provider.strip()
            if auth not in CUSTOM_AUTH_PROVIDERS:
                raise GitRemoteError("invalid", "自定义主机需选择使用 Gitee 或 GitHub 令牌")
            cfg["auth_provider"] = auth
    if auto_push is not None:
        cfg["auto_push"] = bool(auto_push)
    cfg["updated_by"] = actor_id
    cfg["updated_at"] = _now_iso()
    async with sf() as s:
        await s.execute(text(
            "INSERT INTO app_config (key, value, owner_user_id) VALUES (:k, CAST(:v AS JSONB), NULL) "
            "ON CONFLICT (owner_user_id, key) DO UPDATE SET value = CAST(:v AS JSONB), updated_at = now()"),
            {"k": remote_key(workspace_id), "v": json.dumps(cfg, ensure_ascii=False)})
        await s.commit()
    return public_remote(cfg)


async def delete_remote_config(sf, workspace_id: int) -> dict:
    """断开远端：只删平台配置，不动工作区 `.git`，也绝不碰远端仓库。"""
    async with sf() as s:
        await s.execute(text(
            "DELETE FROM app_config WHERE owner_user_id IS NULL AND key = :k"),
            {"k": remote_key(workspace_id)})
        await s.commit()
    return {"ok": True, "configured": False}


# ---------- 推 / 拉 / 状态的编排（票 005 / 006）：读配置 + 取操作者令牌 + 调 workspace_git ----------

_TOKEN_LABELS = {"gitee": "Gitee 令牌", "github": "GitHub 令牌", "gitlab": "GitLab 令牌"}


def _token_label(provider: str | None) -> str:
    return _TOKEN_LABELS.get(provider or "", "访问")


async def _cred_for_workspace(sf, actor_id: int, cfg: dict) -> tuple[dict | None, dict | None]:
    """按远端配置的 auth_provider 取操作者令牌；返回 (cred, error_result)。"""
    auth_provider = cfg.get("auth_provider") or cfg.get("provider")
    try:
        cred = await get_cred(sf, actor_id, auth_provider)
    except GitRemoteError as e:
        return None, {"ok": False, "code": e.code, "detail": e.detail}
    if not cred:
        return None, {"ok": False, "code": "no_token",
                      "detail": f"请先在「设置 → Git 托管」配置 {_token_label(auth_provider)}"}
    return cred, None


async def workspace_push(sf, workspace_id: int, root, actor_id: int, *, confirm: bool = False) -> dict:
    """手动推送 / 自动推确认后的推送：全用操作者自己的令牌；配置缺失与失败都回结果字典。"""
    cfg = await get_remote_config(sf, workspace_id)
    if not cfg:
        return {"ok": False, "code": "not_configured", "detail": "该应用尚未配置远端仓库"}
    cred, err = await _cred_for_workspace(sf, actor_id, cfg)
    if err:
        return err
    return await workspace_git.push(root, cfg["url"], cred=cred, confirm=confirm)


async def workspace_status(sf, workspace_id: int, root, actor_id: int) -> dict:
    """远端同步状态：拿不到令牌 / 未配置都仍返回可展示的状态（known:false + 原因），不抛。"""
    cfg = await get_remote_config(sf, workspace_id)
    if not cfg:
        return {"ok": False, "known": False, "code": "not_configured", "detail": "尚未配置远端仓库"}
    auth_provider = cfg.get("auth_provider") or cfg.get("provider")
    try:
        cred = await get_cred(sf, actor_id, auth_provider)
    except GitRemoteError as e:
        return {"ok": False, "known": False, "code": e.code, "detail": e.detail}
    if not cred:
        return {"ok": False, "known": False, "code": "no_token",
                "detail": f"未配置 {_token_label(auth_provider)}，无法查询远端状态"}
    return await workspace_git.remote_status(root, cfg["url"], cred=cred)


async def workspace_pull(sf, workspace_id: int, root, actor_id: int) -> dict:
    """仅快进拉取：全用操作者自己的令牌；失败与拒绝都回结果字典。"""
    cfg = await get_remote_config(sf, workspace_id)
    if not cfg:
        return {"ok": False, "code": "not_configured", "detail": "该应用尚未配置远端仓库"}
    cred, err = await _cred_for_workspace(sf, actor_id, cfg)
    if err:
        return err
    return await workspace_git.pull(root, cfg["url"], cred=cred)


# ---------- 代建仓（票 007）：Gitee / GitHub API 新建仓库并绑定 ----------

_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,99}$")


def validate_repo_name(name: str) -> str:
    raw = (name or "").strip()
    if not _REPO_NAME_RE.fullmatch(raw):
        raise GitRemoteError("invalid",
                             "仓库名只能用字母、数字、-、_、.，且以字母或数字开头（2~100 位）")
    return raw


async def create_repo(provider: str, token: str, name: str, *, instance: str | None = None,
                      private: bool = True, transport=None) -> str:
    """在 Gitee / GitHub / GitLab 新建仓库（默认私有），返回 HTTPS 克隆地址；失败抛 GitRemoteError。"""
    _check_provider(provider)
    name = validate_repo_name(name)
    token = (token or "").strip()
    if not token:
        raise GitRemoteError("invalid", "令牌不能为空")
    if provider == "gitee":
        url = "https://gitee.com/api/v5/user/repos"
        headers = {"User-Agent": _USER_AGENT, "Authorization": f"Bearer {token}"}
        payload = {"name": name, "private": bool(private), "auto_init": False}
    elif provider == "github":
        url = "https://api.github.com/user/repos"
        headers = {"User-Agent": _USER_AGENT, "Authorization": f"Bearer {token}",
                   "Accept": "application/vnd.github+json"}
        payload = {"name": name, "private": bool(private), "auto_init": False}
    else:
        norm = normalize_gitlab_instance(instance)
        url = f"{norm}/api/v4/projects"
        headers = {"User-Agent": _USER_AGENT, "PRIVATE-TOKEN": token}
        payload = {"name": name, "visibility": "private" if private else "public",
                   "initialize_with_readme": False}
    try:
        async with httpx.AsyncClient(timeout=15.0, transport=transport) as client:
            resp = await client.post(url, headers=headers, json=payload)
    except httpx.HTTPError as e:
        raise _request_error(provider, e) from e
    if resp.status_code not in (200, 201):
        if resp.status_code in (401, 403):
            raise GitRemoteError("auth",
                                 f"{_pname(provider)} 令牌无效或权限不足（需要创建仓库的权限）")
        if resp.status_code == 422 or (provider == "gitlab" and resp.status_code in (400, 409)):
            raise GitRemoteError("invalid",
                                 f"{_pname(provider)} 拒绝了建仓请求：仓库名可能已存在或不合规")
        raise GitRemoteError("unknown", _http_err_detail(provider, "创建仓库", resp.status_code))
    try:
        data = resp.json() or {}
    except ValueError as e:
        raise GitRemoteError("unknown", f"{_pname(provider)} 返回格式异常") from e
    clone = str(data.get("clone_url") or "").strip()
    if not clone and provider == "gitlab":
        clone = str(data.get("http_url_to_repo") or "").strip()
        if not clone:
            web_url = str(data.get("web_url") or "").strip()
            if web_url:
                clone = web_url if web_url.endswith(".git") else f"{web_url}.git"
        if not clone:
            full_name = str(data.get("full_name") or "").strip()
            if full_name:
                clone = f"{normalize_gitlab_instance(instance)}/{full_name}.git"
    if not clone:
        full_name = str(data.get("full_name") or "").strip()
        if full_name and provider != "gitlab":
            host = "gitee.com" if provider == "gitee" else "github.com"
            clone = f"https://{host}/{full_name}.git"
    if not clone:
        raise GitRemoteError("unknown", f"{_pname(provider)} 未返回仓库地址")
    return validate_remote_url(clone)


async def create_and_bind(sf, workspace_id: int, actor_id: int, provider: str, name: str,
                          *, private: bool = True) -> dict:
    """用操作者自己的令牌代建仓库并绑定为远端；建仓失败不落任何配置。"""
    provider = _check_provider(provider)
    cred = await get_cred(sf, actor_id, provider)
    if not cred:
        raise GitRemoteError("no_token", f"请先在「设置 → Git 托管」配置 {_token_label(provider)}")
    if provider == "gitlab":
        instance = cred.get("instance") or ""
        if not instance:
            raise GitRemoteError("invalid", "GitLab 实例地址缺失，请重新保存 GitLab 令牌")
        url = await create_repo(provider, cred["token"], name, instance=instance, private=private)
    else:
        url = await create_repo(provider, cred["token"], name, private=private)
    cfg = await put_remote_config(sf, workspace_id, actor_id, url=url)
    return {**cfg, "created": True}


# ---------- 自动推确认（票 008）：run 收口确实落了新提交后给前端的 offer 载荷 ----------

async def autopush_payload(sf, workspace_id, sha) -> dict | None:
    """该工作区远端开着 auto_push 才返回 `git_autopush_offer` 载荷，否则 None。"""
    if not workspace_id or not sha:
        return None
    cfg = await get_remote_config(sf, int(workspace_id))
    if not cfg or not cfg.get("auto_push"):
        return None
    return {"type": "git_autopush_offer", "workspace_id": int(workspace_id),
            "url": cfg.get("url"), "sha": sha}
