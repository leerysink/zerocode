# app/importer/probe.py
"""导入探测编排：收下上传的 zip → 守卫解压 → 自动探测 → 暂存待确认。

分成 probe / create 两步不是为了进度条，而是**顺序本身就是零副作用的保证**：探测阶段不分配端口、
不建应用行、不碰 `apps/`，失败即弃（ADR-0051 立过的同款纪律——把「失败时没有半截状态」交给
执行顺序，而不是交给回滚）。
"""
from __future__ import annotations

import logging
import os
import secrets
import shutil
import time
import zipfile
from pathlib import Path

from app.deploy.errors import DeployError
from app.deploy.settings import REPO_ROOT
from app.importer import detect, zipguard

logger = logging.getLogger(__name__)

MAX_ZIP_BYTES = 1024 * 1024 * 1024      # 压缩包本身的上限，默认 1GB（解压后上限在 zipguard 里，两个数各管一头）
PROBE_TTL_SECONDS = 60 * 60             # 暂存探针结果一小时：够用户填完向导，又不留长期垃圾
_CHUNK = 1 << 20

# token → {"dir": Path, "at": float, "report": dict}。进程内登记表：
# 重启后探针失效，用户重传一次即可——为一次性上传建一张表不值得。
_PROBES: dict[str, dict] = {}

# 暂存根目录可 env 覆盖（与 gateway_routes 的 ZEROCODE_GATEWAY_ROUTES 同一条路子）：
# 测试要能把它挪出仓库，部署机要能把它挪到大盘，两边都不该为此改代码。
STAGING_ENV = "ZEROCODE_IMPORT_STAGING"


def staging_root() -> Path:
    raw = os.environ.get(STAGING_ENV, "").strip()
    return Path(raw) if raw else REPO_ROOT / "data" / "tmp" / "import"


def _purge_expired(now: float | None = None) -> None:
    now = time.time() if now is None else now
    for token in [t for t, v in _PROBES.items() if now - v["at"] > PROBE_TTL_SECONDS]:
        _drop_dir(token)


def _drop_dir(token: str) -> None:
    """收掉整个暂存目录（树 + upload.zip）。

    只删树会把上传包留在 `<staging>/<token>/upload.zip` 永不释放——体积上限放开到 1GB 后，
    每次导入都漏一整包；TTL 清理走的也是这里，一并收掉。
    """
    entry = _PROBES.pop(token, None)
    if not entry:
        return
    root = entry.get("staging") or entry.get("dir")
    if root:
        shutil.rmtree(root, ignore_errors=True)


def drop(token: str) -> None:
    """显式丢弃一份探针（创建成功后由调用方收尾）。"""
    _drop_dir(token)


def take(token: str) -> dict | None:
    """取探针产物（**不消费**：校验失败时用户要能带着同一份草稿再提交一次）。"""
    _purge_expired()
    entry = _PROBES.get(token or "")
    if not entry or not Path(entry["dir"]).is_dir():
        return None
    return entry


def store(raw, dest_path: Path) -> int:
    """分块落盘并累计字节——上传不许整包进内存（工程包上百 MB 是常态）。"""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with dest_path.open("wb") as out:
        while chunk := raw.read(_CHUNK):
            total += len(chunk)
            if total > MAX_ZIP_BYTES:
                out.close()
                dest_path.unlink(missing_ok=True)
                raise DeployError(f"导入包不能超过 {zipguard.fmt_cap(MAX_ZIP_BYTES)}")
            out.write(chunk)
    if total == 0:
        dest_path.unlink(missing_ok=True)
        raise DeployError("上传的导入包是空文件")
    return total


def probe(raw, filename: str = "") -> dict:
    """raw = 已打开的二进制读对象（UploadFile.file）。返回草稿 + 探针句柄。

    暂存包用固定名：`filename` 只进日志，绝不参与拼路径——客户端文件名是外部输入，
    而这里没有任何需求要把它展示给用户，为它做消毒是白增一个注入面。
    """
    _purge_expired()
    token = secrets.token_hex(8)
    staging = staging_root() / token
    zip_path = staging / "upload.zip"
    try:
        store(raw, zip_path)
        if not zipfile.is_zipfile(zip_path):
            # is_zipfile 只读尾部的 central directory；testzip() 会把整包解压一遍，
            # 等于在体积闸之前先把 zip 炸弹的成本付掉。
            raise DeployError(f"不是有效的 zip 包：{filename or 'upload.zip'}")
        tree = staging / "tree"
        # 单层包裹目录（右键压缩 / GitHub 下载的形状）在解压前剥掉：探测、保留名判定
        # 与后续创建都以**工程根**为准，而不是以包裹层为准。
        report = zipguard.extract(zip_path, tree,
                                  strip_prefix=zipguard.single_root_prefix(zip_path))
        draft = detect.detect(tree)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    _PROBES[token] = {"dir": tree, "staging": staging, "at": time.time(),
                      "report": {"files": report["files"], "bytes": report["bytes"],
                                 "skipped": report["skipped"]}}
    return {"probe_id": token, **draft,
            "files": report["files"], "bytes": report["bytes"], "skipped": report["skipped"]}
