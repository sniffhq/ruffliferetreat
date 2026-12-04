"""Add vet_appt_date and vet_appt_note to vaccination_record

Revision ID: a1b2c3d4e5f6
Revises: f3g4h5i6j7k8
Create Date: 2026-12-04

"""
from alembic import op
import sqlalchemy as sa

revision = 'a1b2c3d4e5f6'
down_revision = 'f3g4h5i6j7k8'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('vaccination_record',
        sa.Column('vet_appt_date', sa.Date(), nullable=True)
    )
    op.add_column('vaccination_record',
        sa.Column('vet_appt_note', sa.String(255), nullable=True)
    )


def downgrade():
    op.drop_column('vaccination_record', 'vet_appt_note')
    op.drop_column('vaccination_record', 'vet_appt_date')
