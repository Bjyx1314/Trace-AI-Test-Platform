"""代码影响分析 router（手动触发，platform mode）。方案 8。

职责边界：**代码由 Guardian 提供**——平台不克隆业务仓库、不持有 git 凭证、不扫代码建图。
- repo_branch（正式入口）：选登记仓库 + 分支/commit，向 Guardian 要变更集（guardian_change_set），
  平台只做测试侧的事：静态分类 → LLM 功能点分析 → 用例生成 / 回归标记；
- local_path：本地开发调试用（读开发机上的仓库），部署环境不使用；
- paste_diff：入口已下线，仅兼容历史记录。
先落 ChangeImpactRecord(pending) 幂等，后台执行，失败不阻塞。
分析成功后若关联需求，触发阶段 B 增量（缺口用例 + 已有用例标需回归）。
"""
from __future__ import annotations
import asyncio
import logging
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, Query
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db, AsyncSessionLocal
from app.config import settings
from app.dependencies import get_current_user
from app.models import ChangeImpactRecord, BusinessRepo
from app.services import code_impact_runner

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/code-impact", tags=["code-impact"])


class RepoTarget(BaseModel):
    """多仓库分析中的一个仓库：name 是 Guardian 仓库名（GET /repos 列出）。"""
    name: str
    target_branch: str | None = None
    commit_id: str | None = None        # 填则按该 commit，否则按分支最新
    base_branch: str | None = None      # 分支或旧 commit，缺省 master


class AnalyzeRequest(BaseModel):
    trigger_mode: str = "repo_branch"  # repo_branch / local_path（paste_diff 入口已下线，仅保留历史记录兼容）
    requirement_id: str | None = None
    project_id: str | None = None      # 未关联需求时据此去项目用例库匹配存量用例；关联需求时以需求的项目为准
    # repo_branch 多仓库（正式入口）：一个需求改了几个仓库就传几个，合并成一次分析
    repos: list[RepoTarget] | None = None
    # paste_diff
    diff_text: str | None = None
    repo_label: str | None = None
    # local_path
    repo_path: str | None = None
    # repo_branch 单仓库（老入口，兼容保留：平台登记的仓库 + 目标分支 + commit id）
    business_repo_id: str | None = None
    base_branch: str | None = None      # 缺省 master
    target_branch: str | None = None    # 目标分支（commit 所在分支）
    commit_id: str | None = None        # 目标 commit（填则 checkout 到该 commit 与 master 比对）
    mr_id: str | None = None


def _out(rec: ChangeImpactRecord) -> dict:
    return {
        "impact_id": rec.id,
        "requirement_id": rec.requirement_id,
        "project_id": rec.project_id,
        "business_repo_id": rec.business_repo_id,
        "trigger_mode": rec.trigger_mode,
        "mr_id": rec.mr_id,
        "repo_label": rec.repo_label,
        "base_branch": rec.base_branch,
        "target_branch": rec.target_branch,
        "head_sha": rec.head_sha,
        "repo_targets": rec.repo_targets,
        "status": rec.status,
        "analysis_status": rec.status,  # 前端契约别名
        "schema_version": rec.schema_version,
        "impact_json": rec.impact_json,
        "error_message": rec.error_message,
        "created_at": rec.created_at,
        "finished_at": rec.finished_at,
        **(rec.impact_json or {}),  # 展开 change_summary/impact_scope/... 便于前端直接读
    }


@router.get("/repos")
async def list_repos(_: dict = Depends(get_current_user)):
    """可分析的仓库清单——以 Guardian 为准（代码与图谱都在 Guardian），平台不另行登记。"""
    from app.services import guardian_client
    try:
        return await guardian_client.list_repos()
    except guardian_client.ChangeSetUnavailable as e:
        raise HTTPException(502, f"取 Guardian 仓库清单失败：{e}")


@router.get("/graph/search")
async def graph_search(repo: str = Query(...), q: str = Query(..., min_length=1), limit: int = Query(50, le=200),
                       _: dict = Depends(get_current_user)):
    """代码图谱浏览：按文件路径 / 类名 / 方法名 / 表名 / 接口路径找图谱节点。"""
    from app.services import guardian_client
    try:
        return await guardian_client.graph_browse(repo, {"action": "search", "query": q, "limit": limit})
    except guardian_client.ChangeSetUnavailable as e:
        raise HTTPException(502, f"查 Guardian 图谱失败：{e}")


