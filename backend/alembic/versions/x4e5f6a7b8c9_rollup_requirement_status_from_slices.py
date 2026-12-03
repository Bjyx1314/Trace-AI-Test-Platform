"""把子切片里最靠前的进度回填到父需求 status

需求被拆成多个「负责范围」后，分析/生成只写 requirement_slices.status，
requirements.status 不会动，列表上就出现「子需求已待测试、父需求还停在待需求分析」。
代码侧已在切片状态变化时汇总回写(services/requirement_status.roll_up_requirement_status)，
这里把存量数据补齐。

只进不退：仅当切片进度比父需求靠前时才更新，不会把任何需求的状态往回拨。
默认「全文」切片是需求自身的读取视图，其 status 等同 req.status，排除在外。

Revision ID: x4e5f6a7b8c9
Revises: w3d4e5f6a7b8
"""
from alembic import op

revision = "x4e5f6a7b8c9"
down_revision = "w3d4e5f6a7b8"
branch_labels = None
depends_on = None

# 与 services/requirement_status.STATUS_ORDER 保持一致
_ORDER = [
    "pending_analysis", "analyzing", "pending_case_generation",
    "generating_cases", "pending_test", "testing", "done",
]
# 与 services/requirement_status.STABLE_STATUSES 保持一致：
# analyzing / generating_cases 是瞬时态，不参与汇总，否则父需求会卡在"分析中"退不回来。
_STABLE = ["pending_analysis", "pending_case_generation", "pending_test", "testing", "done"]


def upgrade() -> None:
    op.execute(f"""
    WITH rank_of AS (
      SELECT s AS status, i AS rank
      FROM unnest(ARRAY[{','.join(f"'{s}'" for s in _ORDER)}]) WITH ORDINALITY AS t(s, i)
    ),
    best AS (
      SELECT sl.requirement_id,
             (ARRAY_AGG(sl.status ORDER BY r.rank DESC))[1] AS best_status,
             MAX(r.rank) AS best_rank
      FROM requirement_slices sl
      JOIN rank_of r ON r.status = sl.status
      WHERE sl.is_default IS FALSE
        AND sl.status IN ({','.join(f"'{s}'" for s in _STABLE)})
      GROUP BY sl.requirement_id
    )
    UPDATE requirements req
    SET status = best.best_status
    FROM best, rank_of cur
    WHERE best.requirement_id = req.id
      AND cur.status = req.status
      AND best.best_rank > cur.rank
    """)


def downgrade() -> None:
    # 原始的父需求状态没有留存，无法精确还原；回滚为空操作。
    pass
