import logging
from datetime import datetime
from urllib.parse import quote
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified
from app.database import get_db
from app.dependencies import get_current_user
from app.models import TestCase, TestCaseLog, Project, Requirement, TestResult, Execution, Defect, ReviewFeedback
from app.schemas import (
    TestCaseCreate, TestCaseOut, CaseReviewAction, BatchCaseReviewAction,
    AiTestCaseInput, AiTestCaseImportRequest, AiTestCaseImportResponse,
)
from app.agents.testcase_generator import normalize_covered_items
from app.services import regression_flags

router = APIRouter(prefix="/api/testcases", tags=["testcases"])
logger = logging.getLogger(__name__)


# ── 覆盖项 Review 请求体 ──
class CoveredItemAdd(BaseModel):
    name: str
    object: str | None = None
    action: str | None = None
    expected: str | None = None
    scenario_type: str | None = None
    risk_tags: list[str] | None = None
    priority: str | None = None
    source: str = "tester_added"  # 单来源标记
    reason: str | None = None


class CoveredItemPatch(BaseModel):
    name: str | None = None
    object: str | None = None
    action: str | None = None
    expected: str | None = None
    scenario_type: str | None = None
    risk_tags: list[str] | None = None
    priority: str | None = None
    coverage_status: str | None = None
    reason: str | None = None


class CoveredItemDelete(BaseModel):
    reason: str | None = None


class RegenCheckpointsIn(BaseModel):
    title: str = ""
    steps: list[dict]  # [{action, expected, check_points?}]


# test_cases 里这几列 NOT NULL 且有服务端默认('{}'/'[]')；schema 默认 None，写 None 会触发约束。
# 落库前去掉值为 None 的这些键，让服务端默认生效（既修编辑 500，也防生成整批回滚）。
_NOTNULL_LIST_COLS = ("sources", "covered_items", "risk_tags", "matched_rules")


def _drop_none_notnull(d: dict) -> dict:
    return {k: v for k, v in d.items() if not (k in _NOTNULL_LIST_COLS and v is None)}


def _sync_case_source_tags(tc: TestCase) -> None:
    """依据 covered_items 重算用例级 sources / risk_tags 并集。"""
    srcs: list[str] = []
    tags: list[str] = []
    for ci in tc.covered_items or []:
        for s in ci.get("sources") or []:
            if s not in srcs:
                srcs.append(s)
        for t in ci.get("risk_tags") or []:
            if t not in tags:
                tags.append(t)
    tc.sources = srcs or (tc.sources or [])
    tc.risk_tags = tags


async def _sync_vec(db: AsyncSession, tc: TestCase) -> None:
    """覆盖项变更后同步向量索引（阶段四），失败不阻塞。"""
    try:
        from app.services.covered_item_vec import sync_case_vectors
        await sync_case_vectors(db, tc)
    except Exception:  # noqa: BLE001
        pass


def _operator_name(current_user: dict | None) -> str:
    """操作记录里的操作人：优先真实姓名(name)，退而取邮箱/账号，兜底"系统"。"""
    cu = current_user or {}
    return cu.get("name") or cu.get("email") or cu.get("sub") or "系统"


async def _generate_case_id(db: AsyncSession, project: Project) -> str:
    prefix = f"TC-{project.case_id_prefix}-"
    result = await db.execute(
        select(TestCase.case_id).where(
            TestCase.project_id == project.id,
            TestCase.case_id.like(f"{prefix}%"),
        )
    )
    max_seq = 0
    for case_id in result.scalars().all():
        suffix = case_id[len(prefix):]
        if suffix.isdigit():
            max_seq = max(max_seq, int(suffix))
    return f"{prefix}{max_seq + 1:04d}"


async def _build_case_out(
    db: AsyncSession,
    tc: TestCase,
    requirement_titles: dict[str, str] | None = None,
) -> TestCaseOut:
    out = TestCaseOut.model_validate(tc)
    if tc.requirement_id:
        if requirement_titles is not None:
            out.requirement_title = requirement_titles.get(tc.requirement_id) or tc.requirement_name
        else:
            requirement = await db.get(Requirement, tc.requirement_id)
            out.requirement_title = requirement.title if requirement else tc.requirement_name
    else:
        out.requirement_title = tc.requirement_name
    if tc.review_status == "pending_review" and tc.similar_case_id:
        similar = await db.get(TestCase, tc.similar_case_id)
        if similar:
            out.similar_case_case_id = similar.case_id
            out.similar_case_title = similar.title
    return out


