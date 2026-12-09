# app/importer/create.py
"""把一份确认过的探针草稿落成应用工程（票 003）。

创建复用 `app_service.create_app_project(materialize=...)`——端口分配、平台记录、dev 库供给、
原子回滚都在那一条链上，本模块只负责三件事：**先把清单判完**（判不过就一个副作用都不产生），
**再把暂存树铺成工程目录**，最后**补上双轨目录**。

双轨目录（`schema/` 与 `sqlchange/`）必须是空的而不是缺的：`sqlrun.run_sqlchange` 对
「目录不存在」是 fail-closed 判失败（那是给存量应用防误绿用的），缺目录会让导入应用第一次
预览直接红在迁移闸门上。空目录则是一条不跑、退 0。

这里**没有「选一份包里的 SQL 去执行」这一步**（ADR-0083）：导入应用直连使用者已有的库，
数据已经在库里，平台再跑一遍导入包里的建表脚本只会和真实结构撞。
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

from app.deploy import externaldb
from app.deploy.errors import DeployError
from app.deploy.manifest import IMPORTED_STACK, SCHEMA_V2, manifest_from_v2, validate
from app.importer import probe
from app.services import app_service

logger = logging.getLogger(__name__)

# 外部直连（ADR-0083/0084）：库由使用者登记，平台不建。`platform-pg` 是导入应用走平台实例那一档。
SUPPORTED_DB_MODES = (None, "", "platform-pg", "external")


def _materializer(src_tree: Path, *, managed_db: bool):
    """暂存树 → 工程目录：整棵 copy，再补双轨目录。"""
    def materialize(root: Path, mapping: dict) -> None:
        shutil.copytree(src_tree, root, dirs_exist_ok=True)
        if managed_db:
            (root / "schema").mkdir(parents=True, exist_ok=True)
            (root / "sqlchange").mkdir(parents=True, exist_ok=True)
    return materialize


def build_manifest(*, name: str, slug: str, db_mode, services, infra, dbs=None) -> dict:
    return {"schema": SCHEMA_V2, "name": name, "slug": slug, "stack": IMPORTED_STACK,
            "db_mode": db_mode or None, "services": list(services or []),
            "infra": list(infra or []), "dbs": dict(dbs or {})}


async def create_from_probe(session_factory, *, probe_id: str, name: str, slug: str,
                            db_mode=None, services=None, infra=None, dbs=None,
                            db_passwords=None, owner_user_id: int | None = None) -> dict:
    """返回新建应用的 dict（与 `POST /api/apps` 同形状）。抛 DeployError 时零副作用。"""
    if (db_mode or "") not in SUPPORTED_DB_MODES:
        raise DeployError(f"该技术栈的库模式尚未开放：{db_mode}", status=400)
    entry = probe.take(probe_id)
    if not entry:
        raise DeployError("探针已过期或不存在，请重新上传导入包", status=400)

    tree_root = Path(entry["dir"])

    # 判不过就一个副作用都不产生，所以端口此时还不存在——`require_ports=False` 只跳过
    # 「平台稍后分配的那个封套字段」，服务/入口/上下文/变量照判。外部库的两条硬判据
    # （连接描述齐备、dev ≠ prod 的三元组）也在同一次 `validate` 里，见 externaldb。
    manifest = build_manifest(name=name, slug=slug, db_mode=db_mode,
                              services=services, infra=infra, dbs=dbs)
    problems = validate(manifest_from_v2(manifest), require_ports=False)
    if problems:
        raise DeployError("导入清单还有未解决的问题：" + "；".join(problems), status=400)

    # 双轨目录只对平台自建的分库有意义，判据取自清单本身（`externaldb.is_external`），
    # 不在这再写一遍 `== "external"`——同一条规则写两处早晚漂移。
    app = await app_service.create_app_project(
        session_factory, name=name, slug=slug, scale=IMPORTED_STACK, stack=IMPORTED_STACK,
        origin="import:zip",
        materialize=_materializer(tree_root, managed_db=not externaldb.is_external(manifest)),
        manifest=manifest, db_passwords=db_passwords, owner_user_id=owner_user_id)
    probe.drop(probe_id)          # 创建成功即收尾，暂存树不再需要
    return app
