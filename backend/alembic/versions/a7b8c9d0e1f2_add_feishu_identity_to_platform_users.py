"""平台用户增加飞书 OAuth 稳定身份映射

Revision ID: a7b8c9d0e1f2
Revises: z6a7b8c9d0e1
"""
import sqlalchemy as sa
from alembic import op

revision = "a7b8c9d0e1f2"
down_revision = "z6a7b8c9d0e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("platform_users", sa.Column("feishu_union_id", sa.String(200), nullable=True))
    op.add_column("platform_users", sa.Column("feishu_open_id", sa.String(200), nullable=True))
    op.create_index("ix_platform_users_feishu_union_id", "platform_users", ["feishu_union_id"], unique=True)
    op.create_index("ix_platform_users_feishu_open_id", "platform_users", ["feishu_open_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_platform_users_feishu_open_id", table_name="platform_users")
    op.drop_index("ix_platform_users_feishu_union_id", table_name="platform_users")
    op.drop_column("platform_users", "feishu_open_id")
    op.drop_column("platform_users", "feishu_union_id")
