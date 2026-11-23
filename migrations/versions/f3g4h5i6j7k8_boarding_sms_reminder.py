"""Add sms_reminder_sent to boarding

Revision ID: f3g4h5i6j7k8
Revises: e2f3g4h5i6j7
Create Date: 2026-11-23

"""
from alembic import op
import sqlalchemy as sa

revision = 'f3g4h5i6j7k8'
down_revision = 'e2f3g4h5i6j7'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('boarding',
        sa.Column('sms_reminder_sent', sa.Boolean(), nullable=False, server_default='0')
    )


def downgrade():
    op.drop_column('boarding', 'sms_reminder_sent')
