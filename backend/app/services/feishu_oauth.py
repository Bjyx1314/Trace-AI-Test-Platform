"""飞书网页 OAuth 登录。

只负责 OAuth 协议、短期票据和飞书身份标准化；平台用户的落库仍复用 auth 服务。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import urlencode, urlsplit, urlunsplit, parse_qsl

import httpx

from app.config import settings


FEISHU_AUTHORIZE_URL = "https://accounts.feishu.cn/open-apis/authen/v1/authorize"
FEISHU_TOKEN_URL = "https://accounts.feishu.cn/oauth/v3/token"
FEISHU_USERINFO_URL = "https://open.feishu.cn/open-apis/authen/v1/user_info"
STATE_MAX_AGE_SECONDS = 600
LOGIN_TICKET_MAX_AGE_SECONDS = 120


class FeishuOAuthError(Exception):
    """可直接展示给用户的飞书授权错误。"""


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _sign_payload(payload: dict, secret: str | None = None) -> str:
    encoded = _b64url(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
    signature = _b64url(
        hmac.new((secret or settings.jwt_secret).encode(), encoded.encode(), hashlib.sha256).digest()
    )
    return f"{encoded}.{signature}"


def _verify_signed_payload(value: str, secret: str | None = None) -> dict:
    try:
        encoded, signature = value.split(".", 1)
        expected = _b64url(
            hmac.new((secret or settings.jwt_secret).encode(), encoded.encode(), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(signature, expected):
            raise ValueError("signature mismatch")
        payload = json.loads(_b64url_decode(encoded))
        if not isinstance(payload, dict):
            raise ValueError("invalid payload")
        return payload
    except Exception as exc:
        raise FeishuOAuthError("授权状态无效，请重新发起飞书登录") from exc


def safe_return_to(value: str | None) -> str:
    """仅允许当前站点内的绝对路径，阻止 OAuth 回调被利用为开放重定向。"""
    candidate = (value or "/").strip()
    parts = urlsplit(candidate)
    if (
        not candidate.startswith("/")
        or candidate.startswith("//")
        or parts.scheme
        or parts.netloc
    ):
        return "/"
    return urlunsplit(("", "", parts.path or "/", parts.query, ""))


def add_query_params(url: str, **params: str) -> str:
    parts = urlsplit(safe_return_to(url))
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update(params)
    return urlunsplit(("", "", parts.path or "/", urlencode(query), ""))


def create_oauth_state(
    return_to: str,
    redirect_uri: str,
    *,
    now: int | None = None,
    secret: str | None = None,
) -> str:
    return _sign_payload(
        {
            "type": "feishu_oauth_state",
            "iat": int(now if now is not None else time.time()),
            "nonce": secrets.token_urlsafe(16),
            "return_to": safe_return_to(return_to),
            "redirect_uri": redirect_uri,
        },
        secret,
    )


def verify_oauth_state(
    state: str,
    *,
    now: int | None = None,
    secret: str | None = None,
) -> dict:
    payload = _verify_signed_payload(state, secret)
    current = int(now if now is not None else time.time())
    issued_at = int(payload.get("iat") or 0)
    if (
        payload.get("type") != "feishu_oauth_state"
        or issued_at > current + 30
        or current - issued_at > STATE_MAX_AGE_SECONDS
        or not payload.get("redirect_uri")
    ):
        raise FeishuOAuthError("授权状态已过期，请重新发起飞书登录")
    payload["return_to"] = safe_return_to(payload.get("return_to"))
    return payload


def build_authorize_url(*, app_id: str, redirect_uri: str, state: str, scope: str = "") -> str:
    params = {"client_id": app_id, "redirect_uri": redirect_uri, "state": state}
    if scope.strip():
        params["scope"] = scope.strip()
    return f"{FEISHU_AUTHORIZE_URL}?{urlencode(params)}"


def create_login_ticket(user_id: str, *, now: int | None = None, secret: str | None = None) -> str:
    return _sign_payload(
        {
            "type": "feishu_login_ticket",
            "iat": int(now if now is not None else time.time()),
            "nonce": secrets.token_urlsafe(12),
            "uid": user_id,
        },
        secret,
    )


def verify_login_ticket(
    ticket: str,
    *,
    now: int | None = None,
    secret: str | None = None,
) -> str:
    payload = _verify_signed_payload(ticket, secret)
    current = int(now if now is not None else time.time())
    issued_at = int(payload.get("iat") or 0)
    user_id = str(payload.get("uid") or "").strip()
    if (
        payload.get("type") != "feishu_login_ticket"
        or not user_id
        or issued_at > current + 30
        or current - issued_at > LOGIN_TICKET_MAX_AGE_SECONDS
    ):
        raise FeishuOAuthError("登录票据已过期，请重新发起飞书登录")
    return user_id


def normalize_user_info(response: dict) -> dict:
    data = response.get("data") if isinstance(response.get("data"), dict) else response
    external_id = str(data.get("union_id") or data.get("open_id") or data.get("user_id") or "").strip()
    if not external_id:
        raise FeishuOAuthError("飞书未返回有效用户身份")
    email = str(data.get("email") or data.get("enterprise_email") or "").strip()
    name = str(data.get("name") or data.get("en_name") or "").strip()
    if not name:
        name = email.split("@", 1)[0] if email else "飞书用户"
    return {
        "external_id": external_id,
        "open_id": str(data.get("open_id") or "").strip(),
        "union_id": str(data.get("union_id") or "").strip(),
        "email": email,
        "name": name,
        "username": email.split("@", 1)[0] if email else "",
    }


def _response_error(data: object, fallback: str) -> str:
    if not isinstance(data, dict):
        return fallback
    message = data.get("error_description") or data.get("msg") or data.get("message") or fallback
    return str(message)[:240]


async def exchange_code_for_user(*, code: str, redirect_uri: str) -> dict:
    """在服务端用授权码换用户令牌，再读取当前飞书用户身份。"""
    if not settings.feishu_app_id or not settings.feishu_app_secret:
        raise FeishuOAuthError("未配置飞书应用凭据，暂时无法使用飞书授权登录")
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            token_response = await client.post(
                FEISHU_TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "client_id": settings.feishu_app_id,
                    "client_secret": settings.feishu_app_secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                },
                headers={"Accept": "application/json"},
            )
            token_data = token_response.json()
            nested_token_data = token_data.get("data") if isinstance(token_data, dict) else None
            access_token = (
                token_data.get("access_token") if isinstance(token_data, dict) else None
            ) or (
                nested_token_data.get("access_token") if isinstance(nested_token_data, dict) else None
            )
            if token_response.status_code >= 400 or not access_token:
                raise FeishuOAuthError(_response_error(token_data, "飞书授权码校验失败"))

            user_response = await client.get(
                FEISHU_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            )
            user_data = user_response.json()
            response_code = user_data.get("code") if isinstance(user_data, dict) else None
            if user_response.status_code >= 400 or response_code not in (None, 0):
                raise FeishuOAuthError(_response_error(user_data, "获取飞书用户信息失败"))
            return normalize_user_info(user_data)
    except FeishuOAuthError:
        raise
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        raise FeishuOAuthError("飞书授权服务暂时不可用，请稍后重试") from exc
