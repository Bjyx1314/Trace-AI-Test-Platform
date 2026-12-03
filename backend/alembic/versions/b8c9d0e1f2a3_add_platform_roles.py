"""增加可配置角色与菜单权限

Revision ID: b8c9d0e1f2a3
Revises: a7b8c9d0e1f2
"""
import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b8c9d0e1f2a3"
down_revision = "a7b8c9d0e1f2"
branch_labels = None
depends_on = None


ALL_MENUS = [
    "/", "/requirements", "/testcases", "/executions", "/defects",
    "/code-deps", "/page-cache", "/data-orchestration", "/project-settings",
    "/quality-rules", "/frameworks", "/enums", "/app-login-recipes", "/users", "/system-settings",
]
USER_MENUS = [
    "/", "/requirements", "/testcases", "/executions", "/defects",
    "/code-deps", "/page-cache", "/project-settings",
]


def upgrade() -> None:
    op.create_table(
        "platform_roles",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("key", sa.String(20), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("menu_keys", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
        sa.UniqueConstraint("key", name="uq_platform_roles_key"),
        sa.UniqueConstraint("name", name="uq_platform_roles_name"),
    )
    # 使用显式 JSONB 字面量，在线迁移和 `alembic --sql` 离线审批均可生成。
    admin_menus = json.dumps(ALL_MENUS, ensure_ascii=False).replace("'", "''")
    user_menus = json.dumps(USER_MENUS, ensure_ascii=False).replace("'", "''")
    op.execute(sa.text(f"""
        INSERT INTO platform_roles (id, key, name, menu_keys, is_system)
        VALUES
          ('00000000-0000-0000-0000-000000000001', 'admin', '管理员', '{admin_menus}'::jsonb, true),
          ('00000000-0000-0000-0000-000000000002', 'user', '普通用户', '{user_menus}'::jsonb, true)
    """))
    op.create_foreign_key(
        "fk_platform_users_role_platform_roles",
        "platform_users", "platform_roles", ["role"], ["key"], ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.execute("UPDATE platform_users SET role = 'user' WHERE role NOT IN ('admin', 'user')")
    op.drop_constraint("fk_platform_users_role_platform_roles", "platform_users", type_="foreignkey")
    op.drop_table("platform_roles")