@router.get("/graph/node")
async def graph_node(repo: str = Query(...), iri: str = Query(...), _: dict = Depends(get_current_user)):
    """代码图谱浏览：一个节点依赖谁、被谁依赖（符号归到所在文件汇总）。"""
    from app.services import guardian_client
    try:
        return await guardian_client.graph_browse(repo, {"action": "node", "iri": iri})
    except guardian_client.ChangeSetUnavailable as e:
        raise HTTPException(502, f"查 Guardian 图谱失败：{e}")


@router.get("/graph/locate")
async def graph_locate(q: str = Query(..., min_length=2), _: dict = Depends(get_current_user)):
    """按接口地址跨仓库定位：/service-api/x/y 按服务前缀解析到后端仓库，给出声明处与前端调用方；
    不带前缀的 /x/y 在全部仓库里找。"""
    from app.services import guardian_client
    try:
        return await guardian_client.graph_browse(None, {"action": "locate", "query": q})
    except guardian_client.ChangeSetUnavailable as e:
        raise HTTPException(502, f"查 Guardian 图谱失败：{e}")


@router.get("/graph/apis")
async def graph_apis(repo: str = Query(...), _: dict = Depends(get_current_user)):
    """仓库接口总览：后端仓库声明的接口及各被哪些前端调用；前端仓库调用了哪些后端接口。"""
    from app.services import guardian_client
    try:
        return await guardian_client.graph_browse(repo, {"action": "apis"})
    except guardian_client.ChangeSetUnavailable as e:
        raise HTTPException(502, f"查 Guardian 图谱失败：{e}")


def _validate_targets(repos: list[RepoTarget]) -> list[RepoTarget]:
    names = [r.name.strip() for r in repos]
    if not all(names):
        raise HTTPException(400, "仓库名不能为空")
    dup = {n for n in names if names.count(n) > 1}
    if dup:
        raise HTTPException(400, f"仓库重复：{'、'.join(sorted(dup))}（同一仓库只能选一次）")
    for r in repos:
        if not ((r.target_branch or "").strip() or (r.commit_id or "").strip()):
            raise HTTPException(400, f"仓库 {r.name} 必须填目标分支或 commit id")
    return repos


def _targets_summary(repos: list[RepoTarget]) -> tuple[str, str, str | None]:
    """(repo_label, base_branch, target_branch)：列表页展示用的汇总口径。"""
    label = "、".join(r.name for r in repos)
    bases = {r.base_branch or "master" for r in repos}
    targets = {r.commit_id or r.target_branch for r in repos}
    base = bases.pop() if len(bases) == 1 else "多个基准"
    target = targets.pop() if len(targets) == 1 else "多个分支"
    return label[:200], base[:100], (target or "")[:100] or None


def _validate_local_path_mode(trigger_mode: str, repo_path: str | None) -> None:
    """本机路径只允许显式 mock 开发态，避免部署环境读取任意服务器目录。"""
    if trigger_mode != "local_path":
        return
    if not repo_path:
        raise HTTPException(400, "local_path 模式必须提供 repo_path")
    if not settings.mock_mode:
        raise HTTPException(403, "部署环境不允许 local_path 模式，请使用 Guardian 仓库分析")


