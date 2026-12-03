"""认证路由：SSO/飞书 token 换平台 JWT + 本地账号密码登录 + 当前用户信息。"""
import hmac
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.database import get_db
from app.config import settings
from app.models import PlatformUser
from app.services.auth import (
    verify_external_task_token, get_or_create_platform_user, create_platform_jwt,
    authenticate_local_user, get_or_create_feishu_user, AuthError,
)
from app.dependencies import get_current_user
from app.services.feishu_oauth import (
    FeishuOAuthError,
    add_query_params,
    build_authorize_url,
    create_login_ticket,
    create_oauth_state,
    exchange_code_for_user,
    safe_return_to,
    verify_login_ticket,
    verify_oauth_state,
)
from app.services.menu_permissions import current_user_access, role_access

router = APIRouter(prefix="/api/auth", tags=["auth"])


class VerifyRequest(BaseModel):
    token: str  # 外部任务系统 SSO token


class LoginRequest(BaseModel):
    username: str
    password: str


class FeishuTicketRequest(BaseModel):
    ticket: str


async def _platform_login_response(db: AsyncSession, user: PlatformUser) -> dict:
    subject = (
        user.external_task_user_id
        or (f"feishu:{user.feishu_union_id}" if user.feishu_union_id else None)
        or (f"feishu:{user.feishu_open_id}" if user.feishu_open_id else None)
        or user.username
        or user.id
    )
    jwt = create_platform_jwt(
        user_id=subject,
        role=user.role,
        name=user.name,
        email=user.email,
        uid=user.id,
    )
    access = await role_access(db, user.role)
    return {
        "jwt": jwt,
        "user": {
            "id": user.id,
            "external_task_user_id": user.external_task_user_id,
            "username": user.username,
            "name": user.name,
            "email": user.email,
            "role": user.role,
            "role_name": access["role_name"],
            "menu_keys": access["menu_keys"],
            "auth_source": user.auth_source,
        },
    }


def _feishu_redirect_uri(request: Request) -> str:
    configured = (settings.feishu_oauth_redirect_uri or "").strip()
    return configured or str(request.url_for("feishu_oauth_callback"))


@router.post("/login")
async def login(body: LoginRequest, db: AsyncSession = Depends(get_db)):
    """本地账号密码登录（外部任务系统不可用时使用），返回平台 JWT。"""
    try:
        user = await authenticate_local_user(db, body.username.strip(), body.password)
    except AuthError as e:
        raise HTTPException(status_code=401, detail=str(e))

    return await _platform_login_response(db, user)


@router.get("/sso-config")
async def sso_config(db: AsyncSession = Depends(get_db)):
    """公开只读：返回外部任务系统 SSO 地址，供前端可选登录入口使用。"""
    from app.services.app_settings import resolve_external_task_url
    return {"external_task_url": await resolve_external_task_url(db)}


@router.get("/feishu/config")
async def feishu_login_config():
    """公开只读：前端据此展示飞书授权登录入口。"""
    return {
        "enabled": bool(settings.feishu_app_id and settings.feishu_app_secret),
        "authorize_url": "/api/auth/feishu/authorize",
    }


@router.get("/feishu/authorize")
async def feishu_oauth_authorize(request: Request, return_to: str = "/"):
    """分享/点击该链接即可直接进入飞书 OAuth 授权页。"""
    if not settings.feishu_app_id or not settings.feishu_app_secret:
        return RedirectResponse(
            add_query_params("/login", feishu_error="未配置飞书应用凭据，暂时无法使用飞书授权登录"),
            status_code=302,
        )
    redirect_uri = _feishu_redirect_uri(request)
    state = create_oauth_state(safe_return_to(return_to), redirect_uri)
    target = build_authorize_url(
        app_id=settings.feishu_app_id,
        redirect_uri=redirect_uri,
        state=state,
        scope=settings.feishu_oauth_scope,
    )
    response = RedirectResponse(target, status_code=302)
    # 将随机 nonce 绑定到发起授权的浏览器；回调只接受同一浏览器的 state，防登录 CSRF。
    state_data = verify_oauth_state(state)
    response.set_cookie(
        "feishu_oauth_nonce",
        state_data["nonce"],
        max_age=600,
        path="/api/auth/feishu",
        httponly=True,
        secure=redirect_uri.lower().startswith("https://"),
        samesite="lax",
    )
    return response