async def _build_case_list_out(db: AsyncSession, cases: list[TestCase]) -> list[TestCaseOut]:
    """批量补齐归属需求标题，避免用例列表逐行查询需求。"""
    requirement_ids = {tc.requirement_id for tc in cases if tc.requirement_id}
    titles: dict[str, str] = {}
    if requirement_ids:
        rows = (await db.execute(
            select(Requirement.id, Requirement.title).where(Requirement.id.in_(requirement_ids))
        )).all()
        titles = {requirement_id: title for requirement_id, title in rows}
    return [await _build_case_out(db, tc, titles) for tc in cases]


def _ai_import_case_data(
    case: AiTestCaseInput,
    project: Project,
    requirement_id: str | None,
    requirement_name: str,
) -> dict:
    """把外部 AI 的精简描述转换为平台用例；刻意不生成 check_points/covered_items。"""
    steps = [
        {"seq": index, "action": step.action, "expected": step.expected}
        for index, step in enumerate(case.steps, start=1)
    ]
    expected_result = case.expected_result or "\n".join(
        step["expected"] for step in steps if step["expected"]
    ) or None
    return {
        "project_id": project.id,
        "requirement_id": requirement_id,
        "requirement_name": requirement_name,
        "product_line": project.product_line,
        "title": case.title,
        "priority": case.priority,
        "case_type": case.case_type,
        "modules": case.modules,
        "platforms": case.platforms,
        "preconditions": case.preconditions,
        "steps": steps,
        "expected_result": expected_result,
        "reason": case.scenario,
        "sources": ["ai_import"],
        "risk_tags": [],
        "covered_items": [],
        "last_status": "not_run",
        "script_status": "pending",
        "in_library": True,
    }


async def _resolve_ai_import_project(db: AsyncSession, project_id: str | None) -> Project:
    """AI 导入不暴露项目概念：未指定时使用与前端默认选择一致的最近项目。"""
    if project_id:
        project = await db.get(Project, project_id)
    else:
        project = (await db.execute(
            select(Project).order_by(Project.created_at.desc()).limit(1)
        )).scalar_one_or_none()
    if not project:
        raise HTTPException(404, "平台默认项目不存在，请联系管理员")
    return project


async def _do_review_action(db: AsyncSession, tc: TestCase, action: str, operator: str = "系统") -> None:
    """tc 是新生成的草稿用例(pending_review)。两种处理都落到"库中相似的老用例"上，
    并把老用例纳入当前需求的测试范围，最后丢弃新草稿；都会在老用例的操作记录里留痕：
    - keep(纳入本次测试)：直接复用老用例，不改其内容；
    - update_existing(更新用例库)：用新草稿内容更新老用例后再纳入。
    - accept_new(保留为新用例)：与老用例只是标题像、验证点不同，新草稿转正，老用例不动。
    若找不到可关联的老用例，则退化为把新草稿转正为正式库用例。"""
    existing = await db.get(TestCase, tc.similar_case_id) if tc.similar_case_id else None
    if action == "accept_new" or not existing or existing.deleted_at is not None:
        # 无可复用的老用例：新草稿转正
        tc.review_status = None
        tc.similar_case_id = None
        return

    new_case_id = tc.case_id
    if action == "update_existing":
        existing.title = tc.title
        existing.steps = tc.steps
        existing.expected_result = tc.expected_result
        existing.preconditions = tc.preconditions
        existing.priority = tc.priority
        existing.modules = tc.modules
        existing.platforms = tc.platforms
        existing.case_type = tc.case_type

    # 纳入本次测试范围：把老用例挂到当前需求下（source_req_id 保留原始来源以存血缘）
    existing.requirement_id = tc.requirement_id
    existing.requirement_name = tc.requirement_name

    op = "update" if action == "update_existing" else "reuse"
    note = (f"更新用例库并纳入本次测试（来源 {tc.source_req_id}，替换新生成草稿 {new_case_id}）"
            if action == "update_existing"
            else f"复用本用例纳入本次测试（来源 {tc.source_req_id}，丢弃新生成草稿 {new_case_id}）")
    snapshot = _tc_snapshot(existing)
    snapshot["note"] = note

    # 先删草稿再写日志（日志按 existing.id 记录）
    await db.delete(tc)
    await db.flush()
    await _write_log(db, existing, op, snapshot, operator)


