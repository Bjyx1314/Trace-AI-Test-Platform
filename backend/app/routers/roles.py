"""平台角色与菜单权限管理。"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_user, require_admin
from app.models import PlatformRole, PlatformUser
from app.services.menu_permissions import (
    ALL_MENU_KEYS,
    MENU_CATALOG,
    current_user_access,
    ensure_builtin_roles,
    normalize_menu_keys,
)

router = APIRouter(prefix="/api/roles", tags=["roles"])


class RoleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    menu_keys: list[str] = Field(default_factory=list)


class RoleUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    menu_keys: list[str] | None = None


def _out(role: PlatformRole, user_count: int = 0) -> dict:
    menus = list(ALL_MENU_KEYS) if role.key == "admin" else list(role.menu_keys or [])
    return {
        "id": role.id,
        "key": role.key,
        "name": role.name,
        "menu_keys": menus,
        "is_system": role.is_system,
        "user_count": user_count,
        "created_at": role.created_at.isoformat() if role.created_at else None,
    }


@router.get("/me")
async def my_role_access(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await current_user_access(db, current_user)


@router.get("/menu-catalog")
async def menu_catalog(_: dict = Depends(require_admin)):
    return MENU_CATALOG


@router.get("")
async def list_roles(db: AsyncSession = Depends(get_db), _: dict = Depends(require_admin)):
    await ensure_builtin_roles(db)
    counts = dict((await db.execute(
        select(PlatformUser.role, func.count(PlatformUser.id)).group_by(PlatformUser.role)
    )).all())
    roles = (await db.execute(select(PlatformRole).order_by(PlatformRole.is_system.desc(), PlatformRole.created_at))).scalars().all()
    return [_out(role, int(counts.get(role.key, 0))) for role in roles]


@router.post("", status_code=201)
async def create_role(body: RoleCreate, db: AsyncSession = Depends(get_db), _: dict = Depends(require_admin)):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "角色名称不能为空")
    exists = (await db.execute(select(PlatformRole).where(func.lower(PlatformRole.name) == name.lower()))).scalar_one_or_none()
    if exists:
        raise HTTPException(409, "角色名称已存在")
    try:
        menus = normalize_menu_keys(body.menu_keys)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    role = PlatformRole(
        key=f"role_{uuid.uuid4().hex[:8]}",
        name=name,
        menu_keys=menus,
        is_system=False,
    )
    db.add(role)
    await db.commit()
    await db.refresh(role)
    return _out(role)


@router.patch("/{role_id}")
async def update_role(role_id: str, body: RoleUpdate, db: AsyncSession = Depends(get_db), _: dict = Depends(require_admin)):
    role = await db.get(PlatformRole, role_id)
    if not role:
        raise HTTPException(404, "角色不存在")
    if role.key == "admin":
        raise HTTPException(400, "管理员角色固定拥有全部菜单，不能修改")
    if body.name is not None:
        name = body.name.strip()
        if not name:
            raise HTTPException(400, "角色名称不能为空")
        exists = (await db.execute(select(PlatformRole).where(
            func.lower(PlatformRole.name) == name.lower(), PlatformRole.id != role.id
        ))).scalar_one_or_none()
        if exists:
            raise HTTPException(409, "角色名称已存在")
        role.name = name
    if body.menu_keys is not None:
        try:
            role.menu_keys = normalize_menu_keys(body.menu_keys)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    await db.commit()
    await db.refresh(role)
    count = (await db.execute(select(func.count(PlatformUser.id)).where(PlatformUser.role == role.key))).scalar_one()
    return _out(role, int(count))


@router.delete("/{role_id}", status_code=204)
async def delete_role(role_id: str, db: AsyncSession = Depends(get_db), _: dict = Depends(require_admin)):
    role = await db.get(PlatformRole, role_id)
    if not role:
        raise HTTPException(404, "角色不存在")
    if role.is_system:
        raise HTTPException(400, "内置角色不能删除")
    count = (await db.execute(select(func.count(PlatformUser.id)).where(PlatformUser.role == role.key))).scalar_one()
    if count:
        raise HTTPException(409, f"该角色仍有 {count} 个用户，请先调整用户角色")
    await db.delete(role)
    await db.commit()
