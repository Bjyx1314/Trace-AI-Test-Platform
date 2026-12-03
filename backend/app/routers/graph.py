"""测试侧业务映射图谱 router（方案 9，阶段五）：查询、影响面扩散、页面种子、陈旧治理。

图谱只含测试侧映射（用例 → 页面 → 接口，执行/录制时回补）。代码事实（文件/符号依赖）归
Guardian：原「扫描业务仓库建图」（POST /api/graph/scan，LLM 读代码）已下线——平台不持有代码。
"""
from __future__ import annotations
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select, func as sqlfunc
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_user
from app.models import GraphNode, GraphEdge
from app.services.graph import expander, runtime_collector, staleness

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/graph", tags=["graph"])


@router.post("/scan", status_code=410)
async def scan_retired():
    """已下线：代码事实由 Guardian 提供，平台不再克隆仓库、不再用 LLM 扫代码建图。"""
    raise HTTPException(410, "代码扫描建图已下线：代码依赖与影响面由 Guardian 提供（系统设置 → Guardian）")


@router.post("/seed-pages", status_code=200)
async def seed_pages(project_id: str | None = None, db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """页面缓存 → Page 节点种子（方案 9.10-②，V4 全量前可用）。"""
    n = await runtime_collector.seed_pages_from_cache(db, project_id)
    return {"seeded": n}


@router.get("/nodes")
async def list_nodes(node_type: str | None = None, repo: str | None = None, q: str | None = None,
                     limit: int = Query(200, ge=1, le=1000), db: AsyncSession = Depends(get_db),
                     _: dict = Depends(get_current_user)):
    stmt = select(GraphNode).where(GraphNode.status == "active").limit(limit)
    if node_type:
        stmt = stmt.where(GraphNode.node_type == node_type)
    if repo:
        stmt = stmt.where(GraphNode.repo == repo)
    if q:
        stmt = stmt.where(GraphNode.name.ilike(f"%{q}%"))
    rows = (await db.execute(stmt)).scalars().all()
    return [{"node_id": n.node_id, "node_type": n.node_type, "name": n.name, "repo": n.repo,
             "attrs": n.attrs, "status": n.status} for n in rows]


@router.get("/expand")
async def expand_impact(node: str = Query(...), max_hops: int = Query(2, ge=1, le=3),
                        db: AsyncSession = Depends(get_db), _: dict = Depends(get_current_user)):
    """从某节点扩散影响面 + 证据链（方案 9.7）。"""
    return await expander.expand(db, [node], max_hops=max_hops)


@router.get("/stats")
async def graph_stats(db: AsyncSession = Depends(get_db), _: dict = Depends(get_current_user)):
    n = (await db.execute(select(sqlfunc.count()).select_from(GraphNode).where(GraphNode.status == "active"))).scalar_one()
    e = (await db.execute(select(sqlfunc.count()).select_from(GraphEdge).where(GraphEdge.status == "active"))).scalar_one()
    by_type = (await db.execute(
        select(GraphNode.node_type, sqlfunc.count()).where(GraphNode.status == "active").group_by(GraphNode.node_type)
    )).all()
    return {"nodes": n, "edges": e, "by_type": {t: c for t, c in by_type}}


class StaleRequest(BaseModel):
    current_version: str
    previous_versions: list[str] = []


@router.post("/maintenance/staleness")
async def run_staleness(body: StaleRequest, db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return await staleness.mark_stale(db, body.current_version, body.previous_versions)
