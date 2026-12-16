# app/deploy/creds.py
"""应用凭据的键命名空间（`app_config` 的 key 是唯一契约）。

凭据只落 `app_config` 与 `deploy/.env`，**永不从通用配置读取面外显**
（`config_service.get_all` 是 /api/config、治理台、agent 配置流的共同入口）。
「哪些 key 算凭据」只在这里判定一次：读写、过滤与红线测试都认同一份。

形状：`{kind}cred.{slug}.{env}`。`db` 是历史形态 `dbcred.<slug>.<env>`，
客户机上存量行不改名；其它类别（外部组件口令等）用 `<kind>cred.<slug>.<env>`。
"""
from __future__ import annotations

import re

# kind 与组件名同族规则（manifest._SERVICE_NAME_RE）：ADR-0090 的口径是「kind = 组件名」，
# 两处规则不一致会让合法组件名（带连字符 / 40 位）在登记凭据时炸成 ValueError。
_KIND_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")


def cred_key(slug: str, env: str, kind: str = "db") -> str:
    """凭据在 app_config 里的 key。db 沿用 `dbcred.*`（存量行零迁移），其它 kind 用 `<kind>cred.*`。"""
    if kind == "db":
        return f"dbcred.{slug}.{env}"
    if not isinstance(kind, str) or not _KIND_RE.fullmatch(kind):
        raise ValueError(f"凭据类别非法（需小写标识符段）：{kind!r}")
    return f"{kind}cred.{slug}.{env}"


def is_cred_key(key: str) -> bool:
    """key 是否落在凭据命名空间（`*cred.<slug>.<env>`，含历史 `dbcred.*`）。"""
    head, _, rest = key.partition(".")
    return head.endswith("cred") and head != "cred" and rest.count(".") == 1
