# app/services/secret_box.py
"""对称加密盒（ADR-0103）：把用户级远端令牌加密后落平台库。

三条约定：

- 密钥来源：环境变量 `ZEROCODE_GIT_TOKEN_KEY`（Fernet key）优先；未设时首次加密自动生成
  `data_dir()/git_token.key`（尽量 0o600），之后复用同一把钥匙。
- 环境变量「存在但非法」是配置错误，必须明确报出来（`SecretBoxError`），不悄悄回落文件。
- 解密失败分两类：密钥不匹配 / 密文坏 / 没有密钥 → 返回 None（调用方按「未配置、请重填」处理）；
  密钥材料本身非法 → 抛 `SecretBoxError`（部署问题，别混成用户没配）。
"""
from __future__ import annotations

import os
from cryptography.fernet import Fernet, InvalidToken

from app import config as app_config


class SecretBoxError(Exception):
    """密钥配置无效（环境变量写了不是 Fernet key 的值 / 密钥文件损坏）。"""


_KEY_ENV = "ZEROCODE_GIT_TOKEN_KEY"
_KEY_FILE = "git_token.key"
_INVALID_MSG = "密钥配置无效"


def _validated(raw: str) -> bytes:
    if not raw:
        raise SecretBoxError(_INVALID_MSG)
    data = raw.strip().encode("utf-8")
    try:
        Fernet(data)
    except Exception as e:  # noqa: BLE001 - 非法 base64 / 长度不对都归同一类
        raise SecretBoxError(_INVALID_MSG) from e
    return data


def load_key(*, create: bool = False) -> bytes | None:
    """取当前密钥；没有任何密钥材料时返回 None（create=True 则自动生成文件密钥）。"""
    env_raw = os.environ.get(_KEY_ENV)
    if env_raw is not None:
        return _validated(env_raw)
    path = app_config.data_dir() / _KEY_FILE
    if path.is_file():
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError as e:
            raise SecretBoxError(_INVALID_MSG) from e
        return _validated(raw)
    if not create:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # 并发首次保存：另一处已生成，读回即可
        return load_key(create=False)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(key)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError as e:
        raise SecretBoxError(_INVALID_MSG) from e
    return key


def encrypt(text: str) -> str:
    """加密一段文本；没有密钥时首次自动生成文件密钥。密钥配置非法抛 SecretBoxError。"""
    key = load_key(create=True)
    return Fernet(key).encrypt(str(text).encode("utf-8")).decode("ascii")


def decrypt(ciphertext: str) -> str | None:
    """解密；密钥不匹配 / 密文损坏 / 尚未生成密钥一律返回 None（按未配置处理）。"""
    key = load_key(create=False)
    if key is None:
        return None
    try:
        return Fernet(key).decrypt(str(ciphertext).encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError, UnicodeError):
        return None
