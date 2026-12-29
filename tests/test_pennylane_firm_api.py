"""Token API Firm (cabinet) Pennylane : stockage, priorité, route, en-tête X-Company-Id."""
import pytest


class _Resp:
    def __init__(self, status=200, data=None, text=''):
        self.status_code = status
        self._data = data if data is not None else {}
        self.text = text

    def json(self):
        return self._data


@pytest.fixture(autouse=True)
def _clean_tokens(flask_app):
    yield
    from app.integrations import pennylane as pl
    with flask_app.app_context():
        pl.save_pennylane_token('')
        pl.save_pennylane_firm_token('')


def test_tokens_firm_et_company_stockes_separement(flask_app):
    from app.integrations import pennylane as pl
    with flask_app.app_context():
        pl.save_pennylane_token('company-tok')
        pl.save_pennylane_firm_token('firm-tok')
        assert pl.get_pennylane_token() == 'company-tok'
        assert pl.get_pennylane_firm_token() == 'firm-tok'
        assert pl.get_pennylane_effective_token() == 'firm-tok'


def test_effective_token_retombe_sur_company_sans_firm(flask_app):
    from app.integrations import pennylane as pl
    with flask_app.app_context():
        pl.save_pennylane_token('company-tok')
        pl.save_pennylane_firm_token('')
        assert pl.get_pennylane_effective_token() == 'company-tok'


def test_config_firm_reserve_admin(membre_client, flask_app):
    from app.integrations import pennylane as pl
    r = membre_client.post('/pennylane/config/firm', data={'firm_token': 'firm-hack'})
    assert r.status_code == 403
    with flask_app.app_context():
        assert pl.get_pennylane_firm_token() == ''


def test_config_firm_sauvegarde_et_test(admin_client, flask_app, monkeypatch):
    from app.integrations import pennylane as pl
    seen = {}
    monkeypatch.setattr(
        pl, 'test_connexion_firm',
        lambda token=None: seen.update(token=token) or {
            'ok': True, 'message': 'Connexion Firm réussie — 3 société(s) couverte(s).',
            'societe': '3 société(s) du cabinet (token Firm)', 'siret': '', 'societes': 3})
    r = admin_client.post('/pennylane/config/firm', data={'firm_token': 'firm-route-tok'})
    assert r.status_code == 200
    j = r.get_json()
    assert j['ok'] is True
    assert seen['token'] == 'firm-route-tok'
    with flask_app.app_context():
        assert pl.get_pennylane_firm_token() == 'firm-route-tok'


def test_config_firm_vide_efface_le_token(admin_client, flask_app):
    from app.integrations import pennylane as pl
    with flask_app.app_context():
        pl.save_pennylane_firm_token('firm-route-tok')
    r = admin_client.post('/pennylane/config/firm', data={'firm_token': ''})
    assert r.status_code == 200
    assert r.get_json()['ok'] is False
    with flask_app.app_context():
        assert pl.get_pennylane_firm_token() == ''


def test_paginated_get_entete_company_id_avec_firm(monkeypatch):
    from app.integrations import pennylane as pl
    calls = []

    def fake_get(url, headers=None, params=None, timeout=None, **kw):
        calls.append({'url': url, 'headers': dict(headers or {}), 'params': dict(params or {})})
        return _Resp(200, {'items': [], 'has_more': False})

    monkeypatch.setattr(pl.requests, 'get', fake_get)
    pl._paginated_get('customer_invoices', params={'limit': 100}, token='firm-tok',
                      company_id='424242')
    assert calls[0]['headers'].get('X-Company-Id') == '424242'

    calls.clear()
    pl._paginated_get('customer_invoices', params={'limit': 100}, token='company-tok')
    assert 'X-Company-Id' not in calls[0]['headers']


