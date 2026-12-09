# app/importer/create.py
"""把一份确认过的探针草稿落成应用工程（票 003）。

创建复用 `app_service.create_app_project(materialize=...)`——端口分配、平台记录、dev 库供给、
原子回滚都在那一条链上，本模块只负责三件事：**先把清单判完**（判不过就一个副作用都不产生），
**再把暂存树铺成工程目录**，最后**补上双轨目录**。

双轨目录（`schema/` 与 `sqlchange/`）必须是空的而不是缺的：`sqlrun.run_sqlchange` 对
「目录不存在」是 fail-closed 判失败（那是给存量应用防误绿用的），缺目录会让导入应用第一次
预览直接红在迁移闸门上。空目录则是一条不跑、退 0——初始化 SQL 在票 006 落进这里。
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

from app.deploy import baseline, sqlrun
from app.deploy.errors import DeployError
from app.deploy.manifest import IMPORTED_STACK, SCHEMA_V2, manifest_from_v2, validate
from app.importer import probe
from app.services import app_service

logger = logging.getLogger(__name__)

# 外部实例（轻量档）在票 010 交付；本票只支持平台托管档。
SUPPORTED_DB_MODES = (None, "", "platform-pg")


def _materializer(src_tree: Path, *, managed_db: bool):
    """暂存树 → 工程目录：整棵 copy，再补双轨目录。"""
    def materialize(root: Path, mapping: dict) -> None:
        shutil.copytree(src_tree, root, dirs_exist_ok=True)
        if managed_db:
            (root / "schema").mkdir(parents=True, exist_ok=True)
            (root / "sqlchange").mkdir(parents=True, exist_ok=True)
    return materialize


def build_manifest(*, name: str, slug: str, db_mode, services, infra) -> dict:
    return {"schema": SCHEMA_V2, "name": name, "slug": slug, "stack": IMPORTED_STACK,
            "db_mode": db_mode or None, "services": list(services or []),
            "infra": list(infra or [])}


async def create_from_probe(session_factory, *, probe_id: str, name: str, slug: str,
                            db_mode=None, services=None, infra=None, sql_file: str = "",
                            owner_user_id: int | None = None) -> dict:
    """返回新建应用的 dict（与 `POST /api/apps` 同形状）。抛 DeployError 时零副作用。"""
    if (db_mode or "") not in SUPPORTED_DB_MODES:
        raise DeployError(f"该技术栈的库模式尚未开放：{db_mode}（外部实例在后续版本交付）",
                          status=400)
    entry = probe.take(probe_id)
    if not entry:
        raise DeployError("探针已过期或不存在，请重新上传导入包", status=400)

    # 正文在读的时候就取：暂存树是探针目录里的东西，等创建到一半再去读，
    # 失败点会落在「行已插入、库已建好」之后，回滚面凭空变大。
    tree_root = Path(entry["dir"])
    sql_text = baseline.read_choice(tree_root, sql_file) if sql_file else None

    managed_db = (db_mode or "") != "external"

    async def after_provision(root: Path, meta: dict, cred_dev: dict) -> None:
        """基线在 dev 库上跑一次；跑坏就整个创建回滚。

        不这么做的话用户拿到的是一个「创建成功」的应用，而它第一次预览必然红在迁移闸门上——
        报错点离原因隔了一整个起栈流程。
        """
        if sql_text is None:
            return
        rel = baseline.stage(root, sql_text)
        res = await sqlrun.run_sqlchange(root, "dev", cred_dev)
        if not res["ok"]:
            hint = ("（初始化 SQL 多为 MySQL 方言？平台托管档只接受 PostgreSQL 方言）"
                    if "syntax error" in res["log"].lower() else "")
            raise DeployError(
                f"初始化 SQL 在 dev 库执行失败（sqlchange/{rel}，退出码 {res['code']}）"
                f"{hint}：{res['log'][-600:]}")

    # 判不过就一个副作用都不产生，所以端口此时还不存在——`require_ports=False` 只跳过
    # 「平台稍后分配的那个封套字段」，服务/入口/上下文/变量照判。
    manifest = build_manifest(name=name, slug=slug, db_mode=db_mode,
                              services=services, infra=infra)
    problems = validate(manifest_from_v2(manifest), require_ports=False)
    if problems:
        raise DeployError("导入清单还有未解决的问题：" + "；".join(problems), status=400)

    app = await app_service.create_app_project(
        session_factory, name=name, slug=slug, scale=IMPORTED_STACK, stack=IMPORTED_STACK,
        origin="import:zip", materialize=_materializer(tree_root, managed_db=managed_db),
        manifest=manifest, owner_user_id=owner_user_id, after_provision=after_provision)
    probe.drop(probe_id)          # 创建成功即收尾，暂存树不再需要
    return app
