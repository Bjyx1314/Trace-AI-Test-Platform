"""add standalone requirement name to test cases

Revision ID: d0e1f2a3b4c5
Revises: b8c9d0e1f2a3
Create Date: 2026-12-02
"""
from alembic import op
import sqlalchemy as sa


revision = "d0e1f2a3b4c5"
down_revision = "b8c9d0e1f2a3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("test_cases", sa.Column("requirement_name", sa.String(length=500), nullable=True))
    op.execute(
        """
        UPDATE test_cases AS tc
        SET requirement_name = requirements.title
        FROM requirements
        WHERE tc.requirement_id = requirements.id
          AND tc.requirement_name IS NULL
        """
    )


def downgrade() -> None:
    op.drop_column("test_cases", "requirement_name")
