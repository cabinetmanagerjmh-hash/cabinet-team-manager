"""Pont Pennylane : schéma, payload, jetons, endpoints (livraison 1)."""


def test_colonnes_pennylane_presentes(flask_app):
    from sqlalchemy import inspect
    from app import db
    with flask_app.app_context():
        cols = {c['name'] for c in inspect(db.engine).get_columns('onboarding_dossiers')}
    assert {'pennylane_customer_id', 'pennylane_sync_statut',
            'pennylane_sync_le', 'pennylane_payload'} <= cols


def _creer_dossier_avec_etapes(flask_app, type_dossier='creation'):
    from app import db
    from app.models import OnboardingDossier, OnboardingEtape
    from app.onboarding_steps import etapes_pour_type
    with flask_app.app_context():
        d = OnboardingDossier(nom_dossier='PL TEST', type_dossier=type_dossier)
        db.session.add(d)
        db.session.flush()
        codes = [c for c, _l, _p in etapes_pour_type(type_dossier)]
        for c in codes:
            db.session.add(OnboardingEtape(dossier_onb_id=d.id, code=c))
        db.session.commit()
        return d.id, codes


def _marquer_faites(flask_app, did, codes, admin_id=1):
    from datetime import date
    from app import db
    from app.models import OnboardingDossier
    with flask_app.app_context():
        d = db.session.get(OnboardingDossier, did)
        for c in codes:
            st = d.etape(c)
            st.date_fait = date.today()
            st.fait_par_id = admin_id
        db.session.commit()


