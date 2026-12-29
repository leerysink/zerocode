# tests/test_secret_box.py
"""远端凭据加密盒（票 001）：Fernet 密钥来源与失败降级语义。

规则：环境变量 ZEROCODE_GIT_TOKEN_KEY 优先；未设时首次加密自动生成 data/git_token.key；
环境变量存在但非法 → 明确报「密钥配置无效」；密钥不匹配 / 缺文件 → decrypt 返回 None（按未配置处理）。
"""
import pytest
from cryptography.fernet import Fernet

from app.services import secret_box


def _clean_env(monkeypatch, tmp_path):
    monkeypatch.delenv("ZEROCODE_GIT_TOKEN_KEY", raising=False)
    monkeypatch.setenv("ZEROCODE_DATA_DIR", str(tmp_path))


def test_env_key_wins_and_no_file_created(monkeypatch, tmp_path):
    _clean_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ZEROCODE_GIT_TOKEN_KEY", Fernet.generate_key().decode())
    enc = secret_box.encrypt("gitee-secret-token-xyz")
    assert enc != "gitee-secret-token-xyz"
    assert secret_box.decrypt(enc) == "gitee-secret-token-xyz"
    assert not (tmp_path / "git_token.key").exists(), "环境变量已给密钥就不该再生成文件"


def test_missing_key_autogenerates_file_and_persists(monkeypatch, tmp_path):
    _clean_env(monkeypatch, tmp_path)
    enc = secret_box.encrypt("gitee-secret-token-xyz")
    key_file = tmp_path / "git_token.key"
    assert key_file.is_file()
    # 文件内容本身就是合法 Fernet key（换进程/重读仍可解）
    Fernet(key_file.read_text(encoding="utf-8").strip().encode())
    assert secret_box.decrypt(enc) == "gitee-secret-token-xyz"
    # 再次加密复用同一把钥匙：两次密文不同但都能解
    enc2 = secret_box.encrypt("gitee-secret-token-xyz")
    assert enc2 != enc and secret_box.decrypt(enc2) == "gitee-secret-token-xyz"


def test_invalid_env_key_raises_clear_error(monkeypatch, tmp_path):
    _clean_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ZEROCODE_GIT_TOKEN_KEY", "not-a-fernet-key")
    with pytest.raises(secret_box.SecretBoxError) as ei:
        secret_box.encrypt("x")
    assert "密钥配置无效" in str(ei.value)


def test_wrong_key_decrypt_returns_none(monkeypatch, tmp_path):
    _clean_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ZEROCODE_GIT_TOKEN_KEY", Fernet.generate_key().decode())
    enc = secret_box.encrypt("token")
    monkeypatch.setenv("ZEROCODE_GIT_TOKEN_KEY", Fernet.generate_key().decode())
    assert secret_box.decrypt(enc) is None
    assert secret_box.decrypt("garbage-ciphertext") is None


def test_no_key_material_at_all_yields_none(monkeypatch, tmp_path):
    _clean_env(monkeypatch, tmp_path)
    assert secret_box.decrypt("whatever") is None
    assert secret_box.load_key(create=False) is None