@router.get("/feishu/callback", name="feishu_oauth_callback")
async def feishu_oauth_callback(
    request: Request,
    state: str = "",
    code: str = "",
    error: str = "",
    error_description: str = "",
    db: AsyncSession = Depends(get_db),
):
    """校验飞书回调并映射平台用户，随后以短期票据回到前端。"""
    try:
        state_data = verify_oauth_state(state)
        cookie_nonce = request.cookies.get("feishu_oauth_nonce", "")
        if not cookie_nonce or not hmac.compare_digest(cookie_nonce, str(state_data.get("nonce") or "")):
            raise FeishuOAuthError("授权状态与当前浏览器不匹配，请重新发起飞书登录")
        return_to = state_data["return_to"]
        if error:
            raise FeishuOAuthError(error_description or "你已取消飞书授权")
        if not code:
            raise FeishuOAuthError("飞书授权未返回有效授权码")

        identity = await exchange_code_for_user(
            code=code,
            redirect_uri=state_data["redirect_uri"],
        )
        user = await get_or_create_feishu_user(
            db,
            union_id=identity["union_id"] or identity["external_id"],
            open_id=identity["open_id"],
            email=identity["email"],
            name=identity["name"],
            username=identity["username"],
        )
        if not user.is_active:
            raise FeishuOAuthError("账号已被禁用，请联系管理员")
        ticket = create_login_ticket(user.id)
        response = RedirectResponse(add_query_params(return_to, feishu_ticket=ticket), status_code=302)
        response.delete_cookie("feishu_oauth_nonce", path="/api/auth/feishu")
        return response
    except (FeishuOAuthError, AuthError) as exc:
        response = RedirectResponse(add_query_params("/login", feishu_error=str(exc)), status_code=302)
        response.delete_cookie("feishu_oauth_nonce", path="/api/auth/feishu")
        return response


@router.post("/feishu/exchange")
async def exchange_feishu_ticket(body: FeishuTicketRequest, db: AsyncSession = Depends(get_db)):
    """前端用 2 分钟有效的回调票据换取现有平台 JWT。"""
    try:
        user_id = verify_login_ticket(body.ticket)
    except FeishuOAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    user = (await db.execute(select(PlatformUser).where(PlatformUser.id == user_id))).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=401, detail="登录用户不存在，请重新发起飞书登录")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="账号已被禁用，请联系管理员")
    return await _platform_login_response(db, user)


@router.post("/verify")
async def verify_token(body: VerifyRequest, db: AsyncSession = Depends(get_db)):
    """用外部任务系统 token 换取平台 JWT。"""
    from app.services.app_settings import resolve_external_task_url
    base_url = await resolve_external_task_url(db)
    user_info = await verify_external_task_token(body.token, base_url)
    if not user_info:
        from fastapi import HTTPException
        raise HTTPException(status_code=401, detail="外部任务系统 token 无效")

    platform_user = await get_or_create_platform_user(
        db,
        external_task_user_id=user_info["user_id"],
        email=user_info.get("email", ""),
        name=user_info.get("name", ""),
        username=user_info.get("username", ""),
        legacy_user_ids=user_info.get("legacy_user_ids") or [],
    )

    if not platform_user.is_active:
        raise HTTPException(status_code=403, detail="账号已被禁用，请联系管理员")

    return await _platform_login_response(db, platform_user)


@router.get("/me")
async def me(current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """返回数据库中的当前角色与菜单，配置修改无需重新登录。"""
    return await current_user_access(db, current_user)
