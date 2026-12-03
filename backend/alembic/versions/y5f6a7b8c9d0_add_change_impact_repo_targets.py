"""代码影响分析记录增加 repo_targets：一次分析可覆盖多个仓库

一个需求常同时改多个仓库（后端服务、管理后台前端、商户 App…），分析要一次覆盖全部。
repo_targets 记录本次分析的每个仓库及其比对范围：
  [{name, base_branch, target_branch, commit_id, head_sha}]
仓库清单来自 Guardian（guardian_repos），不再依赖平台的 business_repos 登记；
老记录为空，仍按 business_repo_id / target_branch 展示。

Revision ID: y5f6a7b8c9d0
Revises: x4e5f6a7b8c9
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "y5f6a7b8c9d0"
down_revision = "x4e5f6a7b8c9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("change_impact_records", sa.Column("repo_targets", JSONB, nullable=True))


def downgrade() -> None:
    op.drop_column("change_impact_records", "repo_targets")
