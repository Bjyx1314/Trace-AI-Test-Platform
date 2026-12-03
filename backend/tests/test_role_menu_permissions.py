import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.dependencies import get_current_user, require_admin
from app.main import app
from app.models import PlatformRole, PlatformUser
from app.routers.auth import _platform_login_response
from app.routers import roles as roles_router
from app.routers import users as users_router
from app.routers.data_registries import list_scenarios
from app.services.menu_permissions import (
    ADMIN_ONLY_MENU_KEYS,
    ALL_MENU_KEYS,
    DEFAULT_USER_MENU_KEYS,
    MENU_CATALOG,
    current_user_access,
    normalize_menu_keys,
    role_access,
)


class _Result:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value

    def scalar_one(self):
        return self.value

    def scalars(self):
        return self

    def all(self):
        return self.value


class _Db:
    def __init__(self, *, user=None, role=None):
        self.user = user
        self.role = role

    async def get(self, model, key):
        return self.user if model is PlatformUser and self.user and self.user.id == key else None

    async def execute(self, _stmt):
        return _Result(self.role)


def test_menu_catalog_has_unique_stable_keys_and_safe_user_defaults():
    assert len(ALL_MENU_KEYS) == len(set(ALL_MENU_KEYS)) == len(MENU_CATALOG)
    assert "/users" in ADMIN_ONLY_MENU_KEYS
    assert not (set(DEFAULT_USER_MENU_KEYS) & ADMIN_ONLY_MENU_KEYS)
    assert {"/", "/requirements", "/testcases"}.issubset(DEFAULT_USER_MENU_KEYS)


def test_normalize_menu_keys_orders_deduplicates_and_rejects_protected_or_unknown():
    assert normalize_menu_keys(["/testcases", "/", "/testcases"]) == ["/", "/testcases"]
    with pytest.raises(ValueError, match="未知菜单"):
        normalize_menu_keys(["/not-exists"])
    with pytest.raises(ValueError, match="管理员专属"):
        normalize_menu_keys(["/users"])
    assert normalize_menu_keys(["/users"], allow_admin=True) == ["/users"]


def test_role_access_admin_is_always_full_and_custom_uses_saved_menus():
    admin = asyncio.run(role_access(_Db(), "admin"))
    assert admin["menu_keys"] == ALL_MENU_KEYS

    role = PlatformRole(id="r1", key="role_dev", name="研发", menu_keys=["/requirements", "/code-deps"])
    custom = asyncio.run(role_access(_Db(role=role), "role_dev"))
    assert custom == {
        "role": "role_dev",
        "role_name": "研发",
        "menu_keys": ["/requirements", "/code-deps"],
    }


def test_current_user_access_reads_latest_database_role_not_stale_jwt_role():
    user = PlatformUser(id="u1", username="dev", name="开发甲", role="role_dev", is_active=True, auth_source="local")
    role = PlatformRole(id="r1", key="role_dev", name="研发", menu_keys=["/code-deps"])
    access = asyncio.run(current_user_access(
        _Db(user=user, role=role),
        {"uid": "u1", "sub": "dev", "role": "admin", "name": "旧令牌"},
    ))
    assert access["role"] == "role_dev"
    assert access["role_name"] == "研发"
    assert access["menu_keys"] == ["/code-deps"]


def test_current_user_access_rejects_deleted_or_disabled_users():
    with pytest.raises(HTTPException, match="登录用户不存在") as deleted:
        asyncio.run(current_user_access(_Db(), {"uid": "deleted", "role": "admin"}))
    assert deleted.value.status_code == 401

    disabled_user = PlatformUser(id="u2", username="disabled", role="user", is_active=False)
    with pytest.raises(HTTPException, match="账号已被禁用") as disabled:
        asyncio.run(current_user_access(_Db(user=disabled_user), {"uid": "u2", "role": "user"}))
    assert disabled.value.status_code == 403


def test_login_response_includes_current_role_menus_and_username():
    user = PlatformUser(
        id="u3", username="developer", name="开发乙", role="role_dev",
        is_active=True, auth_source="local",
    )
    role = PlatformRole(id="r3", key="role_dev", name="研发", menu_keys=["/requirements"])
    response = asyncio.run(_platform_login_response(_Db(user=user, role=role), user))
    assert response["jwt"]
    assert response["user"]["username"] == "developer"
    assert response["user"]["role_name"] == "研发"
    assert response["user"]["menu_keys"] == ["/requirements"]


def test_require_admin_uses_latest_database_role(monkeypatch):
    monkeypatch.setattr("app.dependencies.settings.mock_mode", False)
    downgraded = PlatformUser(id="u4", username="former-admin", role="user", is_active=True)
    monkeypatch.setattr("app.dependencies.verify_platform_jwt", lambda _: {"uid": "u4", "role": "admin"})
    current = asyncio.run(get_current_user("Bearer old-token", _Db(user=downgraded)))
    assert current["role"] == "user"
    with pytest.raises(HTTPException, match="需要管理员权限") as exc:
        asyncio.run(require_admin(current))
    assert exc.value.status_code == 403