@router.post("/analyze", status_code=202)
async def analyze(body: AnalyzeRequest, background_tasks: BackgroundTasks,
                  db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    if body.trigger_mode == "paste_diff" and not body.diff_text:
        raise HTTPException(400, "paste_diff 模式必须提供 diff_text")
    _validate_local_path_mode(body.trigger_mode, body.repo_path)
    targets = _validate_targets(body.repos) if body.trigger_mode == "repo_branch" and body.repos else None
    if body.trigger_mode == "repo_branch" and not targets:
        if not body.business_repo_id:
            raise HTTPException(400, "repo_branch 模式必须选择仓库")
        if not (body.target_branch or body.commit_id):
            raise HTTPException(400, "repo_branch 模式必须提供 目标分支 或 commit id")

    base_branch = body.base_branch or "master"  # 基准固定 master（req 1）
    target_branch = body.target_branch
    repo_label = body.repo_label or body.repo_path
    if targets:
        repo_label, base_branch, target_branch = _targets_summary(targets)
    project_id = body.project_id
    if body.requirement_id:
        from app.models import Requirement
        req = await db.get(Requirement, body.requirement_id)
        if not req:
            raise HTTPException(404, "关联的需求不存在")
        project_id = req.project_id
    rec = ChangeImpactRecord(
        requirement_id=body.requirement_id,
        project_id=project_id,
        business_repo_id=None if targets else body.business_repo_id,
        trigger_mode=body.trigger_mode,
        mr_id=body.mr_id or (None if targets else body.commit_id),
        repo_label=repo_label,
        base_branch=base_branch,
        target_branch=target_branch,
        repo_targets=[{"name": t.name.strip(), "target_branch": t.target_branch, "commit_id": t.commit_id,
                       "base_branch": t.base_branch or "master"} for t in targets] if targets else None,
        status="pending",
    )
    db.add(rec)
    await db.commit()
    await db.refresh(rec)

    # 解析发起人 AI key(供 LLM 分析用；无 key 不阻塞——存量依赖面仍出、LLM 部分降级)
    try:
        from app.services.ai_key import resolve_user_ai_key
        ai_key = await resolve_user_ai_key(db, current_user)
    except Exception:
        ai_key = None

    background_tasks.add_task(
        _run_impact, rec.id, body.trigger_mode, body.diff_text,
        body.repo_path, body.business_repo_id, base_branch, body.target_branch, body.commit_id, ai_key,
    )
    return _out(rec)


@router.get("")
async def list_records(requirement_id: str | None = None, project_id: str | None = None,
                       limit: int = Query(50, ge=1, le=200), db: AsyncSession = Depends(get_db),
                       _: dict = Depends(get_current_user)):
    stmt = select(ChangeImpactRecord).order_by(ChangeImpactRecord.created_at.desc()).limit(limit)
    if requirement_id:
        stmt = stmt.where(ChangeImpactRecord.requirement_id == requirement_id)
    if project_id:  # 没记项目的老记录（未关联需求）照常列出，不让它们消失
        stmt = stmt.where(or_(ChangeImpactRecord.project_id == project_id, ChangeImpactRecord.project_id.is_(None)))
    recs = (await db.execute(stmt)).scalars().all()
    return [_out(r) for r in recs]


@router.get("/{impact_id}")
async def get_record(impact_id: str, db: AsyncSession = Depends(get_db),
                     _: dict = Depends(get_current_user)):
    rec = await db.get(ChangeImpactRecord, impact_id)
    if not rec:
        raise HTTPException(404, "记录不存在")
    return _out(rec)


@router.get("/{impact_id}/report.md")
async def get_report_md(impact_id: str, db: AsyncSession = Depends(get_db),
                        _: dict = Depends(get_current_user)):
    rec = await db.get(ChangeImpactRecord, impact_id)
    if not rec:
        raise HTTPException(404, "记录不存在")
    return Response(content=rec.impact_md or "（本次无影响分析报告）", media_type="text/markdown; charset=utf-8")


async def _stage_b_record(db: AsyncSession, impact_id: str) -> ChangeImpactRecord:
    rec = await db.get(ChangeImpactRecord, impact_id)
    if not rec:
        raise HTTPException(404, "记录不存在")
    if rec.status not in ("done", "degraded"):
        raise HTTPException(400, "影响分析尚未完成")
    if not (rec.requirement_id or rec.project_id):
        raise HTTPException(400, "该变更没有关联需求也没有所属项目，不知道去哪个用例库匹配")
    return rec


async def _clear_stage_b(db: AsyncSession, rec: ChangeImpactRecord, keep_generation: bool) -> None:
    """清掉上次阶段 B 的结果，页面据此显示「进行中」并轮询到新结果。"""
    impact = dict(rec.impact_json or {})
    impact.pop("case_match", None)
    if not keep_generation:
        impact.pop("generation", None)
    else:
        impact.setdefault("generation", {})
        impact["generation"] = {**impact["generation"], "rematching": True}
    rec.impact_json = impact
    await db.commit()


class GenerateCasesRequest(BaseModel):
    scenario_ids: list[str] | None = None  # 按回归范围生成：选中的场景（AS-1/CF-2…）；不传=为没有存量用例的场景生成


@router.post("/{impact_id}/generate-cases", status_code=202)
async def regenerate_cases(impact_id: str, background_tasks: BackgroundTasks, force: bool = False,
                           body: GenerateCasesRequest | None = None,
                           db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """生成用例。

    - 带 scenario_ids：只为选中的回归范围生成（不管有没有存量用例），沿用已有匹配结果，生成结果累加；
    - 不带：重跑阶段 B（匹配存量 + 为没有存量用例的场景生成）。已成功生成过的需 force=true，
      新生成的会与需求下已有用例（含上次生成的）去重，不会整批重复。
    """
    rec = await _stage_b_record(db, impact_id)
    if not rec.requirement_id:
        raise HTTPException(400, "该变更未关联需求，只能重新匹配存量用例，不能生成用例")
    scenario_ids = [s for s in (body.scenario_ids if body else None) or [] if s]
    if not scenario_ids and ((rec.impact_json or {}).get("generation") or {}).get("status") == "done" and not force:
        raise HTTPException(409, "本次变更的用例已生成，请到需求用例列表 Review；确需再生成请确认后重试")
    try:
        from app.services.ai_key import resolve_user_ai_key
        ai_key = await resolve_user_ai_key(db, current_user)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e))
    if scenario_ids:
        # 不清匹配结果，只标「生成中」：页面照常展示命中用例，轮询到 generating 消失为止
        impact = dict(rec.impact_json or {})
        impact["generation"] = {**(impact.get("generation") or {}), "generating": True}
        rec.impact_json = impact
        await db.commit()
    else:
        await _clear_stage_b(db, rec, keep_generation=False)
    background_tasks.add_task(_run_incremental_with_key, impact_id, ai_key, True, scenario_ids or None)
    return {"impact_id": impact_id, "status": "started"}


