"""Pont Pennylane : schéma, payload, jetons, endpoints (livraison 1)."""


def test_colonnes_pennylane_presentes(flask_app):
    from sqlalchemy import inspect
    from app import db
    with flask_app.app_context():
        cols = {c['name'] for c in inspect(db.engine).get_columns('onboarding_dossiers')}
    assert {'pennylane_customer_id', 'pennylane_sync_statut',
            'pennylane_sync_le', 'pennylane_payload'} <= cols