def test_list_companies_firm_appelle_api_firm(flask_app, monkeypatch):
    from app.integrations import pennylane as pl
    calls = []

    def fake_get(url, headers=None, params=None, timeout=None, **kw):
        calls.append({'url': url, 'headers': dict(headers or {}), 'params': dict(params or {})})
        return _Resp(200, {'items': [{'id': 1, 'name': 'Alpha'}], 'total_pages': 1,
                           'current_page': 1, 'total_items': 1, 'per_page': 1000})

    monkeypatch.setattr(pl.requests, 'get', fake_get)
    with flask_app.app_context():
        pl.save_pennylane_firm_token('firm-tok')
        res = pl.list_companies(token='firm-tok')
    assert res == [{'id': 1, 'name': 'Alpha'}]
    assert calls[0]['url'].endswith('/api/external/firm/v1/companies')
    assert calls[0]['params']['per_page'] == 1000
    assert 'X-Company-Id' not in calls[0]['headers']


def test_test_connexion_firm_ok(flask_app, monkeypatch):
    from app.integrations import pennylane as pl
    monkeypatch.setattr(pl.requests, 'get',
                        lambda url, **kw: _Resp(200, {'items': [], 'total_items': 7}))
    with flask_app.app_context():
        pl.save_pennylane_firm_token('firm-tok')
        res = pl.test_connexion_firm()
    assert res['ok'] is True
    assert res['societes'] == 7
    assert '7 société' in res['message']


def test_test_connexion_firm_401(flask_app, monkeypatch):
    from app.integrations import pennylane as pl
    monkeypatch.setattr(pl.requests, 'get', lambda url, **kw: _Resp(401, {}, text='unauthorized'))
    with flask_app.app_context():
        res = pl.test_connexion_firm('bad-tok')
    assert res['ok'] is False
    assert '401' in res['message']


def test_resolve_company_avec_token_firm(flask_app, seed, monkeypatch):
    from app import db
    from app.integrations import pennylane as pl
    from app.models import Dossier
    seen = {}

    def fake_list(token=None):
        seen['token'] = token
        return [{'id': 111, 'name': 'Dossier Alpha'}, {'id': 222, 'name': 'Dossier Beta'}]

    monkeypatch.setattr(pl, 'list_companies', fake_list)
    with flask_app.app_context():
        dossier = db.session.get(Dossier, seed['d1'])
        res = pl.resolve_company_for_dossier(dossier, token='firm-tok')
    assert res['ok'] is True
    assert res['company_id'] == '111'
    assert res['via'] == 'companies:match'
    assert seen['token'] == 'firm-tok'


def test_get_dossier_data_firm_envoye_x_company_id(flask_app, seed, monkeypatch):
    from app import db
    from app.integrations import pennylane as pl
    from app.models import Dossier
    calls = []

    def fake_get(url, headers=None, params=None, timeout=None, **kw):
        calls.append({'url': url, 'headers': dict(headers or {}), 'params': dict(params or {})})
        return _Resp(200, {'items': [], 'has_more': False})

    monkeypatch.setattr(pl.requests, 'get', fake_get)
    monkeypatch.setattr(pl, '_fetch_accountant_customer_invoices', lambda *a, **k: [])
    monkeypatch.setattr(pl, '_fetch_internal_transactions', lambda *a, **k: [])
    monkeypatch.setattr(pl, '_detecter_nouveaux_items', lambda *a, **k: [])

    with flask_app.app_context():
        dossier = db.session.get(Dossier, seed['d1'])
        old_cid, old_tok = dossier.pennylane_customer_id, dossier.pennylane_api_token
        dossier.pennylane_customer_id = '424242'
        dossier.pennylane_api_token = None
        db.session.commit()
        pl.save_pennylane_firm_token('firm-tok')
        pl.invalidate_dossier_cache(dossier.id)
        try:
            res = pl.get_dossier_pennylane_data(dossier, force_refresh=True)
        finally:
            dossier = db.session.get(Dossier, seed['d1'])
            dossier.pennylane_customer_id = old_cid
            dossier.pennylane_api_token = old_tok
            db.session.commit()
            pl.invalidate_dossier_cache(seed['d1'])

    assert res['ok'] is True
    assert res['source_token'] == 'firm'
    paths = {c['url'].rsplit('/', 1)[-1] for c in calls}
    assert {'customer_invoices', 'supplier_invoices', 'transactions'} <= paths
    for c in calls:
        assert c['headers'].get('X-Company-Id') == '424242'


