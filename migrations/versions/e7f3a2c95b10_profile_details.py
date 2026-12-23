"""profile details

Revision ID: e7f3a2c95b10
Revises: d4a8b1c6e920
"""
from alembic import op
import sqlalchemy as sa

revision = "e7f3a2c95b10"
down_revision = "d4a8b1c6e920"
branch_labels = None
depends_on = None

COLUMNS = (("study_level", 20), ("institution", 150), ("field_of_study", 150), ("country", 80))


def upgrade():
    with op.batch_alter_table("users", schema=None) as batch_op:
        for name, length in COLUMNS:
            batch_op.add_column(sa.Column(name, sa.String(length=length), nullable=True))


def downgrade():
    with op.batch_alter_table("users", schema=None) as batch_op:
        for name, _ in reversed(COLUMNS):
            batch_op.drop_column(name)
