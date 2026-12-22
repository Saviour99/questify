"""empty message

Revision ID: a0b0d121bfb3
Revises: 
Create Date: 2025-02-17 19:55:10.123448

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = 'a0b0d121bfb3'
down_revision = None
branch_labels = None
depends_on = None


def _has_table():
    return sa.inspect(op.get_bind()).has_table('qa_table')


def upgrade():
    # The original revision only altered qa_table, which nothing had created.
    if not _has_table():
        op.create_table(
            'qa_table',
            sa.Column('source_file_id', sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column('file_name', sa.String(length=100), nullable=False),
            sa.Column('question_id', sa.Integer(), nullable=False),
            sa.Column('question', sa.String(length=9000), nullable=False),
            sa.Column('option_a', sa.String(length=400), nullable=False),
            sa.Column('option_b', sa.String(length=400), nullable=False),
            sa.Column('option_c', sa.String(length=400), nullable=False),
            sa.Column('option_d', sa.String(length=400), nullable=False),
            sa.Column('answer', sa.String(length=400), nullable=False),
            sa.Column('timestamp', sa.String(length=50), nullable=False),
        )
        return

    with op.batch_alter_table('qa_table', schema=None) as batch_op:
        batch_op.alter_column('question',
               existing_type=sa.String(length=9000),
               nullable=False)
        for name in ('option_a', 'option_b', 'option_c', 'option_d', 'answer'):
            batch_op.alter_column(name,
                   existing_type=sa.String(length=100),
                   type_=sa.String(length=400),
                   existing_nullable=False)


def downgrade():
    with op.batch_alter_table('qa_table', schema=None) as batch_op:
        for name in ('answer', 'option_d', 'option_c', 'option_b', 'option_a'):
            batch_op.alter_column(name,
                   existing_type=sa.String(length=400),
                   type_=sa.String(length=100),
                   existing_nullable=False)
        batch_op.alter_column('question',
               existing_type=sa.String(length=9000),
               nullable=True)
