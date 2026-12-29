"""suivi_temps : sessions de suivi de temps + seuil d'inactivite par utilisateur.

Revision ID: a9b0c1d2e3f4
Revises: b8c9d0e1f2a3
Create Date: 2026-12-29 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'a9b0c1d2e3f4'
down_revision = 'b8c9d0e1f2a3'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = inspector.get_table_names()

    if 'suivi_temps' not in tables:
        op.create_table(
            'suivi_temps',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
            sa.Column('tache_id', sa.Integer(), sa.ForeignKey('taches.id', ondelete='SET NULL'), nullable=True),
            sa.Column('dossier_id', sa.Integer(), sa.ForeignKey('dossiers.id', ondelete='SET NULL'), nullable=True),
            sa.Column('libelle', sa.String(200), nullable=False),
            sa.Column('debut', sa.DateTime(), nullable=False),
            sa.Column('fin', sa.DateTime(), nullable=True),
            sa.Column('duree_secondes', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('duree_inactivite_secondes', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('statut', sa.String(20), nullable=False, server_default='en_cours'),
            sa.Column('pause_debut', sa.DateTime(), nullable=True),
            sa.Column('derniere_activite', sa.DateTime(), nullable=True),
            sa.Column('dernier_motif_pause', sa.String(20), nullable=True),
            sa.Column('cree_le', sa.DateTime(), nullable=True),
            sa.Column('modifie_le', sa.DateTime(), nullable=True),
        )
    else:
        cols = {c['name'] for c in inspector.get_columns('suivi_temps')}
        expected = (
            ('tache_id', sa.Integer()),
            ('dossier_id', sa.Integer()),
            ('pause_debut', sa.DateTime()),
            ('derniere_activite', sa.DateTime()),
            ('dernier_motif_pause', sa.String(20)),
            ('duree_inactivite_secondes', sa.Integer()),
        )
        for name, type_ in expected:
            if name not in cols:
                op.add_column('suivi_temps', sa.Column(name, type_, nullable=True))

    inspector = sa.inspect(bind)
    tables = inspector.get_table_names()
    indexes = {ix['name'] for ix in inspector.get_indexes('suivi_temps')} if 'suivi_temps' in tables else set()
    for name, cols in (
        ('ix_suivi_temps_user_id', ['user_id']),
        ('ix_suivi_temps_tache_id', ['tache_id']),
        ('ix_suivi_temps_dossier_id', ['dossier_id']),
        ('ix_suivi_temps_statut', ['statut']),
    ):
        if name not in indexes:
            op.create_index(name, 'suivi_temps', cols)

    if 'users' in tables:
        user_cols = [c['name'] for c in sa.inspect(bind).get_columns('users')]
        if 'seuil_inactivite_min' not in user_cols:
            op.add_column('users', sa.Column('seuil_inactivite_min', sa.Integer(), nullable=False, server_default='5'))


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = inspector.get_table_names()
    if 'users' in tables:
        user_cols = [c['name'] for c in inspector.get_columns('users')]
        if 'seuil_inactivite_min' in user_cols:
            op.drop_column('users', 'seuil_inactivite_min')
    if 'suivi_temps' in tables:
        op.drop_table('suivi_temps')
