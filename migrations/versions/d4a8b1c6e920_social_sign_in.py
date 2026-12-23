"""google and apple sign-in

Revision ID: d4a8b1c6e920
Revises: c3f9a2d7e511
"""
from alembic import op
import sqlalchemy as sa

revision = "d4a8b1c6e920"
down_revision = "c3f9a2d7e511"
branch_labels = None
depends_on = None


def upgrade():
    # Nullable columns only, so the previous release keeps working meanwhile.
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.add_column(sa.Column("oauth_provider", sa.String(length=10), nullable=True))
        batch_op.add_column(sa.Column("oauth_sub", sa.String(length=255), nullable=True))
        batch_op.create_unique_constraint("uq_users_oauth", ["oauth_provider", "oauth_sub"])


def downgrade():
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.drop_constraint("uq_users_oauth", type_="unique")
        batch_op.drop_column("oauth_sub")
        batch_op.drop_column("oauth_provider")