@router.post("/{impact_id}/rematch", status_code=202)
async def rematch_cases(impact_id: str, background_tasks: BackgroundTasks,
                        db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """只重新匹配存量用例（用例库更新后用）：刷新命中与回归标记，不生成新用例，上次的生成结果保留。"""
    rec = await _stage_b_record(db, impact_id)
    try:
        from app.services.ai_key import resolve_user_ai_key
        ai_key = await resolve_user_ai_key(db, current_user)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e))
    await _clear_stage_b(db, rec, keep_generation=True)
    background_tasks.add_task(_run_incremental_with_key, impact_id, ai_key, False)
    return {"impact_id": impact_id, "status": "started"}


@router.get("/{impact_id}/cases")
async def impact_cases(impact_id: str, db: AsyncSession = Depends(get_db),
                       _: dict = Depends(get_current_user)):
    """本次变更要回归的用例：存量命中（需调整/需回归）+ 本次生成的，供一键拉执行批次。

    still_flagged=该用例当前的回归标记仍是本次变更打的（执行通过或人工确认后变 false）。
    已删除的用例不返回（生成用例 Review 时选「复用老用例」会删掉草稿）。
    """
    from app.models import TestCase
    from app.routers.testcases import _build_case_out
    rec = await db.get(ChangeImpactRecord, impact_id)
    if not rec:
        raise HTTPException(404, "记录不存在")
    impact = rec.impact_json or {}
    groups: dict[str, str] = {}
    hit_scenarios: dict[str, list[str]] = {}
    for s in (impact.get("case_match") or {}).get("scenarios") or []:
        for h in s.get("hits") or []:
            cid = h.get("case_uuid")
            if not cid:
                continue
            if s.get("kind") == "changed" or groups.get(cid) != "adjust":
                groups[cid] = "adjust" if s.get("kind") == "changed" else "regression"
            hit_scenarios.setdefault(cid, []).append(s.get("scenario") or "")
    for cid in (impact.get("generation") or {}).get("case_ids") or []:
        groups.setdefault(cid, "generated")
    if not groups:
        return []
    cases = (await db.execute(select(TestCase).where(TestCase.id.in_(list(groups)),
                                                     TestCase.deleted_at.is_(None)))).scalars().all()
    order = {"adjust": 0, "regression": 1, "generated": 2}
    out = []
    for tc in cases:
        item = (await _build_case_out(db, tc)).model_dump(mode="json")
        item.update({"group": groups[tc.id], "still_flagged": tc.regression_impact_id == rec.id and bool(tc.regression_flag),
                     "hit_scenarios": hit_scenarios.get(tc.id, [])})
        out.append(item)
    out.sort(key=lambda x: (order[x["group"]], x.get("case_id") or ""))
    return out


