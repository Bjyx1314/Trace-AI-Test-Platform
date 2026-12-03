"""平台角色与菜单权限的统一定义。"""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


MENU_CATALOG = [
    {"key": "/", "label": "质量看板", "group": "概览", "admin_only": False},
    {"key": "/requirements", "label": "需求列表", "group": "测试管理", "admin_only": False},
    {"key": "/testcases", "label": "用例库", "group": "测试管理", "admin_only": False},
    {"key": "/executions", "label": "执行历史", "group": "测试管理", "admin_only": False},
    {"key": "/defects", "label": "缺陷复核", "group": "测试管理", "admin_only": False},
    {"key": "/code-deps", "label": "代码依赖图谱", "group": "AI 执行", "admin_only": False},
    {"key": "/page-cache", "label": "页面结构缓存", "group": "AI 执行", "admin_only": False},
    {"key": "/data-orchestration", "label": "数据编排", "group": "AI 执行", "admin_only": True},
    {"key": "/project-settings", "label": "项目设置", "group": "系统", "admin_only": False},
    {"key": "/quality-rules", "label": "质量规则", "group": "系统", "admin_only": True},
    {"key": "/frameworks", "label": "框架仓库", "group": "系统", "admin_only": True},
    {"key": "/enums", "label": "枚举管理", "group": "系统", "admin_only": True},
    {"key": "/app-login-recipes", "label": "App 登录配方", "group": "系统", "admin_only": True},
    {"key": "/users", "label": "用户与角色", "group": "系统", "admin_only": True},
    {"key": "/system-settings", "label": "系统设置", "group": "系统", "admin_only": True},
]

ALL_MENU_KEYS = [item["key"] for item in MENU_CATALOG]
DEFAULT_USER_MENU_KEYS = [item["key"] for item in MENU_CATALOG if not item["admin_only"]]
ADMIN_ONLY_MENU_KEYS = {item["key"] for item in MENU_CATALOG if item["admin_only"]}


def normalize_menu_keys(menu_keys: list[str] | None, *, allow_admin: bool = False) -> list[str]:
    """校验、去重并按目录顺序返回菜单 key。"""
    requested = {str(key).strip() for key in (menu_keys or []) if str(key).strip()}
    unknown = requested - set(ALL_MENU_KEYS)
    if unknown:
        raise ValueError(f"未知菜单：{'、'.join(sorted(unknown))}")
    if not allow_admin:
        protected = requested & ADMIN_ONLY_MENU_KEYS
        if protected:
            labels = [item["label"] for item in MENU_CATALOG if item["key"] in protected]
            raise ValueError(f"管理员专属菜单不能分配给自定义角色：{'、'.join(labels)}")
    return [key for key in ALL_MENU_KEYS if key in requested]


async def ensure_builtin_roles(db: AsyncSession) -> None:
    """确保老库升级后也存在内置管理员/普通用户角色。"""
    from app.models import PlatformRole

    rows = (await db.execute(
        select(PlatformRole).where(PlatformRole.key.in_(["admin", "user"]))
    )).scalars().all()
    by_key = {row.key: row for row in rows}
    changed = False
    if "admin" not in by_key:
        db.add(PlatformRole(key="admin", name="管理员", menu_keys=list(ALL_MENU_KEYS), is_system=True))
        changed = True
    elif by_key["admin"].menu_keys != ALL_MENU_KEYS:
        by_key["admin"].menu_keys = list(ALL_MENU_KEYS)
        changed = True
    if "user" not in by_key:
        db.add(PlatformRole(key="user", name="普通用户", menu_keys=list(DEFAULT_USER_MENU_KEYS), is_system=True))
        changed = True
    if changed:
        await db.commit()


async def role_access(db: AsyncSession, role_key: str | None) -> dict:
    """返回角色展示名和菜单；管理员始终拥有全部菜单。"""
    from app.models import PlatformRole

    key = (role_key or "user").strip() or "user"
    if key == "admin":
        return {"role": "admin", "role_name": "管理员", "menu_keys": list(ALL_MENU_KEYS)}
    role = (await db.execute(select(PlatformRole).where(PlatformRole.key == key))).scalar_one_or_none()
    if not role:
        return {"role": key, "role_name": key, "menu_keys": []}
    return {"role": role.key, "role_name": role.name, "menu_keys": list(role.menu_keys or [])}


async def current_user_access(db: AsyncSession, current_user: dict) -> dict:
    """JWT 只负责认证，角色和菜单以数据库当前值为准，配置修改无需重新登录。"""
    from app.models import PlatformUser

    uid = current_user.get("uid")
    user = await db.get(PlatformUser, uid) if uid and uid != "mock-admin" else None
    if uid and uid != "mock-admin" and not user:
        raise HTTPException(status_code=401, detail="登录用户不存在，请重新登录")
    if user and not user.is_active:
        raise HTTPException(status_code=403, detail="账号已被禁用，请联系管理员")
    if user:
        access = await role_access(db, user.role)
        return {
            "id": user.id,
            "sub": current_user.get("sub"),
            "external_task_user_id": user.external_task_user_id,
            "username": user.username,
            "name": user.name,
            "email": user.email,
            "auth_source": user.auth_source,
            **access,
        }
    access = await role_access(db, current_user.get("role"))
    return {**current_user, **access}
