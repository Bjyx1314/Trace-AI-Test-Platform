"""图谱节点/边幂等 upsert（运行时映射：用例 → 页面 → 接口，由 runtime_collector 写入）。

代码事实（文件/符号依赖）不在平台建图，归 Guardian；平台图谱只保留测试侧的业务映射。
打 seen_in_version 供陈旧性治理续期。
"""
from __future__ import annotations
import logging

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import GraphNode, GraphEdge

logger = logging.getLogger(__name__)


async def upsert_node(db: AsyncSession, *, node_id: str, node_type: str, name: str,
                      repo: str | None = None, attrs: dict | None = None,
                      seen_in_version: str | None = None) -> None:
    stmt = pg_insert(GraphNode).values(
        node_id=node_id, node_type=node_type, name=name, repo=repo,
        attrs=attrs or {}, seen_in_version=seen_in_version, status="active",
    ).on_conflict_do_update(
        index_elements=[GraphNode.node_id],
        set_={"name": name, "repo": repo, "attrs": attrs or {},
              "seen_in_version": seen_in_version, "status": "active"},
    )
    await db.execute(stmt)


async def upsert_edge(db: AsyncSession, *, from_node: str, to_node: str, edge_type: str,
                      source: str = "static_scan", confidence: float = 1.0,
                      evidence: str | None = None, seen_in_version: str | None = None) -> None:
    stmt = pg_insert(GraphEdge).values(
        from_node=from_node, to_node=to_node, edge_type=edge_type, source=source,
        confidence=confidence, evidence=evidence, seen_in_version=seen_in_version, status="active",
    ).on_conflict_do_update(
        constraint="uq_graph_edge",
        set_={"confidence": confidence, "evidence": evidence,
              "seen_in_version": seen_in_version, "status": "active"},
    )
    await db.execute(stmt)