async def _run_incremental_with_key(record_id: str, ai_key: str | None, generate: bool = True,
                                    scenario_ids: list[str] | None = None) -> None:
    from app.agents.llm import set_current_ai_key
    from app.routers.pipeline import run_impact_incremental
    set_current_ai_key(ai_key)
    try:
        await run_impact_incremental(record_id, generate=generate, scenario_ids=scenario_ids)
    except Exception as e:  # noqa: BLE001
        logger.warning("阶段B重跑失败 record=%s: %s", record_id, e)
        await _mark_stage_b_failed(record_id, e)


async def _mark_stage_b_failed(record_id: str, err: Exception) -> None:
    """阶段 B 抛异常时如实落一条失败结果，页面不至于一直显示「进行中」。"""
    async with AsyncSessionLocal() as db:
        rec = await db.get(ChangeImpactRecord, record_id)
        if not rec:
            return
        impact = dict(rec.impact_json or {})
        gen = {k: v for k, v in (impact.get("generation") or {}).items() if k not in ("rematching", "generating")}
        if gen.get("status") != "done":
            gen = {**gen, "status": "failed", "error": str(err)[:300]}
        impact["generation"] = gen
        rec.impact_json = impact
        await db.commit()


def _source_of(cs: dict) -> dict:
    return {
        "provider": "guardian",
        "product": cs.get("product"),
        "repo": cs.get("repo"),
        "base": cs.get("base"),
        "merge_base": cs.get("mergeBase"),
        "files": len(cs.get("files") or []),
        "diff_truncated": bool(cs.get("diffTruncated")),
        "fetch_error": cs.get("fetchError"),  # 有值 = Guardian 没拉到远端，用的可能是旧代码
    }


def _combined_source(named: list[tuple[str, dict]]) -> dict:
    """多仓库的变更来源：逐仓库明细 + 汇总口径（页面沿用 files/diff_truncated/fetch_error 三个字段提示）。"""
    per = [{"name": name, **_source_of(cs)} for name, cs in named]
    fetch_errors = [f"{p['name']}：{p['fetch_error']}" for p in per if p.get("fetch_error")]
    return {
        "provider": "guardian",
        "repos": per,
        "files": sum(p["files"] for p in per),
        "diff_truncated": any(p["diff_truncated"] for p in per),
        "fetch_error": "；".join(fetch_errors) or None,
    }


def _combined_head(named: list[tuple[str, dict]]) -> str:
    """多仓库缓存键：各仓库「名称 + 基线 + headSha」的组合摘要。任一仓库有新提交或换了基线，键就变。"""
    import hashlib
    import json
    key = sorted([name, cs.get("base") or "", cs.get("headSha") or ""] for name, cs in named)
    return "g:" + hashlib.sha256(json.dumps(key).encode("utf-8")).hexdigest()[:40]


async def _find_cache(db: AsyncSession, *, business_repo_id: str | None, base: str | None,
                      head_sha: str | None, exclude_id: str,
                      requirement_id: str | None = None) -> ChangeImpactRecord | None:
    """相同 commit 分析结果缓存（req 6）：同仓库 + 同 base + 同 head_sha + 同关联需求的已完成记录直接复用。

    多仓库记录没有 business_repo_id，head_sha 是组合摘要（g: 开头，已含仓库名与基线），按它匹配。
    关联需求也要相同：结果里的 req_point_ref 是按该需求的功能点对齐的，换需求复用会对错点。
    缺 changed_features 的旧格式结果不复用（下游生成用例依赖它）；分析口径升版（schema_version 不同）的也不复用。
    只复用 done：degraded 可能是 LLM 调用失败（网关限流/400）留下的空结果，复用它会让同一个
    commit 永远拿到失败结果、再也不重新分析。
    """
    multi = bool(head_sha and head_sha.startswith("g:"))
    if not head_sha or not (business_repo_id or multi):
        return None
    req_cond = (ChangeImpactRecord.requirement_id == requirement_id) if requirement_id \
        else ChangeImpactRecord.requirement_id.is_(None)
    repo_cond = ChangeImpactRecord.business_repo_id.is_(None) if multi \
        else ChangeImpactRecord.business_repo_id == business_repo_id
    stmt = (
        select(ChangeImpactRecord)
        .where(repo_cond,
               ChangeImpactRecord.base_branch == base,
               ChangeImpactRecord.head_sha == head_sha,
               req_cond,
               ChangeImpactRecord.status == "done",
               ChangeImpactRecord.schema_version == code_impact_runner.SCHEMA_VERSION,
               ChangeImpactRecord.id != exclude_id,
               ChangeImpactRecord.impact_json.isnot(None))
        .order_by(ChangeImpactRecord.finished_at.desc())
        .limit(5)
    )
    for rec in (await db.execute(stmt)).scalars().all():
        if isinstance((rec.impact_json or {}).get("changed_features"), list):
            return rec
    return None


