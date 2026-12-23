"""admin dashboard

Revision ID: f1b8d6e04a27
Revises: e7f3a2c95b10
"""
from alembic import op
import sqlalchemy as sa

revision = "f1b8d6e04a27"
down_revision = "e7f3a2c95b10"
branch_labels = None
depends_on = None


def upgrade():
    # Server defaults keep the previous release able to insert rows.
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.add_column(sa.Column("is_admin", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column("is_suspended", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column("last_login_at", sa.DateTime(), nullable=True))
    with op.batch_alter_table("contact_messages", schema=None) as batch_op:
        batch_op.add_column(sa.Column("handled_at", sa.DateTime(), nullable=True))
    op.create_table(
        "admin_actions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("admin_email", sa.String(length=254), nullable=False),
        sa.Column("action", sa.String(length=60), nullable=False),
        sa.Column("target", sa.String(length=300), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "settings",
        sa.Column("key", sa.String(length=40), primary_key=True),
        sa.Column("value", sa.String(length=500), nullable=False),
    )


def downgrade():
    op.drop_table("settings")
    op.drop_table("admin_actions")
    with op.batch_alter_table("contact_messages", schema=None) as batch_op:
        batch_op.drop_column("handled_at")
    with op.batch_alter_table("users", schema=None) as batch_op:
        for name in ("last_login_at", "is_suspended", "is_admin"):
            batch_op.drop_column(name)
