"""业务仓库登记 CRUD（代码变更分析「下拉选择仓库名」的数据源）。

职责边界：平台**不持有业务仓库与 git 凭证**——代码变更分析的代码由 Guardian 拉取并提供变更集。
登记只用于标识仓库（名称、地址、默认分支），不再保存 token；地址里带的用户名密码一律剥掉，
历史数据里残留的凭证在输出时也脱敏，不回传前端。
"""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_user
from app.models import BusinessRepo

router = APIRouter(prefix="/api/business-repos", tags=["business-repos"])

_USERINFO = re.compile(r"(//)[^@/]*@")
_SENSITIVE_QUERY_KEYS = {
    "access_token", "api_key", "key", "password", "pat", "private_token", "secret", "token",
}


def strip_credentials(url: str) -> str:
    """移除仓库 URL 的 userinfo 和常见凭据查询参数，避免持久化或回传密钥。"""
    value = (url or "").strip()
    try:
        parts = urlsplit(value)
        if not parts.scheme or not parts.netloc:
            return _USERINFO.sub(r"\1", value)
        host = parts.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        netloc = f"{host}:{parts.port}" if parts.port else host
        query = urlencode([
            (key, item) for key, item in parse_qsl(parts.query, keep_blank_values=True)
            if key.lower() not in _SENSITIVE_QUERY_KEYS
        ])
        return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))
    except ValueError:
        return _USERINFO.sub(r"\1", value)


class BusinessRepoIn(BaseModel):
    name: str
    git_url: str
    default_branch: str = "master"
    token: str | None = None  # 已废弃：平台不再保存仓库凭证，传了也忽略（兼容旧前端）
    project_id: str | None = None
    clone_depth: int = 50
    enabled: bool = True


def _out(r: BusinessRepo) -> dict:
    return {
        "id": r.id, "name": r.name, "git_url": strip_credentials(r.git_url),
        "default_branch": r.default_branch, "project_id": r.project_id,
        "enabled": r.enabled,
        "created_at": r.created_at,
    }


@router.get("")
async def list_repos(project_id: str | None = None, db: AsyncSession = Depends(get_db),
                     _: dict = Depends(get_current_user)):
    """列出可用业务仓（含全局 project_id=null；enabled=True）。"""
    stmt = select(BusinessRepo).where(BusinessRepo.enabled.is_(True))
    if project_id:
        stmt = stmt.where(or_(BusinessRepo.project_id == project_id, BusinessRepo.project_id.is_(None)))
    stmt = stmt.order_by(BusinessRepo.created_at.desc())
    return [_out(r) for r in (await db.execute(stmt)).scalars().all()]


@router.post("", status_code=201)
async def create_repo(body: BusinessRepoIn, db: AsyncSession = Depends(get_db),
                      current_user: dict = Depends(get_current_user)):
    if not body.name or not body.git_url:
        raise HTTPException(400, "name 与 git_url 必填")
    r = BusinessRepo(
        name=body.name, git_url=strip_credentials(body.git_url),
        default_branch=body.default_branch or "master",
        token=None, project_id=body.project_id, clone_depth=body.clone_depth,
        enabled=body.enabled,
    )
    db.add(r)
    await db.commit()
    await db.refresh(r)
    return _out(r)


@router.delete("/{repo_id}", status_code=204)
async def delete_repo(repo_id: str, db: AsyncSession = Depends(get_db),
                      current_user: dict = Depends(get_current_user)):
    r = await db.get(BusinessRepo, repo_id)
    if not r:
        raise HTTPException(404, "仓库登记不存在")
    await db.delete(r)
    await db.commit()