def test_sync_dossiers_utilise_api_firm(flask_app, seed, monkeypatch):
    from app import db
    from app.integrations import pennylane as pl
    from app.models import Dossier
    urls = []

    def fake_get(url, headers=None, params=None, timeout=None, **kw):
        urls.append(url)
        return _Resp(200, {'items': [{'id': 777, 'name': 'Dossier Alpha'}], 'total_pages': 1})

    monkeypatch.setattr(pl.requests, 'get', fake_get)
    with flask_app.app_context():
        dossier = db.session.get(Dossier, seed['d1'])
        old_cid = dossier.pennylane_customer_id
        dossier.pennylane_customer_id = None
        db.session.commit()
        pl.save_pennylane_firm_token('firm-tok')
        try:
            res = pl.sync_dossiers_pennylane()
        finally:
            dossier = db.session.get(Dossier, seed['d1'])
            dossier.pennylane_customer_id = old_cid
            db.session.commit()
    assert res['ok'] is True
    assert any('/api/external/firm/v1/companies' in u for u in urls)


def test_page_pennylane_affiche_champ_firm(admin_client, flask_app, monkeypatch):
    from app import routes_pennylane as rp
    from app.integrations import pennylane as pl
    monkeypatch.setattr(
        pl, 'test_connexion_firm',
        lambda token=None: {'ok': True, 'message': 'Connexion Firm réussie — 3 société(s).',
                            'societe': '3 société(s) du cabinet (token Firm)', 'siret': '',
                            'societes': 3})
    rp._PL_TEST_CACHE.update(token=None, ts=0.0, res=None, firm=False)
    with flask_app.app_context():
        pl.save_pennylane_firm_token('firm-tok-1234')
    try:
        r = admin_client.get('/pennylane')
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert 'plFirmConfigForm' in html
        assert 'Token API Firm' in html
        assert 'plFirmToken' in html
        assert 'savePlFirmConfig' in html
        assert '••••1234' in html
    finally:
        rp._PL_TEST_CACHE.update(token=None, ts=0.0, res=None, firm=False)


def _nettoyer_portefeuille(flask_app, dossier_ids=()):
    from app import db
    from app.models import AppSetting, Dossier
    with flask_app.app_context():
        AppSetting.query.filter_by(cle='PENNYLANE_PORTEFEUILLE').delete()
        for did in dossier_ids:
            d = db.session.get(Dossier, did)
            if d is not None:
                db.session.delete(d)
        db.session.commit()


def test_portefeuille_firm_reserve_admin(membre_client):
    r = membre_client.post('/pennylane/portefeuille/firm', json={})
    assert r.status_code == 403


def test_portefeuille_firm_sans_token(admin_client, flask_app):
    r = admin_client.post('/pennylane/portefeuille/firm', json={})
    assert r.status_code == 200
    j = r.get_json()
    assert j['ok'] is False
    assert 'Firm' in j['message']


