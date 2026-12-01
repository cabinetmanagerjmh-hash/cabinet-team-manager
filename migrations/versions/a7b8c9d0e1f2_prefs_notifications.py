"""users.prefs_notifications : preferences d'emails par compte (JSON).

NULL = defauts par role : les admins sont exclus du flux quotidien
(Pennylane, taches), managers et membres recoivent tout.

Revision ID: a7b8c9d0e1f2
Revises: f6a7b8c9d0e1
Create Date: 2026-12-01 13:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'a7b8c9d0e1f2'
down_revision = 'f6a7b8c9d0e1'
branch_labels = None
depends_on = None


def upgrade():
    cols = [c['name'] for c in sa.inspect(op.get_bind()).get_columns('users')]
    if 'prefs_notifications' not in cols:
        op.add_column('users', sa.Column('prefs_notifications', sa.Text(), nullable=True))


def downgrade():
    cols = [c['name'] for c in sa.inspect(op.get_bind()).get_columns('users')]
    if 'prefs_notifications' in cols:
        op.drop_column('users', 'prefs_notifications')