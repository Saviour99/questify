"""study sets, questions, flashcards, lessons

Revision ID: b7c1e4a9d2f0
Revises: a0b0d121bfb3
Create Date: 2026-12-22 00:00:00

"""
from alembic import op
import sqlalchemy as sa

revision = 'b7c1e4a9d2f0'
down_revision = 'a0b0d121bfb3'
branch_labels = None
depends_on = None


def _set_id(**kwargs):
    return sa.Column('set_id', sa.Integer(),
                     sa.ForeignKey('study_sets.id', ondelete='CASCADE'),
                     nullable=False, **kwargs)


def upgrade():
    op.create_table(
        'study_sets',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('token', sa.String(length=64), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=False),
        sa.Column('filename', sa.String(length=255), nullable=True),
        sa.Column('difficulty', sa.String(length=10), nullable=False),
        sa.Column('notice', sa.String(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_study_sets_token', 'study_sets', ['token'], unique=True)
    for table in ('questions', 'flashcards'):
        op.create_table(
            table,
            sa.Column('id', sa.Integer(), primary_key=True),
            _set_id(),
            sa.Column('number', sa.Integer(), nullable=False),
            sa.Column('data', sa.JSON(), nullable=False),
        )
        op.create_index(f'ix_{table}_set_id', table, ['set_id'])
    op.create_table(
        'lessons',
        sa.Column('id', sa.Integer(), primary_key=True),
        _set_id(unique=True),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )


def downgrade():
    op.drop_table('lessons')
    op.drop_table('flashcards')
    op.drop_table('questions')
    op.drop_table('study_sets')
