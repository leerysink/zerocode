# app/api/auth.py
"""登录体系端点（Ticket 002 / ADR-0003）：register/login/logout/me/registration-mode。

actor 即登录主体：cookie `zc_actor` 是会话凭据，一次登录一条会话（identity.open_session）；
口令 bcrypt 落库。同一账号允许多人同时在线，上限 actor.max_sessions（默认 10），坐满时挤掉
最久未活动的那条；登出只作废当前会话。

注册门禁（ADR-0069）：`actor` 表为空时免码放行且该号即管理员（首号自举），
一旦有号，注册一律要一枚有效邀请码。本模块下所有路径都不经全局 guard（main.py 对
`/api/auth*` 放行），所以 `registration-mode` 天然是未登录可读的。
"""

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.store import identity, invites
from app.store.identity import ACTOR_COOKIE, COOKIE_MAX_AGE, hash_password, verify_password

router = APIRouter(prefix="/api/auth")


class CredIn(BaseModel):
    nickname: str | None = None
    password: str | None = None
    invite_code: str | None = None


class PasswordIn(BaseModel):
    old_password: str = ""
    new_password: str = ""


async def _platform_is_empty(s) -> bool:
    return not (await s.execute(text("SELECT EXISTS (SELECT 1 FROM actor)"))).scalar()


def _clean_credential(body: CredIn) -> tuple[str, str]:
    try:
        nickname = identity._clean(body.nickname)
    except identity.DeployError as e:
        raise HTTPException(400, str(e))
    password = body.password or ""
    if not password:
        raise HTTPException(400, "请设置口令")
    return nickname, password


def _issue_session(response: Response, token: str) -> None:
    response.set_cookie(ACTOR_COOKIE, token, max_age=COOKIE_MAX_AGE,
                        httponly=True, samesite="lax")


@router.post("/register")
async def register(request: Request, response: Response, body: CredIn):
    nickname, password = _clean_credential(body)
    try:
        async with request.app.state.session_factory() as s:
            # 创始人判定与承接同事务（Ticket 004 / ADR-0003）：首账号把无主存量划归自己，
            # 中途失败不留半划归。本地单实例并发注册撞车概率极低，不另加锁。
            is_first = (await s.execute(text("SELECT NOT EXISTS (SELECT 1 FROM actor)"))).scalar()
            row = (await s.execute(text(
                "INSERT INTO actor (nickname, password_hash, is_founder) "
                "VALUES (:n, :p, :f) RETURNING id, nickname, is_founder"),
                {"n": nickname, "p": hash_password(password),
                 "f": is_first})).mappings().first()
            if not is_first:
                # 关门后新账号一律凭码（ADR-0069）。核销与建号**同一个事务**：昵称撞车、
                # 码被别人抢先核走，都整体回滚——失败不消耗名额（US-10）。
                # 首号即使带了码也不核销：那个码仍然有效，留给下一个人用。
                if not await invites.redeem(s, (body.invite_code or "").strip(), row["id"]):
                    raise HTTPException(403, "需要有效邀请码，请向管理员索取")
            if is_first:
                founder_id = row["id"]
                for table in ("workspace", "app_project", "model_config"):
                    # 表名白名单硬编码，不接外部输入
                    await s.execute(text(
                        f"UPDATE {table} SET owner_user_id = :i WHERE owner_user_id IS NULL"),
                        {"i": founder_id})
                # 全局 llm.* 配置划归（UPDATE 非复制）：后来用户看不到创始人密钥；
                # agent.*/deploy.*/store.* 与凭据键（`*cred.*`，见 app/deploy/creds.py）留 NULL = 平台级
                await s.execute(text(
                    "UPDATE app_config SET owner_user_id = :i "
                    "WHERE owner_user_id IS NULL AND key LIKE 'llm.%'"),
                    {"i": founder_id})
            await s.commit()
    except IntegrityError:
        raise HTTPException(409, "昵称已被占用")
    _issue_session(response, await identity.open_session(
        request.app.state.session_factory, row["id"]))
    return dict(row)


@router.get("/registration-mode")
async def registration_mode(request: Request):
    """现在注册要不要邀请码。给登录页决定那个字段出不出现——第一人在自己机器上
    不该被一枚无处索取的码挡住，而界面预先告诉他「要码」比让他提交后吃 403 诚实。
    """
    async with request.app.state.session_factory() as s:
        return {"require_invite": not await _platform_is_empty(s)}


@router.post("/login")
async def login(request: Request, response: Response, body: CredIn):
    nickname = (body.nickname or "").strip()
    async with request.app.state.session_factory() as s:
        row = (await s.execute(text(
            "SELECT id, nickname, password_hash, banned_at FROM actor WHERE nickname = :n"),
            {"n": nickname})).mappings().first()
        if row is None or not verify_password(body.password or "", row["password_hash"]):
            # 用户不存在与口令错统一 401，不泄露昵称存在性；无口令存量行同理遭拒
            raise HTTPException(401, "昵称或口令不正确")
        if row["banned_at"] is not None:
            # 此处**刻意**放弃上一条不泄露存在性的口径（规格 2026-11-23 US-11）：
            # 「你已被封禁」本身就是存在性信息，但让人对着正确口令反复吃闭门羹更糟。
            raise HTTPException(401, "该账号已被封禁")
        actor_id = row["id"]
    # 每次登录新增一条会话，其他人照常在线（上限见 identity.open_session）
    _issue_session(response, await identity.open_session(
        request.app.state.session_factory, actor_id))
    return {"id": actor_id, "nickname": row["nickname"]}


@router.post("/logout")
async def logout(request: Request, response: Response):
    """登出：删掉当前这一条会话（而不只是清 cookie——Cookie 可能被复制）。"""
    actor = await identity.by_token(
        request.app.state.session_factory, request.cookies.get(ACTOR_COOKIE))
    if actor:
        await identity.close_session(request.app.state.session_factory, actor["token"])
    response.delete_cookie(ACTOR_COOKIE)
    return {"ok": True}


@router.get("/me")
async def me(request: Request):
    actor = await identity.by_token(
        request.app.state.session_factory, request.cookies.get(ACTOR_COOKIE))
    if actor is None:
        raise HTTPException(401, "未登录")
    return {"id": actor["id"], "nickname": actor["nickname"],
            "is_founder": actor.get("is_founder", False)}


@router.post("/password")
async def change_password(request: Request, body: PasswordIn):
    # /api/auth 不走全局 guard，改密端点必须自行验会话
    sf = request.app.state.session_factory
    actor = await identity.by_token(sf, request.cookies.get(ACTOR_COOKIE))
    if actor is None:
        raise HTTPException(401, "未登录")
    if not body.new_password:
        raise HTTPException(400, "请设置新口令")
    async with sf() as s:
        hashed = (await s.execute(text(
            "SELECT password_hash FROM actor WHERE id = :i"),
            {"i": actor["id"]})).scalar()
        if not verify_password(body.old_password, hashed):
            raise HTTPException(400, "原口令不正确")
        await s.execute(text(
            "UPDATE actor SET password_hash = :p WHERE id = :i"),
            {"p": hash_password(body.new_password), "i": actor["id"]})
        # 改密后旧凭据必须失效，但让发起改密的这台设备继续在线
        await s.execute(text(
            "DELETE FROM actor_session WHERE actor_id = :i AND token <> :t"),
            {"i": actor["id"], "t": actor["token"]})
        await s.commit()
    return {"ok": True}