def test_etape_finale_passe_en_propose(admin_client, flask_app):
    from app import db
    from app.models import OnboardingDossier
    did, codes = _creer_dossier_avec_etapes(flask_app)
    _marquer_faites(flask_app, did, codes[:-1])
    r = admin_client.post(f'/onboarding/{did}/etape',
                          data={'code': codes[-1], 'marquer': '1'},
                          headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r.status_code == 200
    with flask_app.app_context():
        assert db.session.get(OnboardingDossier, did).pennylane_sync_statut == 'propose'


def test_pas_de_propose_tant_qu_il_reste_une_etape(admin_client, flask_app):
    from app import db
    from app.models import OnboardingDossier
    did, codes = _creer_dossier_avec_etapes(flask_app)
    _marquer_faites(flask_app, did, codes[:-2])   # toutes sauf les 2 dernières
    admin_client.post(f'/onboarding/{did}/etape',
                      data={'code': codes[-1], 'marquer': '1'},
                      headers={'X-Requested-With': 'XMLHttpRequest'})
    with flask_app.app_context():
        # il reste codes[-2] non faite -> pas de 100 % -> pas de proposition
        assert db.session.get(OnboardingDossier, did).pennylane_sync_statut is None


def test_cree_ne_repasse_pas_en_propose(admin_client, flask_app):
    from app import db
    from app.models import OnboardingDossier
    did, codes = _creer_dossier_avec_etapes(flask_app)
    _marquer_faites(flask_app, did, codes)
    with flask_app.app_context():
        d = db.session.get(OnboardingDossier, did)
        d.pennylane_sync_statut = 'cree'
        db.session.commit()
    admin_client.post(f'/onboarding/{did}/etape',
                      data={'code': codes[0], 'marquer': '1'},
                      headers={'X-Requested-With': 'XMLHttpRequest'})
    with flask_app.app_context():
        assert db.session.get(OnboardingDossier, did).pennylane_sync_statut == 'cree'


def test_proposer_renvoie_jeton_et_url(admin_client, flask_app):
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    r = admin_client.get(f'/api/onboarding/{did}/pennylane/proposer')
    assert r.status_code == 200
    data = r.get_json()
    assert data['ok'] is True
    assert data['token']
    assert data['url'].startswith('https://app.pennylane.com/')


def test_proposer_reserve_aux_editeurs(membre_client, flask_app):
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    r = membre_client.get(f'/api/onboarding/{did}/pennylane/proposer')
    assert r.status_code == 403


def test_annuler_pose_le_statut(admin_client, flask_app):
    from app import db
    from app.models import OnboardingDossier
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    r = admin_client.post(f'/api/onboarding/{did}/pennylane/annuler')
    assert r.status_code == 200
    with flask_app.app_context():
        assert db.session.get(OnboardingDossier, did).pennylane_sync_statut == 'annule'


def test_statut_lisible(admin_client, flask_app):
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    r = admin_client.get(f'/api/onboarding/{did}/pennylane/statut')
    assert r.get_json()['statut'] == 'jamais'


def test_prefill_renvoie_payload_et_cors(admin_client, flask_app):
    from app.integrations.pl_onboarding import creer_jeton
    with flask_app.app_context():
        tok = creer_jeton(3, 1, {'nom': 'ACME'})
    r = admin_client.get(f'/api/orbit/pennylane/prefill?token={tok}',
                         headers={'Origin': 'https://app.pennylane.com'})
    assert r.status_code == 200
    assert r.get_json()['payload'] == {'nom': 'ACME'}
    assert r.headers['Access-Control-Allow-Origin'] == 'https://app.pennylane.com'


def test_prefill_jeton_invalide(flask_app):
    r = flask_app.test_client().get('/api/orbit/pennylane/prefill?token=faux')
    assert r.status_code == 404


def test_prefill_options_preflight(flask_app):
    r = flask_app.test_client().options('/api/orbit/pennylane/prefill')
    assert r.status_code == 204
    assert r.headers.get('Access-Control-Allow-Origin') == 'https://app.pennylane.com'


def test_confirmer_avec_jeton_relie_et_marque(flask_app):
    from app import db
    from app.models import OnboardingDossier
    from app.integrations.pl_onboarding import creer_jeton
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    with flask_app.app_context():
        tok = creer_jeton(did, 1, {'nom': 'ACME'})
    r = flask_app.test_client().post(
        f'/api/onboarding/{did}/pennylane/confirmer',
        json={'token': tok, 'customer_id': 98765},
        headers={'Origin': 'https://app.pennylane.com'})
    assert r.status_code == 200
    with flask_app.app_context():
        d = db.session.get(OnboardingDossier, did)
        assert d.pennylane_customer_id == '98765'
        assert d.pennylane_sync_statut == 'cree'
        st = d.etape('dossier_pennylane')
        if st is not None:                      # applicable selon le type de dossier
            assert st.est_fait


def test_confirmer_via_session_editeur(admin_client, flask_app):
    from app import db
    from app.models import OnboardingDossier
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    r = admin_client.post(f'/api/onboarding/{did}/pennylane/confirmer',
                          json={'customer_id': '42'})
    assert r.status_code == 200
    with flask_app.app_context():
        assert db.session.get(OnboardingDossier, did).pennylane_customer_id == '42'


def test_confirmer_sans_auth_refuse(flask_app):
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    r = flask_app.test_client().post(f'/api/onboarding/{did}/pennylane/confirmer',
                                     json={'customer_id': '1'})
    assert r.status_code == 403


def test_confirmer_jeton_autre_dossier_refuse(flask_app):
    from app.integrations.pl_onboarding import creer_jeton
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    with flask_app.app_context():
        tok = creer_jeton(did + 999, 1, {})
    r = flask_app.test_client().post(f'/api/onboarding/{did}/pennylane/confirmer',
                                     json={'token': tok, 'customer_id': '1'})
    assert r.status_code == 403


def test_confirmer_exempt_du_csrf(flask_app):
    """L'extension appelle confirmer sans cookie ni jeton CSRF : la route doit
    être exemptée, sinon 400 en production (CSRF actif, invisible en test)."""
    from app.integrations.pl_onboarding import creer_jeton
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    with flask_app.app_context():
        tok = creer_jeton(did, 1, {})
    flask_app.config['WTF_CSRF_ENABLED'] = True
    try:
        r = flask_app.test_client().post(
            f'/api/onboarding/{did}/pennylane/confirmer',
            json={'token': tok, 'customer_id': '1'},
            headers={'Origin': 'https://app.pennylane.com'})
    finally:
        flask_app.config['WTF_CSRF_ENABLED'] = False
    assert r.status_code == 200, r.get_data(as_text=True)


def test_detail_affiche_modale_pennylane(admin_client, flask_app):
    from app import db
    from app.models import OnboardingDossier
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    with flask_app.app_context():
        d = db.session.get(OnboardingDossier, did)
        d.pennylane_sync_statut = 'propose'
        db.session.commit()
    html = admin_client.get(f'/onboarding/{did}').get_data(as_text=True)
    assert 'modalPennylane' in html
    assert 'data-pl-statut="propose"' in html