def _tc_snapshot(tc: TestCase) -> dict:
    return {
        "case_id": tc.case_id,
        "title": tc.title,
        "requirement_id": tc.requirement_id,
        "requirement_name": tc.requirement_name,
        "priority": tc.priority,
        "case_type": tc.case_type,
        "modules": list(tc.modules or []),
        "platforms": list(tc.platforms or []),
        "expected_result": tc.expected_result,
        "last_status": tc.last_status,
    }


async def _write_log(db: AsyncSession, tc: TestCase, operation: str, snapshot: dict, operator: str = "系统") -> None:
    db.add(TestCaseLog(
        test_case_id=tc.id,
        operation=operation,
        operator=operator,
        snapshot=snapshot,
    ))


@router.post("/regen-checkpoints")
async def regen_checkpoints(body: RegenCheckpointsIn, db: AsyncSession = Depends(get_db),
                            current_user: dict = Depends(get_current_user)):
    """按当前步骤(操作/预期)用 AI 重新生成每步判定锚点，返回带新锚点的步骤（供编辑表单一键刷新，不落库）。"""
    from app.services.ai_key import resolve_user_ai_key, NoAiKeyError
    from app.agents.llm import set_current_ai_key
    from app.agents.testcase_generator import gen_check_points
    try:
        ai_key = await resolve_user_ai_key(db, current_user)
    except NoAiKeyError as e:
        raise HTTPException(400, str(e))
    set_current_ai_key(ai_key)
    cps = await gen_check_points(body.title or "", body.steps or [])
    steps = [{**s, "check_points": (cps[i] if i < len(cps) else (s.get("check_points") or []))}
             for i, s in enumerate(body.steps or [])]
    return {"steps": steps}


@router.get("", response_model=list[TestCaseOut])
async def list_testcases(
    project_id: str | None = None,
    requirement_id: str | None = None,
    priority: str | None = None,
    product_line: str | None = None,
    module: str | None = None,
    platform: str | None = None,
    case_type: str | None = None,
    last_status: str | None = None,
    library_only: bool = False,
    db: AsyncSession = Depends(get_db),
):
    # 次级排序键 case_id：批量生成的用例 created_at 相同，仅按时间排会不稳定(编辑后顺序跳动)
    q = select(TestCase).where(TestCase.deleted_at.is_(None)).order_by(TestCase.created_at.desc(), TestCase.case_id.asc())
    # 用例库视图：只看已正式纳入库的用例(需求侧未通过的不在库里)。需求详情视图不传此参数，仍看该需求全部用例。
    if library_only:
        q = q.where(TestCase.in_library.is_(True))
    if project_id:
        q = q.where(TestCase.project_id == project_id)
    if requirement_id:
        q = q.where(TestCase.requirement_id == requirement_id)
    if priority:
        q = q.where(TestCase.priority == priority)
    if product_line:
        q = q.where(TestCase.product_line == product_line)
    if module:
        q = q.where(TestCase.modules.any(module))
    if platform:
        q = q.where(TestCase.platforms.any(platform))
    if case_type:
        q = q.where(TestCase.case_type == case_type)
    if last_status:
        q = q.where(TestCase.last_status == last_status)
    cases = (await db.execute(q)).scalars().all()
    return await _build_case_list_out(db, cases)