def test_portefeuille_firm_charge_importe_et_lie_a_pennylane(admin_client, flask_app,
                                                              monkeypatch):
    from app import db
    from app.integrations import pennylane as pl
    from app.models import Dossier
    import app.routes_pennylane as rp

    societes = [
        {'id': 9001, 'name': 'Firm Alpha', 'client_code': 'FA01', 'siren': '111222333'},
        {'id': 9002, 'name': 'Firm Beta', 'siren': None},
    ]
    monkeypatch.setattr(pl, 'list_companies', lambda token=None: societes)
    crees_ids = []
    try:
        with flask_app.app_context():
            pl.save_pennylane_firm_token('firm-tok')
        d = admin_client.post('/pennylane/portefeuille/firm', json={}).get_json()
        assert d['ok'] is True
        assert d['total'] == 2 and d['origine'] == 'api_firm'
        s0, s1 = d['societes']
        assert s0['pl_id'] == 9001 and s0['numero_propose'] == 'FA01'
        assert s1['numero_propose'] == 'FIRM BETA'
        assert d['snapshot']['quand']

        imp = admin_client.post('/pennylane/portefeuille/importer', json={'lignes': [
            {'pl_id': s['pl_id'], 'numero': s['numero_propose'], 'intitule': s['nom'],
             'collab_id': s['collab_id'], 'regime_tva': s['regime_tva'],
             'regime_fiscale': s['regime_fiscale'], 'forme_juridique': s['forme_juridique'],
             'siren': s['siren']} for s in d['societes']
        ]}).get_json()
        assert imp['ok'] is True and imp['crees'] == 2

        with flask_app.app_context():
            doss = Dossier.query.filter(Dossier.pennylane_customer_id.in_(
                ['9001', '9002'])).all()
            crees_ids = [x.id for x in doss]
            assert len(crees_ids) == 2
            for x in doss:
                assert x.pennylane_api_token is None

            calls = []

            def fake_get(url, headers=None, params=None, timeout=None, **kw):
                calls.append({'url': url, 'headers': dict(headers or {})})
                return _Resp(200, {'items': [], 'has_more': False})

            monkeypatch.setattr(pl.requests, 'get', fake_get)
            monkeypatch.setattr(pl, '_fetch_accountant_customer_invoices', lambda *a, **k: [])
            monkeypatch.setattr(pl, '_fetch_internal_transactions', lambda *a, **k: [])
            monkeypatch.setattr(pl, '_detecter_nouveaux_items', lambda *a, **k: [])
            dossier = Dossier.query.filter_by(pennylane_customer_id='9001').first()
            pl.invalidate_dossier_cache(dossier.id)
            res = pl.get_dossier_pennylane_data(dossier, force_refresh=True)
            pl.invalidate_dossier_cache(dossier.id)
        assert res['ok'] is True and res['source_token'] == 'firm'
        assert calls
        assert all(c['headers'].get('X-Company-Id') == '9001' for c in calls)
    finally:
        _nettoyer_portefeuille(flask_app, crees_ids)
        rp_has = getattr(rp, '_PL_TEST_CACHE', None)
        if rp_has is not None:
            rp_has.update(token=None, ts=0.0, res=None, firm=False)


def test_portefeuille_firm_puis_web_fusionne_et_enregistre(admin_client, flask_app,
                                                           monkeypatch):
    from app.integrations import pennylane as pl
    from app.integrations import pl_portefeuille as pp

    _nettoyer_portefeuille(flask_app)
    try:
        with flask_app.app_context():
            pl.save_pennylane_firm_token('firm-tok')
        firm = [
            {'id': 9001, 'name': 'Firm Alpha', 'client_code': 'FA01', 'siren': '111222333'},
            {'id': 9002, 'name': 'Firm Beta', 'siren': None},
        ]
        monkeypatch.setattr(pl, 'list_companies', lambda token=None: firm)
        d1 = admin_client.post('/pennylane/portefeuille/firm', json={}).get_json()
        assert d1['ok'] is True and d1['total'] == 2
        assert d1['sources'] == {'api_firm': 2}

        web = [
            {'id': 9001, 'display_name': 'Firm Alpha', 'client_code': 'FA01',
             'siren': '111222333', 'legal_form': 'fr_sas',
             'vat_regime': 'standard', 'vat_frequency': 'quarterly',
             'accountant': {'email': 'membre@test.local', 'full_name': 'Marie Dupont'}},
            {'id': 9003, 'display_name': 'Web Gamma', 'client_code': 'WG',
             'siren': '333444555', 'vat_regime': 'not_subject_to_vat',
             'vat_frequency': 'monthly'},
        ]
        monkeypatch.setattr(pp, 'recuperer_portefeuille', lambda texte: {
            'ok': True, 'societes': web, 'origine': 'collage', 'pages': 1, 'erreurs': []})
        d2 = admin_client.post('/pennylane/portefeuille/apercu', json={
            'requete': "curl 'https://app.pennylane.com/x'"}).get_json()
        assert d2['ok'] is True and d2['total'] == 3
        assert d2['sources'] == {'api_firm': 2, 'web': 2}
        assert d2['origine'] == 'api_firm+web'
        assert d2['session_origine'] == 'collage'
        par_id = {s['pl_id']: s for s in d2['societes']}
        assert par_id[9001]['regime_tva'] == 'trimestriel'
        assert par_id[9001]['frequence_tva'] == 'trimestrielle'
        assert par_id[9001]['forme_juridique'] == 'SAS'
        assert par_id[9001]['collab_id']
        assert 9002 in par_id
        assert par_id[9003]['regime_tva'] == 'exonere'
        assert par_id[9003]['siren'] == '333444555'

        d3 = admin_client.post('/pennylane/portefeuille/apercu', json={}).get_json()
        assert d3['ok'] is True and d3['total'] == 3
        assert {s['pl_id'] for s in d3['societes']} == {9001, 9002, 9003}
        assert d3['sources'] == {'api_firm': 2, 'web': 2}
    finally:
        import app.routes_pennylane as rp
        _nettoyer_portefeuille(flask_app)
        rp_has = getattr(rp, '_PL_TEST_CACHE', None)
        if rp_has is not None:
            rp_has.update(token=None, ts=0.0, res=None, firm=False)


