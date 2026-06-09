"""add leave approval fields

Revision ID: b1c2d3e4f5a6
Revises: a6d4373926c1
Create Date: 2026-05-11

"""
from alembic import op
import sqlalchemy as sa

revision = 'b1c2d3e4f5a6'
down_revision = 'a6d4373926c1'
branch_labels = None
depends_on = None


def upgrade():
    # Add status column with default 'Pending'
    with op.batch_alter_table('doctor_leaves', schema=None) as batch_op:
        batch_op.add_column(sa.Column('status', sa.String(length=20), nullable=True, server_default='Pending'))
        batch_op.add_column(sa.Column('admin_note', sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column('updated_at', sa.DateTime(), nullable=True))

    # Set existing rows to Pending
    op.execute("UPDATE doctor_leaves SET status = 'Pending' WHERE status IS NULL")


def downgrade():
    with op.batch_alter_table('doctor_leaves', schema=None) as batch_op:
        batch_op.drop_column('updated_at')
        batch_op.drop_column('admin_note')
        batch_op.drop_column('status')
