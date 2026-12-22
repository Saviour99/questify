"""user accounts, contact messages, study set ownership

Revision ID: c3f9a2d7e511
Revises: b7c1e4a9d2f0
Create Date: 2026-12-22 00:00:01

"""
from alembic import op
import sqlalchemy as sa

revision = 'c3f9a2d7e511'
down_revision = 'b7c1e4a9d2f0'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'users',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('email', sa.String(length=254), nullable=False),
        sa.Column('password_hash', sa.String(length=255), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_users_email', 'users', ['email'], unique=True)
    op.create_table(
        'contact_messages',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('email', sa.String(length=254), nullable=False),
        sa.Column('topic', sa.String(length=20), nullable=False),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    # Existing sets keep a null owner and stay viewable by their link.
    with op.batch_alter_table('study_sets') as batch_op:
        batch_op.add_column(sa.Column('user_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            'fk_study_sets_user_id', 'users', ['user_id'], ['id'], ondelete='CASCADE'
        )
        batch_op.create_index('ix_study_sets_user_id', ['user_id'])


def downgrade():
    with op.batch_alter_table('study_sets') as batch_op:
        batch_op.drop_index('ix_study_sets_user_id')
        batch_op.drop_constraint('fk_study_sets_user_id', type_='foreignkey')
        batch_op.drop_column('user_id')
    op.drop_table('contact_messages')
    op.drop_table('users')
