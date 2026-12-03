"""回归标记记来源变更；代码影响分析记录所属项目

- test_cases.regression_impact_id：regression_flag 是哪次代码影响分析打的。
  标记按变更隔离（重新匹配只撤本次打的标记），执行通过/人工确认后连同标记一起清掉。
- change_impact_records.project_id：没关联需求的分析也能去本项目用例库匹配存量用例。

Revision ID: z6a7b8c9d0e1
Revises: y5f6a7b8c9d0
"""
import sqlalchemy as sa
from alembic import op

revision = "z6a7b8c9d0e1"
down_revision = "y5f6a7b8c9d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("test_cases", sa.Column("regression_impact_id", sa.String(36), nullable=True))
    op.add_column("change_impact_records", sa.Column("project_id", sa.String(36), nullable=True))
    op.create_index("ix_change_impact_records_project_id", "change_impact_records", ["project_id"])
    op.create_foreign_key("fk_change_impact_records_project_id", "change_impact_records", "projects",
                          ["project_id"], ["id"])
    # 存量：关联了需求的记录回填需求所属项目
    op.execute(
        "UPDATE change_impact_records c SET project_id = r.project_id "
        "FROM requirements r WHERE c.requirement_id = r.id AND c.project_id IS NULL"
    )


def downgrade() -> None:
    op.drop_constraint("fk_change_impact_records_project_id", "change_impact_records", type_="foreignkey")
    op.drop_index("ix_change_impact_records_project_id", "change_impact_records")
    op.drop_column("change_impact_records", "project_id")
    op.drop_column("test_cases", "regression_impact_id")