def test_portefeuille_import_applique_defauts_et_planifie(admin_client, flask_app):
    from app import db
    from app.models import Dossier, User, Tache
    with flask_app.app_context():
        membre = User.query.filter_by(email='membre@test.local').first()
        mid, eqid = membre.id, membre.equipe_id
    crees_ids = []
    try:
        j = admin_client.post('/pennylane/portefeuille/importer', json={
            'collab_defaut_id': mid, 'regime_tva_defaut': 'mensuel',
            'lignes': [
                {'pl_id': 9101, 'numero': 'PF-DEF-1', 'intitule': 'Sans collab ni TVA',
                 'collab_id': None, 'regime_tva': '', 'regime_fiscale': 'IS',
                 'forme_juridique': '', 'siren': None},
                {'pl_id': 9102, 'numero': 'PF-DEF-2', 'intitule': 'Web prioritaire',
                 'collab_id': None, 'regime_tva': 'exonere', 'regime_fiscale': 'IRPP',
                 'forme_juridique': 'SCI', 'siren': '123456789'},
            ]}).get_json()
        assert j['ok'] is True and j['crees'] == 2
        with flask_app.app_context():
            d1 = Dossier.query.filter_by(numero_dossier='PF-DEF-1').first()
            d2 = Dossier.query.filter_by(numero_dossier='PF-DEF-2').first()
            crees_ids = [d1.id, d2.id]
            assert d1.collaborateur_id == mid and d1.equipe_id == eqid
            assert d1.regime_tva == 'mensuel' and d1.frequence_tva == 'mensuelle'
            assert d1.pennylane_customer_id == '9101'
            assert d2.collaborateur_id == mid
            assert d2.regime_tva == 'exonere' and d2.frequence_tva is None
            assert d2.regime_fiscale == 'IRPP' and d2.forme_juridique == 'SCI'
            assert Tache.query.filter(Tache.dossier_id == d1.id).count() >= 1
    finally:
        with flask_app.app_context():
            t_ids = []
            if crees_ids:
                t_ids = [t.id for t in Tache.query.filter(Tache.dossier_id.in_(crees_ids)).all()]
                if t_ids:
                    from app.models import Notification, CommentaireTache
                    Notification.query.filter(Notification.tache_id.in_(t_ids)).delete(
                        synchronize_session=False)
                    CommentaireTache.query.filter(CommentaireTache.tache_id.in_(t_ids)).delete(
                        synchronize_session=False)
                    Tache.query.filter(Tache.id.in_(t_ids)).delete(synchronize_session=False)
            for did in crees_ids:
                d = db.session.get(Dossier, did)
                if d is not None:
                    db.session.delete(d)
            db.session.commit()