# ── 后台执行 ────────────────────────────────────────────────────────────────
_GLOSSARY_MODULES = 40
_GLOSSARY_TITLES_PER_MODULE = 4
_GLOSSARY_TITLE_CHARS = 40


async def _business_glossary(db: AsyncSession, project_id: str | None) -> str | None:
    """项目用例库里的模块名 + 每模块几条用例标题，作为影响分析写需回归范围时的业务叫法参考。
    只取标题这类结构化短文本、有上限，不喂用例全文。"""
    if not project_id:
        return None
    from app.models import TestCase
    rows = (await db.execute(
        select(TestCase.modules, TestCase.title).where(
            TestCase.project_id == project_id, TestCase.deleted_at.is_(None),
        ).order_by(TestCase.in_library.desc(), TestCase.created_at.desc()).limit(2000)
    )).all()
    by_module: dict[str, list[str]] = {}
    for modules, title in rows:
        mod = (modules or ["未分模块"])[0] or "未分模块"
        titles = by_module.setdefault(mod, [])
        if title and len(titles) < _GLOSSARY_TITLES_PER_MODULE:
            titles.append(title[:_GLOSSARY_TITLE_CHARS])
    if not by_module:
        return None
    ranked = sorted(by_module.items(), key=lambda kv: -len(kv[1]))[:_GLOSSARY_MODULES]
    return "\n".join(f"- {mod}：{'；'.join(ts)}" for mod, ts in ranked)