def test_sensitive_configuration_writes_require_admin_dependency():
    protected = {
        ("/api/app-login-recipes", "POST"),
        ("/api/app-login-recipes/{recipe_id}", "PUT"),
        ("/api/app-login-recipes/{recipe_id}", "DELETE"),
        ("/api/data-object-schemas", "POST"),
        ("/api/data-capabilities", "POST"),
        ("/api/data-capabilities/{cap_id}/activate", "POST"),
        ("/api/data-capabilities/{cap_id}/disable", "POST"),
        ("/api/data-capabilities/{cap_id}", "DELETE"),
        ("/api/data-scenarios", "POST"),
        ("/api/data-scenarios/{scn_id}/publish", "POST"),
        ("/api/data-scenarios/{scn_id}", "DELETE"),
    }
    for path, method in protected:
        route = next(r for r in app.routes if getattr(r, "path", None) == path and method in getattr(r, "methods", set()))
        assert require_admin in {dep.call for dep in route.dependant.dependencies}, (path, method)


def test_requirement_and_framework_routes_require_authentication():
    for route in app.routes:
        tags = set(getattr(route, "tags", []) or [])
        methods = set(getattr(route, "methods", set()) or set())
        needs_auth = "frameworks" in tags or ("requirements" in tags and bool(methods & {"POST", "PUT", "PATCH", "DELETE"}))
        if needs_auth:
            assert get_current_user in {dep.call for dep in route.dependant.dependencies}, route.path


def test_scenario_credentials_are_only_returned_to_admins():
    scenario = SimpleNamespace(**{
        "id": "s1", "scenario_id": "checkout", "version": "1", "name": "下单",
        "data_type": "order", "provides": {}, "supported_schema_versions": [],
        "supported_environments": ["sit"], "supported_constraints": {}, "guarantees": [],
        "workflow": [], "postconditions": [], "outputs": {}, "credentials": {"token": "secret"},
        "status": "ACTIVE", "owner": "qa",
    })
    db = _Db(role=[scenario])
    normal = asyncio.run(list_scenarios(db, {"role": "user"}))
    admin = asyncio.run(list_scenarios(db, {"role": "admin"}))
    assert "credentials" not in normal[0]
    assert admin[0]["credentials"] == {"token": "secret"}


def test_role_model_has_database_foreign_key():
    foreign_keys = PlatformUser.__table__.c.role.foreign_keys
    assert {fk.target_fullname for fk in foreign_keys} == {"platform_roles.key"}


class _RoleDb:
    def __init__(self, *, role=None, results=()):
        self.role = role
        self.results = list(results)
        self.added = []
        self.deleted = []

    async def get(self, _model, _key):
        return self.role

    async def execute(self, _stmt):
        return _Result(self.results.pop(0))

    def add(self, value):
        if not value.id:
            value.id = "role-new"
        self.added.append(value)

    async def commit(self):
        pass

    async def refresh(self, _value):
        pass

    async def delete(self, value):
        self.deleted.append(value)


def test_admin_role_cannot_be_modified_and_used_role_cannot_be_deleted():
    admin = PlatformRole(id="ra", key="admin", name="管理员", menu_keys=[], is_system=True)
    with pytest.raises(HTTPException, match="不能修改") as immutable:
        asyncio.run(roles_router.update_role("ra", roles_router.RoleUpdate(name="超级管理员"), _RoleDb(role=admin), {}))
    assert immutable.value.status_code == 400

    custom = PlatformRole(id="rc", key="role_dev", name="研发", menu_keys=[], is_system=False)
    with pytest.raises(HTTPException, match="仍有 1 个用户") as in_use:
        asyncio.run(roles_router.delete_role("rc", _RoleDb(role=custom, results=[1]), {}))
    assert in_use.value.status_code == 409


def test_custom_role_crud_success_path():
    create_db = _RoleDb(results=[None])
    created = asyncio.run(roles_router.create_role(
        roles_router.RoleCreate(name="研发", menu_keys=["/requirements"]), create_db, {},
    ))
    assert created["id"] == "role-new" and created["menu_keys"] == ["/requirements"]

    role = create_db.added[0]
    update_db = _RoleDb(role=role, results=[None, 0])
    updated = asyncio.run(roles_router.update_role(
        role.id, roles_router.RoleUpdate(name="研发团队", menu_keys=["/code-deps"]), update_db, {},
    ))
    assert updated["name"] == "研发团队" and updated["menu_keys"] == ["/code-deps"]

    delete_db = _RoleDb(role=role, results=[0])
    asyncio.run(roles_router.delete_role(role.id, delete_db, {}))
    assert delete_db.deleted == [role]


class _UserRoleDb:
    def __init__(self, role, user):
        self.role = role
        self.user = user

    async def execute(self, _stmt):
        return _Result(self.role)

    async def get(self, model, _key):
        return self.user if model is PlatformUser else self.role


def test_user_role_assignment_rejects_unknown_role_and_self_downgrade():
    with pytest.raises(HTTPException, match="所选角色不存在"):
        asyncio.run(users_router.update_user_role(
            "u1", users_router.RoleUpdate(role="missing"), _UserRoleDb(None, None), {"uid": "admin"},
        ))

    user = PlatformUser(id="admin", username="admin", role="admin", is_active=True)
    normal = PlatformRole(id="ru", key="user", name="普通用户", menu_keys=[], is_system=True)
    with pytest.raises(HTTPException, match="不能降级自己的权限"):
        asyncio.run(users_router.update_user_role(
            "admin", users_router.RoleUpdate(role="user"), _UserRoleDb(normal, user), {"uid": "admin"},
        ))
