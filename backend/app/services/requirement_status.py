"""需求状态生命周期服务：评估并自动推进需求到"已完成"状态。"""
from __future__ import annotations
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from app.models import Requirement, RequirementSlice, TestCase, Defect

# 状态推进顺序，越靠后越"往前"。与 Requirement.status 注释保持一致。
STATUS_ORDER = [
    "pending_analysis", "analyzing", "pending_case_generation",
    "generating_cases", "pending_test", "testing", "done",
]
_RANK = {s: i for i, s in enumerate(STATUS_ORDER)}

# analyzing / generating_cases 是"正在跑"的瞬时态，只对切片本身有意义。
# 汇总时必须排除：切片跑失败会回退到上一个稳定态，而父需求是只进不退的，
# 一旦被推进瞬时态就再也退不出来，列表上会永久显示"分析中"。
STABLE_STATUSES = frozenset({
    "pending_analysis", "pending_case_generation", "pending_test", "testing", "done",
})


async def roll_up_requirement_status(db: AsyncSession, requirement_id: str) -> None:
    """把子切片里最靠前的进度汇总回父需求。不 commit。

    需求被拆成多个「负责范围」后，分析/生成只写 RequirementSlice.status，父需求的
    status 不会动，列表上就会出现"子需求已待测试、父需求还停在待需求分析"。这里按
    非默认切片中进度最快的那个回填父需求。

    只进不退：取 max(当前父状态, 各切片稳定态)。切片因失败回退时不把父需求一起拖回去，
    否则同一需求另一个范围已经在测的事实会被抹掉。
    """
    req = await db.get(Requirement, requirement_id)
    if not req:
        return
    # 默认「全文」切片是需求自身的读取视图(见 requirements.list_slices)，
    # 它的 status 就是 req.status，纳入计算没有意义，排除掉。
    slice_statuses = (await db.execute(
        select(RequirementSlice.status).where(
            RequirementSlice.requirement_id == requirement_id,
            RequirementSlice.is_default.is_(False),
        )
    )).scalars().all()
    stable = [s for s in slice_statuses if s in STABLE_STATUSES]
    if not stable:
        return
    best = max(
        (*stable, req.status),
        key=lambda s: _RANK.get(s, -1),
    )
    if _RANK.get(best, -1) > _RANK.get(req.status, -1):
        req.status = best


async def evaluate_requirement_completion(db: AsyncSession, requirement_id: str) -> bool:
    """Returns True if all test cases passed AND no open defects."""
    cases = (await db.execute(
        select(TestCase).where(TestCase.requirement_id == requirement_id)
    )).scalars().all()

    if not cases:
        return False

    if not all(tc.last_status == "passed" for tc in cases):
        return False

    open_defect_count = (await db.execute(
        select(func.count()).select_from(Defect)
        .join(TestCase, Defect.test_case_id == TestCase.id)
        .where(
            TestCase.requirement_id == requirement_id,
            Defect.status.in_(["draft", "ticket_created", "confirmed"]),
        )
    )).scalar() or 0

    return open_defect_count == 0


async def apply_requirement_completion(db: AsyncSession, requirement_id: str) -> None:
    """If all conditions met, advance requirement status to 'done'. Does not commit."""
    req = await db.get(Requirement, requirement_id)
    if not req or req.status not in ("testing", "pending_test"):
        return
    if await evaluate_requirement_completion(db, requirement_id):
        req.status = "done"