async def _run_impact(record_id: str, trigger_mode: str, diff_text: str | None,
                      repo_path: str | None, business_repo_id: str | None,
                      base_branch: str | None, target_branch: str | None,
                      commit_id: str | None = None, ai_key: str | None = None):
    """后台：静态抽取变更 →（命中缓存则复用）→ LLM 只吃摘要跑分析 → 落库 → 阶段 B 增量。失败不阻塞。"""
    import hashlib
    from app.services import code_change_static, guardian_client
    from app.agents.llm import set_current_ai_key
    set_current_ai_key(ai_key)  # LLM 走发起人自己的 key（无 key 时分析降级，存量依赖面仍出）

    async with AsyncSessionLocal() as db:
        rec = await db.get(ChangeImpactRecord, record_id)
        if not rec:
            return
        rec.status = "running"
        await db.commit()

        req_context: str | None = None
        if rec.requirement_id:
            from app.models import Requirement
            req = await db.get(Requirement, rec.requirement_id)
            if req:
                # 功能点摘要（而非只有标题）：让影响分析能把变化点对齐到需求问题点(req_point_ref)
                from app.services.impact_generation import requirement_points_digest
                req_context = requirement_points_digest(req.title, req.analysis_result)
        try:
            glossary = await _business_glossary(db, rec.project_id)
        except Exception as e:  # noqa: BLE001 拿不到叫法参考不影响分析
            logger.info("业务叫法参考查询失败 record=%s: %s", record_id, e)
            glossary = None

        head_sha: str | None = None
        change_source: dict | None = None
        try:
            # 1) 静态抽取变更集（不调 LLM）
            if trigger_mode == "paste_diff":
                summary = code_change_static.extract_from_diff(diff_text or "")
                head_sha = "diff:" + hashlib.sha256((diff_text or "").encode("utf-8")).hexdigest()[:16]
                summary.head_sha = head_sha
            elif trigger_mode == "local_path":
                workspace = Path(repo_path or "")
                if not workspace.exists():
                    raise RuntimeError(f"本地路径不存在：{repo_path}")
                summary = code_change_static.extract_from_git(workspace, base_branch or "master", None)
                head_sha = summary.head_sha
            elif trigger_mode == "repo_branch":
                # 代码由 Guardian 提供：平台不持有业务仓库与 git 凭证（职责边界见 guardian_client）。
                # 给了 commit 就按 commit，否则按分支最新。
                if rec.repo_targets:
                    # 多仓库：并行向 Guardian 要各仓库变更集，任一仓库取不到即整体失败（原因带仓库名）
                    targets = rec.repo_targets
                    sets = await asyncio.gather(*[
                        guardian_client.change_set(t.get("commit_id") or t.get("target_branch"),
                                                   t.get("base_branch") or "master", repo=t["name"])
                        for t in targets])
                    named = [(t["name"], cs) for t, cs in zip(targets, sets)]
                    head_sha = _combined_head(named)
                    rec.repo_targets = [{**t, "head_sha": cs["headSha"]} for t, cs in zip(targets, sets)]
                    change_source = _combined_source(named)
                    build_summary = lambda: code_change_static.extract_from_change_sets(named)  # noqa: E731
                else:
                    br = await db.get(BusinessRepo, business_repo_id)
                    if not br:
                        raise RuntimeError("业务仓库登记不存在")
                    target = commit_id or target_branch or br.default_branch
                    cs = await guardian_client.change_set(target, base_branch or "master")
                    head_sha = cs["headSha"]
                    rec.repo_label = br.name
                    change_source = _source_of(cs)
                    build_summary = lambda: code_change_static.extract_from_change_set(cs)  # noqa: E731
                rec.head_sha = head_sha
                # 2) 缓存命中则复用（req 6）：按记录存储口径的 base_branch（"master"）匹配
                cached = await _find_cache(db, business_repo_id=rec.business_repo_id,
                                           base=rec.base_branch or "master",
                                           head_sha=head_sha, exclude_id=record_id,
                                           requirement_id=rec.requirement_id)
                if cached:
                    rec.status = cached.status
                    rec.schema_version = cached.schema_version
                    # 阶段 B 的派生结果（生成/存量匹配/图扩散）属于原记录，本记录重新跑
                    _derived = {"generation", "case_match", "reuse", "graph_expansion"}
                    rec.impact_json = {**{k: v for k, v in (cached.impact_json or {}).items() if k not in _derived},
                                       "_cached_from": cached.id, "change_source": change_source}
                    rec.impact_md = cached.impact_md
                    rec.finished_at = datetime.now()
                    await db.commit()
                    logger.info("代码影响分析命中缓存 record=%s ← %s", record_id, cached.id)
                    summary = None  # 跳过 LLM
                else:
                    summary = build_summary()
            else:
                raise RuntimeError(f"未知 trigger_mode: {trigger_mode}")

            # 3) LLM 只吃结构化摘要 + 受限 diff（未命中缓存时）
            if summary is not None:
                result = await code_impact_runner.run_analysis(
                    summary, mr_id=rec.mr_id, requirement_context=req_context,
                    business_glossary=glossary)
                rec.status = result["status"]
                rec.schema_version = result.get("schema_version")
                rec.impact_json = result.get("impact_json")
                if change_source and rec.impact_json is not None:
                    rec.impact_json = {**rec.impact_json, "change_source": change_source}
                rec.impact_md = result.get("impact_md")
                rec.error_message = result.get("error_message")
                rec.head_sha = head_sha
                rec.finished_at = datetime.now()
                await db.commit()
        except Exception as e:  # noqa: BLE001 失败不阻塞
            logger.warning("代码影响分析失败 record=%s: %s", record_id, e)
            rec.status = "failed"
            rec.error_message = str(e)[:500]
            rec.finished_at = datetime.now()
            await db.commit()

    # 阶段 B 增量：分析可用时去项目用例库匹配存量用例并打回归标记；关联需求的再为缺口场景生成用例
    if rec.status in ("done", "degraded") and (rec.requirement_id or rec.project_id):
        try:
            from app.routers.pipeline import run_impact_incremental
            await run_impact_incremental(record_id)
        except Exception as e:  # noqa: BLE001
            logger.warning("阶段B增量失败 record=%s: %s", record_id, e)
            await _mark_stage_b_failed(record_id, e)