@router.get("/trash", response_model=list[TestCaseOut])
async def list_deleted_testcases(
    project_id: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    """回收站：已软删除（deleted_at 非空）的用例，按删除时间倒序。"""
    q = (
        select(TestCase)
        .where(TestCase.deleted_at.is_not(None))
        .order_by(TestCase.deleted_at.desc())
    )
    if project_id:
        q = q.where(TestCase.project_id == project_id)
    cases = (await db.execute(q)).scalars().all()
    return await _build_case_list_out(db, cases)


@router.post("", response_model=TestCaseOut, status_code=201)
async def create_testcase(body: TestCaseCreate, db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    project = await db.get(Project, body.project_id)
    if not project:
        raise HTTPException(404, "Project not found")

    data = _drop_none_notnull(body.model_dump())
    # 手工新增用例：自动为每个步骤生成判定锚点（与「按步骤重新生成锚点」同口径）。
    # AI Key 缺失或生成失败均不阻断创建，退化为无锚点。
    steps = data.get("steps") or []
    if steps:
        try:
            from app.services.ai_key import resolve_user_ai_key
            from app.agents.llm import set_current_ai_key
            from app.agents.testcase_generator import gen_check_points
            set_current_ai_key(await resolve_user_ai_key(db, current_user))
            cps = await gen_check_points(data.get("title") or "", steps)
            data["steps"] = [{**s, "check_points": (cps[i] if i < len(cps) else (s.get("check_points") or []))}
                             for i, s in enumerate(steps)]
        except Exception as e:  # noqa: BLE001 生成锚点失败不阻断新增
            logger.warning("新增用例自动生成锚点失败，跳过：%s", e)

    tc = TestCase(**data, case_id=await _generate_case_id(db, project))
    # 手工新增：无关联需求(直接进库)即纳入用例库；挂到需求下的则等执行通过再纳入
    tc.in_library = tc.requirement_id is None
    db.add(tc)
    await db.flush()
    await _write_log(db, tc, "create", _tc_snapshot(tc), _operator_name(current_user))
    await db.commit()
    await db.refresh(tc)
    return await _build_case_out(db, tc)


@router.post("/batch-review", status_code=200)
async def batch_review_cases(body: BatchCaseReviewAction, db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    operator = _operator_name(current_user)
    count = 0
    for case_id in body.case_ids:
        tc = await db.get(TestCase, case_id)
        if not tc or tc.review_status != "pending_review" or tc.deleted_at is not None:
            continue
        await _do_review_action(db, tc, body.action, operator)
        count += 1
    await db.commit()
    return {"status": "ok", "count": count}


# ── 覆盖项 Review：增删改（挂 testcase 子资源，写 ReviewFeedback 留痕）─────────
class RegressionFlagAction(BaseModel):
    case_ids: list[str]
    action: str  # clear=无需回归（清标记） / adjusted=已调整或无需调整（需调整 → 需回归）


@router.post("/regression-flag", status_code=200)
async def update_regression_flag(body: RegressionFlagAction, db: AsyncSession = Depends(get_db),
                                 current_user: dict = Depends(get_current_user)):
    """人工处理代码变更打的回归标记，操作记录留痕。"""
    if body.action not in ("clear", "adjusted"):
        raise HTTPException(400, "action 只能是 clear / adjusted")
    operator = _operator_name(current_user)
    count = 0
    for cid in body.case_ids:
        tc = await db.get(TestCase, cid)
        if not tc or tc.deleted_at is not None:
            continue
        before = tc.regression_flag
        done = regression_flags.clear(tc) if body.action == "clear" else regression_flags.mark_adjusted(tc)
        if not done:
            continue
        snapshot = _tc_snapshot(tc)
        snapshot["note"] = ("确认无需回归，清除回归标记" if body.action == "clear"
                            else "确认预期无需调整/已调整，改为需回归") + f"（原标记 {before}）"
        await _write_log(db, tc, "regression", snapshot, operator)
        count += 1
    await db.commit()
    return {"status": "ok", "count": count}


@router.get("/{tc_id}/regression-context")
async def regression_context(tc_id: str, db: AsyncSession = Depends(get_db)):
    """回归标记的来由：哪次代码变更、哪些场景命中了这条用例、变化前后是什么（供按变化调整用例）。"""
    from app.models import ChangeImpactRecord
    from app.services.impact_generation import impact_scenarios
    tc = await db.get(TestCase, tc_id)
    if not tc or tc.deleted_at is not None:
        raise HTTPException(404, "TestCase not found")
    out: dict = {"regression_flag": tc.regression_flag, "impact_id": tc.regression_impact_id, "scenarios": []}
    rec = await db.get(ChangeImpactRecord, tc.regression_impact_id) if tc.regression_impact_id else None
    if not rec:
        return out
    impact = rec.impact_json or {}
    sources = {s["scenario_id"]: s for s in impact_scenarios(impact)}
    for s in (impact.get("case_match") or {}).get("scenarios") or []:
        hit = next((h for h in s.get("hits") or [] if h.get("case_uuid") == tc.id), None)
        if not hit:
            continue
        src = (sources.get(s.get("scenario_id")) or {}).get("source") or {}
        out["scenarios"].append({
            "scenario_id": s.get("scenario_id"), "kind": s.get("kind"), "scenario": s.get("scenario"),
            "hit_reason": hit.get("reason"),
            "change_type": src.get("change_type"), "before": src.get("before"),
            "after": src.get("after") or src.get("expected"), "risk": src.get("risk"),
            "reason": src.get("reason"),
        })
    out.update({"repo_label": rec.repo_label, "requirement_id": rec.requirement_id,
                "created_at": rec.created_at.isoformat() if rec.created_at else None})
    return out


@router.post("/backfill-covered-items", status_code=200)
async def trigger_backfill_covered_items(
    project_id: str | None = None,
    limit: int = Query(200, ge=1, le=1000),
    only_in_library: bool = False,
    current_user: dict = Depends(get_current_user),
):
    """触发存量用例覆盖项批量回填（方案 10.4-②）。同步执行一批并返回统计。"""
    from app.services.covered_item_backfill import backfill_project
    return await backfill_project(project_id=project_id, limit=limit, only_in_library=only_in_library)


@router.get("/backfill-covered-items/pending", status_code=200)
async def count_backfill_pending(project_id: str | None = None):
    from app.services.covered_item_backfill import count_pending
    return {"pending": await count_pending(project_id=project_id)}


@router.post("/{tc_id}/covered-items", status_code=200)
async def add_covered_item(tc_id: str, body: CoveredItemAdd, db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    tc = await db.get(TestCase, tc_id)
    if not tc or tc.deleted_at is not None:
        raise HTTPException(404, "用例不存在")
    raw = body.model_dump()
    reason = raw.pop("reason", None)
    src = raw.pop("source", "tester_added")
    raw["sources"] = [src]
    if reason:
        raw["reason"] = reason
    new_items = normalize_covered_items([raw], default_sources=[src])
    if not new_items:
        raise HTTPException(400, "覆盖项内容为空")
    tc.covered_items = list(tc.covered_items or []) + new_items
    flag_modified(tc, "covered_items")
    _sync_case_source_tags(tc)
    fb = ReviewFeedback(
        test_case_id=tc.id, requirement_id=tc.requirement_id, target_type="covered_item",
        action="add_item", before=None, after=new_items[0], reason=reason,
        operator=_operator_name(current_user),
    )
    db.add(fb)
    await db.commit()
    await db.refresh(tc)
    await _sync_vec(db, tc)
    # 阶段三：测试补充覆盖项 → 沉淀经验候选（失败不影响主流程）
    try:
        from app.services.experience_miner import sediment_from_feedback
        await sediment_from_feedback(db, fb.id)
    except Exception:  # noqa: BLE001
        pass
    return {"status": "ok", "covered_items": tc.covered_items}


@router.patch("/{tc_id}/covered-items/{item_id}", status_code=200)
async def update_covered_item(tc_id: str, item_id: str, body: CoveredItemPatch, db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    tc = await db.get(TestCase, tc_id)
    if not tc or tc.deleted_at is not None:
        raise HTTPException(404, "用例不存在")
    items = list(tc.covered_items or [])
    idx = next((i for i, ci in enumerate(items) if ci.get("item_id") == item_id), None)
    if idx is None:
        raise HTTPException(404, "覆盖项不存在")
    before = dict(items[idx])
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    reason = patch.pop("reason", None)
    items[idx] = {**items[idx], **patch}
    tc.covered_items = items
    flag_modified(tc, "covered_items")
    _sync_case_source_tags(tc)
    fb = ReviewFeedback(
        test_case_id=tc.id, requirement_id=tc.requirement_id, target_type="covered_item",
        action="edit_item", before=before, after=items[idx], reason=reason,
        operator=_operator_name(current_user),
    )
    db.add(fb)
    await db.commit()
    await db.refresh(tc)
    await _sync_vec(db, tc)
    # 阶段三：测试修改覆盖项 → 沉淀纠正经验候选（失败不影响主流程）
    try:
        from app.services.experience_miner import sediment_from_edit
        await sediment_from_edit(db, fb.id)
    except Exception:  # noqa: BLE001
        pass
    return {"status": "ok", "covered_items": tc.covered_items}


@router.delete("/{tc_id}/covered-items/{item_id}", status_code=200)
async def delete_covered_item(tc_id: str, item_id: str, body: CoveredItemDelete | None = None, db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    tc = await db.get(TestCase, tc_id)
    if not tc or tc.deleted_at is not None:
        raise HTTPException(404, "用例不存在")
    items = list(tc.covered_items or [])
    idx = next((i for i, ci in enumerate(items) if ci.get("item_id") == item_id), None)
    if idx is None:
        raise HTTPException(404, "覆盖项不存在")
    removed = items.pop(idx)
    tc.covered_items = items
    flag_modified(tc, "covered_items")
    _sync_case_source_tags(tc)
    db.add(ReviewFeedback(
        test_case_id=tc.id, requirement_id=tc.requirement_id, target_type="covered_item",
        action="delete_item", before=removed, after=None,
        reason=(body.reason if body else None), operator=_operator_name(current_user),
    ))
    await db.commit()
    await db.refresh(tc)
    await _sync_vec(db, tc)
    return {"status": "ok", "covered_items": tc.covered_items}


@router.get("/export")
async def export_testcases(
    format: str = Query("md", pattern="^(md|xlsx)$"),
    project_id: str | None = None,
    requirement_id: str | None = None,
    ids: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    """导出用例为 Markdown 或 Excel。ids(逗号分隔)给定时只导出选中用例，否则按 project_id/requirement_id 过滤。"""
    from app.services import case_io
    q = (
        select(TestCase)
        .where(TestCase.deleted_at.is_(None), TestCase.review_status.is_(None))
        .order_by(TestCase.created_at.desc(), TestCase.case_id.asc())
    )
    id_list = [s for s in (ids or "").split(",") if s.strip()]
    if id_list:
        q = q.where(TestCase.id.in_(id_list))
    elif project_id:
        q = q.where(TestCase.project_id == project_id)
    if requirement_id:
        q = q.where(TestCase.requirement_id == requirement_id)
    cases = (await db.execute(q)).scalars().all()

    if format == "xlsx":
        content = case_io.cases_to_xlsx(cases)
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        fname = "testcases.xlsx"
    else:
        content = case_io.cases_to_markdown(cases).encode("utf-8")
        media = "text/markdown; charset=utf-8"
        fname = "testcases.md"
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"}
    return Response(content=content, media_type=media, headers=headers)


@router.post(
    "/ai-import",
    response_model=AiTestCaseImportResponse,
    summary="AI 批量导入精简测试用例",
)
async def ai_import_testcases(
    body: AiTestCaseImportRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """供 Cursor、Codex 等 AI 直接调用的用例导入接口。

    调用方只需描述标题、业务场景、前置条件、操作步骤和预期结果，不需要提供
    ``check_points``、``covered_items`` 等平台内部质量字段，接口也不会生成判定锚点。
    导入结果直接进入用例库；只传 ``requirement_name`` 即可显示归属需求，不要求平台已有
    对应需求记录。``project_id`` 和 ``requirement_id`` 仅作为兼容字段保留，普通调用无需传入。
    """
    project = await _resolve_ai_import_project(db, body.project_id)

    requirement = None
    if body.requirement_id:
        requirement = await db.get(Requirement, body.requirement_id)
        if not requirement:
            raise HTTPException(404, "归属需求不存在")
        if requirement.project_id != project.id:
            raise HTTPException(400, "归属需求不属于所选项目")
    requirement_name = requirement.title if requirement else body.requirement_name

    existing_titles: set[str] = set()
    if body.deduplicate_by_title:
        query = select(TestCase.title).where(
            TestCase.project_id == project.id,
            TestCase.deleted_at.is_(None),
        )
        if body.requirement_id:
            query = query.where(TestCase.requirement_id == body.requirement_id)
        else:
            query = query.where(
                TestCase.requirement_id.is_(None),
                TestCase.requirement_name == requirement_name,
            )
        existing_titles = set((await db.execute(query)).scalars().all())

    operator = _operator_name(current_user)
    results: list[dict] = []
    created_count = 0
    skipped_count = 0
    for item in body.cases:
        if body.deduplicate_by_title and item.title in existing_titles:
            results.append({
                "status": "skipped",
                "title": item.title,
                "reason": "同归属需求下已存在同名用例",
            })
            skipped_count += 1
            continue

        tc = TestCase(
            **_ai_import_case_data(item, project, body.requirement_id, requirement_name),
            case_id=await _generate_case_id(db, project),
        )
        db.add(tc)
        await db.flush()
        await _write_log(db, tc, "create", _tc_snapshot(tc), operator)
        results.append({
            "status": "created",
            "title": tc.title,
            "id": tc.id,
            "case_id": tc.case_id,
        })
        existing_titles.add(item.title)
        created_count += 1

    await db.commit()
    return {
        "status": "ok",
        "created": created_count,
        "skipped": skipped_count,
        "requirement_id": requirement.id if requirement else None,
        "requirement_name": requirement_name,
        "requirement_title": requirement_name,
        "cases": results,
    }


@router.post("/import", status_code=200)
async def import_testcases(
    file: UploadFile = File(...),
    project_id: str = Form(...),
    requirement_name: str = Form(...),
    requirement_id: str | None = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """导入用例：支持 xmind / xlsx / md / docx，归属需求名称必填。"""
    from app.services import case_io
    requirement_name = requirement_name.strip()
    if not requirement_name:
        raise HTTPException(422, "归属需求名称不能为空")
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "项目不存在")
    data = await file.read()
    try:
        parsed = case_io.parse_import(file.filename or "", data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, f"文件解析失败：{e}")
    if not parsed:
        raise HTTPException(400, "未从文件解析到任何用例")

    created: list[str] = []
    for cdict in parsed:
        tc = TestCase(
            project_id=project_id,
            requirement_id=requirement_id or None,
            requirement_name=requirement_name,
            product_line=project.product_line,
            title=cdict["title"],
            priority=cdict["priority"],
            case_type=cdict["case_type"],
            modules=cdict["modules"],
            platforms=cdict["platforms"],
            preconditions=cdict["preconditions"],
            steps=cdict["steps"],
            expected_result=cdict["expected_result"],
            case_id=await _generate_case_id(db, project),
            last_status="not_run",
            script_status="pending",
            # 用例库直接导入(无 requirement_id)→ 直接入库；需求侧导入 → 等执行通过再入库
            in_library=requirement_id is None,
        )
        db.add(tc)
        await db.flush()
        await _write_log(db, tc, "create", _tc_snapshot(tc), _operator_name(current_user))
        created.append(tc.title)
    await db.commit()
    return {"status": "ok", "created": len(created), "titles": created[:50]}


@router.get("/{tc_id}/results")
async def get_testcase_results(tc_id: str, db: AsyncSession = Depends(get_db)):
    """获取指定用例的执行历史记录。"""
    tc = await db.get(TestCase, tc_id)
    if not tc:
        raise HTTPException(404, "TestCase not found")
    rows = (await db.execute(
        select(TestResult, Execution.name.label("exec_name"))
        .join(Execution, TestResult.execution_id == Execution.id)
        .where(TestResult.test_case_id == tc_id)
        .order_by(TestResult.created_at.desc())
    )).all()
    return [
        {
            "id": r.TestResult.id,
            "execution_id": r.TestResult.execution_id,
            "execution_name": r.exec_name,
            "status": r.TestResult.status,
            "duration_ms": r.TestResult.duration_ms,
            "error_message": r.TestResult.error_message,
            "failure_type": r.TestResult.failure_type,
            "defect_status": r.TestResult.defect_status,
            "screenshot_url": r.TestResult.screenshot_url,
            "api_trace": r.TestResult.api_trace,
            "ui_trace": r.TestResult.ui_trace,
            "ai_diagnosis": r.TestResult.ai_diagnosis,
            "created_at": r.TestResult.created_at.isoformat() if r.TestResult.created_at else None,
        }
        for r in rows
    ]


@router.get("/{tc_id}/logs")
async def get_testcase_logs(tc_id: str, db: AsyncSession = Depends(get_db)):
    """获取指定用例的CRUD操作记录（新建/修改/删除）。对软删除的用例同样有效。"""
    logs = (await db.execute(
        select(TestCaseLog)
        .where(TestCaseLog.test_case_id == tc_id)
        .order_by(TestCaseLog.created_at.asc())
    )).scalars().all()
    return [
        {
            "id": log.id,
            "operation": log.operation,
            "operator": log.operator,
            "snapshot": log.snapshot,
            "created_at": log.created_at.isoformat() if log.created_at else None,
        }
        for log in logs
    ]


@router.get("/{tc_id}", response_model=TestCaseOut)
async def get_testcase(tc_id: str, db: AsyncSession = Depends(get_db)):
    tc = await db.get(TestCase, tc_id)
    if not tc or tc.deleted_at is not None:
        raise HTTPException(404, "TestCase not found")
    return await _build_case_out(db, tc)


@router.post("/{tc_id}/review", status_code=200)
async def review_case(tc_id: str, body: CaseReviewAction, db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    tc = await db.get(TestCase, tc_id)
    if not tc or tc.deleted_at is not None:
        raise HTTPException(404, "TestCase not found")
    if tc.review_status != "pending_review":
        raise HTTPException(400, "Case is not pending review")
    await _do_review_action(db, tc, body.action, _operator_name(current_user))
    await db.commit()
    return {"status": "ok"}


@router.put("/{tc_id}", response_model=TestCaseOut)
async def update_testcase(tc_id: str, body: TestCaseCreate, db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    tc = await db.get(TestCase, tc_id)
    if not tc or tc.deleted_at is not None:
        raise HTTPException(404, "TestCase not found")
    # 只更新客户端实际传的字段(exclude_unset)，并丢弃 NOT NULL 列的 None，避免把 sources 等写成 NULL → 500
    updates = _drop_none_notnull(body.model_dump(exclude_unset=True))
    changed = [k for k, v in updates.items() if getattr(tc, k, None) != v]
    for k, v in updates.items():
        setattr(tc, k, v)
    regression_flags.on_content_edited(tc, changed)  # 按变化改过预期：需调整 → 需回归
    await db.flush()
    await _write_log(db, tc, "update", _tc_snapshot(tc), _operator_name(current_user))
    await db.commit()
    await db.refresh(tc)
    return await _build_case_out(db, tc)


@router.delete("/{tc_id}", status_code=204)
async def delete_testcase(tc_id: str, db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    tc = await db.get(TestCase, tc_id)
    if not tc or tc.deleted_at is not None:
        raise HTTPException(404, "TestCase not found")
    snapshot = _tc_snapshot(tc)
    tc.deleted_at = datetime.now()
    await _write_log(db, tc, "delete", snapshot, _operator_name(current_user))
    await db.commit()


@router.post("/{tc_id}/manual-pass", response_model=TestCaseOut, status_code=200)
async def manual_pass_testcase(tc_id: str, db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """手动测试通过：最近结果置为 manual_passed，并自动复核该用例未关闭缺陷为「已解决」。"""
    tc = await db.get(TestCase, tc_id)
    if not tc or tc.deleted_at is not None:
        raise HTTPException(404, "TestCase not found")
    tc.last_status = "manual_passed"
    tc.in_library = True  # 手动测试通过：纳入用例库(单向，永久保留)
    regression_flags.on_passed(tc)
    await _write_log(db, tc, "manual_pass", _tc_snapshot(tc), _operator_name(current_user))
    from app.services.defect_review import resolve_open_defects_for_case
    await resolve_open_defects_for_case(db, tc.id, note="手动测试通过，缺陷已解决")
    await db.commit()
    await db.refresh(tc)
    return await _build_case_out(db, tc)


@router.post("/{tc_id}/manual-fail", response_model=TestCaseOut, status_code=200)
async def manual_fail_testcase(tc_id: str, db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """手动测试失败：最近结果置为 manual_failed，并自动生成一条待复核缺陷。"""
    tc = await db.get(TestCase, tc_id)
    if not tc or tc.deleted_at is not None:
        raise HTTPException(404, "TestCase not found")
    tc.last_status = "manual_failed"
    await _write_log(db, tc, "manual_fail", _tc_snapshot(tc), _operator_name(current_user))
    # 合成一次「手动测试」执行与结果，挂载缺陷(Defect 需关联 execution/test_result)
    ex = Execution(project_id=tc.project_id, name="手动测试", trigger="manual",
                   status="done", total=1, failed=1, execution_mode="manual")
    db.add(ex)
    await db.flush()
    tr = TestResult(execution_id=ex.id, test_case_id=tc.id, status="failed",
                    failure_type="real_defect", error_message="手动测试失败",
                    defect_status="pending_review")
    db.add(tr)
    await db.flush()
    from app.services.defect_review import create_defect_for_failure
    await create_defect_for_failure(db, tr, tc)
    await db.commit()
    await db.refresh(tc)
    return await _build_case_out(db, tc)


@router.post("/{tc_id}/restore", response_model=TestCaseOut, status_code=200)
async def restore_testcase(tc_id: str, db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """从回收站恢复：清空 deleted_at 并写审计日志。"""
    tc = await db.get(TestCase, tc_id)
    if not tc or tc.deleted_at is None:
        raise HTTPException(404, "已删除的用例不存在")
    tc.deleted_at = None
    await _write_log(db, tc, "restore", _tc_snapshot(tc), _operator_name(current_user))
    await db.commit()
    await db.refresh(tc)
    return await _build_case_out(db, tc)


@router.delete("/{tc_id}/purge", status_code=204)
async def purge_testcase(tc_id: str, db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """永久物理删除（仅回收站内、且无执行结果/缺陷关联的用例）。"""
    tc = await db.get(TestCase, tc_id)
    if not tc or tc.deleted_at is None:
        raise HTTPException(404, "已删除的用例不存在")

    has_result = (await db.execute(
        select(TestResult.id).where(TestResult.test_case_id == tc_id).limit(1)
    )).first()
    has_defect = (await db.execute(
        select(Defect.id).where(Defect.test_case_id == tc_id).limit(1)
    )).first()
    if has_result or has_defect:
        raise HTTPException(409, "该用例存在执行结果或缺陷记录，无法永久删除")

    await _write_log(db, tc, "purge", _tc_snapshot(tc), _operator_name(current_user))
    await db.delete(tc)
    await db.commit()
