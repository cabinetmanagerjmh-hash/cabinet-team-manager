"""suivi_temps : sous-categories personnelles pour les suivis « Pas specifique ».

Revision ID: b1c2d3e4f5a6
Revises: a9b0c1d2e3f4
Create Date: 2026-12-29 15:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'b1c2d3e4f5a6'
down_revision = 'a9b0c1d2e3f4'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = inspector.get_table_names()

    if 'suivi_sous_categories' not in tables:
        op.create_table(
            'suivi_sous_categories',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('nom', sa.String(80), nullable=False),
            sa.Column('ordre', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('cree_le', sa.DateTime(), nullable=True),
            sa.UniqueConstraint('user_id', 'nom', name='uq_suivi_sous_categories_user_nom'),
        )
    inspector = sa.inspect(bind)
    indexes = {ix['name'] for ix in inspector.get_indexes('suivi_sous_categories')}
    if 'ix_suivi_sous_categories_user_id' not in indexes:
        op.create_index('ix_suivi_sous_categories_user_id', 'suivi_sous_categories', ['user_id'])

    if 'suivi_temps' in tables:
        st_cols = {c['name'] for c in inspector.get_columns('suivi_temps')}
        if 'sous_categorie' not in st_cols:
            op.add_column('suivi_temps', sa.Column('sous_categorie', sa.String(80), nullable=True))
        st_indexes = {ix['name'] for ix in inspector.get_indexes('suivi_temps')}
        if 'ix_suivi_temps_sous_categorie' not in st_indexes:
            op.create_index('ix_suivi_temps_sous_categorie', 'suivi_temps', ['sous_categorie'])


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = inspector.get_table_names()
    if 'suivi_temps' in tables:
        st_cols = {c['name'] for c in inspector.get_columns('suivi_temps')}
        if 'sous_categorie' in st_cols:
            op.drop_column('suivi_temps', 'sous_categorie')
    if 'suivi_sous_categories' in tables:
        op.drop_table('suivi_sous_categories')
