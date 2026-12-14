"""onboarding_dossiers : suivi de la création Pennylane (pont extension).

Revision ID: b8c9d0e1f2a3
Revises: a7b8c9d0e1f2
Create Date: 2026-12-14 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'b8c9d0e1f2a3'
down_revision = 'a7b8c9d0e1f2'
branch_labels = None
depends_on = None


_COLS = (
    ('pennylane_customer_id', sa.String(64)),
    ('pennylane_sync_statut', sa.String(20)),
    ('pennylane_sync_le', sa.DateTime()),
    ('pennylane_payload', sa.Text()),
)


def upgrade():
    cols = [c['name'] for c in sa.inspect(op.get_bind()).get_columns('onboarding_dossiers')]
    for name, type_ in _COLS:
        if name not in cols:
            op.add_column('onboarding_dossiers', sa.Column(name, type_, nullable=True))


def downgrade():
    cols = [c['name'] for c in sa.inspect(op.get_bind()).get_columns('onboarding_dossiers')]
    for name, _t in _COLS:
        if name in cols:
            op.drop_column('onboarding_dossiers', name)
