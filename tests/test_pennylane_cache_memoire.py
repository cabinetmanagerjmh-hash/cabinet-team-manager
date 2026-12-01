"""Cache Pennylane en mémoire uniquement (plus de cache DB) + rétention items."""
from datetime import date, timedelta


def test_cache_memoire_sans_ecriture_db(flask_app):
    """_cache_save/_cache_load n'écrivent plus rien dans app_settings."""
    from app.models import AppSetting
    from app.integrations import pennylane as pl

    pl._MEM.pop(999, None)
    pl._cache_save(999, {'ok': True, 'factures': []})
    res, fresh = pl._cache_load(999)
    assert res == {'ok': True, 'factures': []}
    assert fresh is True

    pl.invalidate_dossier_cache(999)
    assert pl._cache_load(999) == (None, False)

    with flask_app.app_context():
        assert AppSetting.query.filter_by(cle='PL_CACHE_V2_999').first() is None


def test_purge_caches_obsoletes(flask_app):
    from app import db
    from app.models import AppSetting
    from app.integrations.pennylane import purger_caches_pennylane_obsoletes

    with flask_app.app_context():
        db.session.add_all([
            AppSetting(cle='PL_CACHE_V2_1', valeur='{}', service='pennylane'),
            AppSetting(cle='ZZ_TEST_KEEP', valeur='x'),
        ])
        db.session.commit()
        try:
            n = purger_caches_pennylane_obsoletes()
            assert n >= 1
            assert AppSetting.query.filter_by(cle='PL_CACHE_V2_1').first() is None
            assert AppSetting.query.filter_by(cle='ZZ_TEST_KEEP').first() is not None
        finally:
            AppSetting.query.filter_by(cle='ZZ_TEST_KEEP').delete()
            db.session.commit()


def test_purge_items_seulement_vieux_traites(flask_app, seed):
    from app import db
    from app.models import PennylaneItem
    from app.integrations.pennylane import purger_items_pennylane_anciens

    vieux = (date.today() - timedelta(days=800)).isoformat()
    recent = (date.today() - timedelta(days=10)).isoformat()
    with flask_app.app_context():
        items = [
            PennylaneItem(dossier_id=seed['d1'], item_type='facture_vente', item_id='old-traite',
                          date_item=vieux, statut='traite', digest_envoye=True),
            PennylaneItem(dossier_id=seed['d1'], item_type='facture_vente', item_id='old-a-traiter',
                          date_item=vieux, statut='a_traiter', digest_envoye=False),
            PennylaneItem(dossier_id=seed['d1'], item_type='facture_vente', item_id='recent-traite',
                          date_item=recent, statut='traite', digest_envoye=True),
        ]
        db.session.add_all(items)
        db.session.commit()
        ids = [i.id for i in items]
        try:
            assert purger_items_pennylane_anciens() == 1
            restants = {i.item_id for i in PennylaneItem.query.filter(
                PennylaneItem.id.in_(ids)).all()}
            assert restants == {'old-a-traiter', 'recent-traite'}
        finally:
            PennylaneItem.query.filter(PennylaneItem.id.in_(ids)).delete(synchronize_session=False)
            db.session.commit()


def test_api_settings_exclut_cache(admin_client, flask_app):
    from app import db
    from app.models import AppSetting

    with flask_app.app_context():
        db.session.add(AppSetting(cle='PL_CACHE_V2_777', valeur='{}'))
        db.session.commit()
    try:
        r = admin_client.get('/api/settings')
        assert r.status_code == 200
        cles = [s['cle'] for s in r.get_json()['settings']]
        assert 'PL_CACHE_V2_777' not in cles
    finally:
        with flask_app.app_context():
            AppSetting.query.filter_by(cle='PL_CACHE_V2_777').delete()
            db.session.commit()
