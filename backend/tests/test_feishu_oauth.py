import asyncio
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlparse

import pytest
from starlette.requests import Request

from app.config import settings
from app.models import PlatformUser
from app.routers import auth as auth_router_module
from app.services.auth import AuthError, get_or_create_feishu_user
from app.services.feishu_oauth import (
    FeishuOAuthError,
    build_authorize_url,
    create_login_ticket,
    create_oauth_state,
    normalize_user_info,
    safe_return_to,
    verify_login_ticket,
    verify_oauth_state,
)


SECRET = "test-oauth-secret"


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def scalar_one_or_none(self):
        return self.rows[0] if len(self.rows) == 1 else None

    def scalars(self):
        return self

    def all(self):
        return self.rows


def test_state_is_signed_expiring_and_keeps_only_local_return_path():
    state = create_oauth_state(
        "/requirements?tab=mine",
        "https://example.test/api/auth/feishu/callback",
        now=1000,
        secret=SECRET,
    )
    payload = verify_oauth_state(state, now=1100, secret=SECRET)
    assert payload["return_to"] == "/requirements?tab=mine"
    assert payload["redirect_uri"] == "https://example.test/api/auth/feishu/callback"

    with pytest.raises(FeishuOAuthError):
        verify_oauth_state(state, now=2000, secret=SECRET)
    with pytest.raises(FeishuOAuthError):
        verify_oauth_state(state + "tampered", now=1100, secret=SECRET)
    assert safe_return_to("https://evil.example/steal") == "/"
    assert safe_return_to("//evil.example/steal") == "/"


def test_authorize_url_uses_current_feishu_oauth_parameters():
    url = build_authorize_url(
        app_id="cli_test",
        redirect_uri="https://example.test/api/auth/feishu/callback",
        state="signed-state",
        scope="contact:user.base:readonly",
    )
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert parsed.netloc == "accounts.feishu.cn"
    assert query["client_id"] == ["cli_test"]
    assert query["redirect_uri"] == ["https://example.test/api/auth/feishu/callback"]
    assert query["state"] == ["signed-state"]


def test_login_ticket_is_short_lived_and_signed():
    ticket = create_login_ticket("user-1", now=1000, secret=SECRET)
    assert verify_login_ticket(ticket, now=1100, secret=SECRET) == "user-1"
    with pytest.raises(FeishuOAuthError):
        verify_login_ticket(ticket, now=1201, secret=SECRET)


def test_normalize_user_info_prefers_union_id():
    identity = normalize_user_info({
        "code": 0,
        "data": {
            "union_id": "on_union",
            "open_id": "ou_open",
            "name": "Alice Chen",
            "email": "alice@example.com",
        },
    })
    assert identity == {
        "external_id": "on_union",
        "open_id": "ou_open",
        "union_id": "on_union",
        "email": "alice@example.com",
        "name": "Alice Chen",
        "username": "alice",
    }


def _request(path: str, *, cookie: str = "") -> Request:
    headers = [(b"host", b"example.test")]
    if cookie:
        headers.append((b"cookie", cookie.encode()))
    return Request({
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "server": ("example.test", 443),
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers,
        "root_path": "",
        "app": auth_router_module.router,
    })


def test_authorize_endpoint_sets_browser_bound_nonce(monkeypatch):
    monkeypatch.setattr(settings, "feishu_app_id", "cli_test")
    monkeypatch.setattr(settings, "feishu_app_secret", "secret")
    monkeypatch.setattr(settings, "feishu_oauth_redirect_uri", "https://example.test/api/auth/feishu/callback")
    response = asyncio.run(auth_router_module.feishu_oauth_authorize(_request("/api/auth/feishu/authorize")))

    assert response.status_code == 302
    assert response.headers["location"].startswith("https://accounts.feishu.cn/open-apis/authen/v1/authorize?")
    cookie = response.headers["set-cookie"]
    assert "feishu_oauth_nonce=" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie


def test_feishu_identity_maps_to_existing_user_by_email_and_persists_ids():
    existing = PlatformUser(
        id="existing-1",
        external_task_user_id="external-subkey",
        username="alice",
        email="alice@example.com",
        name="Alice Chen",
        role="user",
        auth_source="external_task",
    )
    db = MagicMock()
    db.execute = AsyncMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    db.execute.side_effect = [
        _Result([]),  # 尚未绑定 union/open id
        _Result([]),  # 历史 external id 未命中
        _Result([existing]),  # 企业邮箱唯一命中已有账号
        _Result([]),  # 无 AI key 种子配置
    ]

    user = asyncio.run(
        get_or_create_feishu_user(
            db,
            union_id="on_union",
            open_id="ou_open",
            email="ALICE@example.com",
            name="Alice Chen",
            username="alice",
        )
    )

    assert user is existing
    assert user.external_task_user_id == "external-subkey"
    assert user.feishu_union_id == "on_union"
    assert user.feishu_open_id == "ou_open"
    assert user.auth_source == "external_task"
    db.add.assert_not_called()
    db.commit.assert_awaited_once()


def test_feishu_identity_refuses_ambiguous_email_mapping():
    db = MagicMock()
    db.execute = AsyncMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    db.execute.side_effect = [
        _Result([]),
        _Result([]),
        _Result([
            PlatformUser(id="1", name="User One", email="shared@example.com"),
            PlatformUser(id="2", name="User Two", email="shared@example.com"),
        ]),
    ]

    with pytest.raises(AuthError, match="企业邮箱"):
        asyncio.run(
            get_or_create_feishu_user(
                db,
                union_id="on_union",
                open_id="",
                email="shared@example.com",
                name="User Three",
            )
        )
