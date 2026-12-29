"""Création automatique du dossier JMH Orbit + société Pennylane depuis l'onboarding."""
from datetime import date

import pytest


def _dossier_complet(flask_app, nom='ONB CREATION TEST', type_dossier='creation'):
    from app import db
    from app.models import OnboardingDossier, OnboardingEtape
    from app.onboarding_steps import etapes_pour_type
    with flask_app.app_context():
        d = OnboardingDossier(nom_dossier=nom, type_dossier=type_dossier,
                              nom_client='Client Test', mail='client@test.local',
                              telephone='0102030405', etablissement='Paris',
                              ec_chef_mission='Marie Dupont',
                              honoraires_an=24000.0,
                              date_debut_mission=date(2027, 1, 1),
                              polyacte=True, social=False,
                              collab_comptable='Marie Dupont',
                              collab_juridique='Paul Martin')
        db.session.add(d)
        db.session.flush()
        codes = [c for c, _l, _p in etapes_pour_type(type_dossier)]
        for c in codes:
            db.session.add(OnboardingEtape(dossier_onb_id=d.id, code=c))
        db.session.commit()
        return d.id, codes


def _marquer_faites(flask_app, did, codes, admin_id=1):
    from app import db
    from app.models import OnboardingDossier
    with flask_app.app_context():
        d = db.session.get(OnboardingDossier, did)
        for c in codes:
            st = d.etape(c)
            st.date_fait = date.today()
            st.fait_par_id = admin_id
        db.session.commit()


def _nettoyer(flask_app, onboarding_ids=(), dossier_ids=()):
    from app import db
    from app.models import (OnboardingDossier, OnboardingEtape, Dossier, Tache,
                            CommentaireTache, Notification, AppSetting)
    with flask_app.app_context():
        t_ids = []
        if dossier_ids:
            t_ids = [t.id for t in Tache.query.filter(
                Tache.dossier_id.in_(dossier_ids)).all()]
        if t_ids:
            Notification.query.filter(Notification.tache_id.in_(t_ids)).delete(
                synchronize_session=False)
            CommentaireTache.query.filter(CommentaireTache.tache_id.in_(t_ids)).delete(
                synchronize_session=False)
            Tache.query.filter(Tache.id.in_(t_ids)).delete(synchronize_session=False)
        for did in dossier_ids:
            d = db.session.get(Dossier, did)
            if d is not None:
                db.session.delete(d)
        for oid in onboarding_ids:
            OnboardingEtape.query.filter_by(dossier_onb_id=oid).delete(
                synchronize_session=False)
            o = db.session.get(OnboardingDossier, oid)
            if o is not None:
                db.session.delete(o)
        AppSetting.query.filter_by(cle='ONBOARDING_PL_CURL_CREATE').delete()
        db.session.commit()


def test_creer_dossier_depuis_onboarding(flask_app, seed):
    from app import db
    from app.models import OnboardingDossier, Dossier, User, Tache
    oid, codes = _dossier_complet(flask_app)
    _marquer_faites(flask_app, oid, codes)
    created = []
    try:
        with flask_app.app_context():
            from app.onboarding_dossier import creer_ou_lier_dossier
            d = db.session.get(OnboardingDossier, oid)
            admin = User.query.filter_by(email='admin@test.local').first()
            dossier, cree = creer_ou_lier_dossier(d, createur=admin)
            created.append(dossier.id)
            assert cree is True
            assert dossier.numero_dossier == 'ONB CREATION TEST'
            assert dossier.intitule == 'ONB CREATION TEST'
            marie = User.query.filter_by(email='membre@test.local').first()
            assert dossier.collaborateur_id == marie.id
            assert dossier.regime_tva == 'mensuel'
            assert dossier.frequence_tva == 'mensuelle'
            assert dossier.regime_fiscale == 'IS'
            assert dossier.honoraires_mensuel == pytest.approx(2000.0)
            assert dossier.date_limite_declaration == date(2027, 1, 1)
            paul = User.query.filter_by(email='autre@test.local').first()
            assert dossier.charge_juridique_id == paul.id
            assert dossier.collaborateur_social_id is None
            assert d.dossier_id == dossier.id
            assert Tache.query.filter(Tache.dossier_id == dossier.id).count() >= 1

            # idempotence : un second appel relie le même dossier
            dossier2, cree2 = creer_ou_lier_dossier(d, createur=admin)
            assert cree2 is False and dossier2.id == dossier.id
    finally:
        _nettoyer(flask_app, onboarding_ids=[oid], dossier_ids=created)


def test_numero_unique_si_homonyme_different(flask_app):
    from app import db
    from app.models import OnboardingDossier, OnboardingEtape, Dossier
    from app.onboarding_steps import etapes_pour_type
    oid = None
    created = []
    try:
        with flask_app.app_context():
            existant = Dossier(numero_dossier='COLLISION TEST',
                               intitule='Un autre dossier')
            db.session.add(existant)
            db.session.flush()
            created.append(existant.id)
            d = OnboardingDossier(nom_dossier='COLLISION TEST',
                                  type_dossier='creation')
            db.session.add(d)
            db.session.flush()
            for c, _l, _p in etapes_pour_type('creation'):
                db.session.add(OnboardingEtape(dossier_onb_id=d.id, code=c))
            db.session.commit()
            oid = d.id
            from app.onboarding_dossier import creer_ou_lier_dossier
            d = db.session.get(OnboardingDossier, oid)
            dossier, cree = creer_ou_lier_dossier(d)
            created.append(dossier.id)
            assert cree is True
            assert dossier.numero_dossier == 'COLLISION TEST-2'
            assert dossier.intitule == 'COLLISION TEST'
    finally:
        _nettoyer(flask_app, onboarding_ids=[oid] if oid else [],
                  dossier_ids=created)


def test_route_creation_dossier_reservee_editeurs(membre_client, flask_app):
    oid, codes = _dossier_complet(flask_app)
    _marquer_faites(flask_app, oid, codes)
    try:
        r = membre_client.post(f'/api/onboarding/{oid}/dossier/creer')
        assert r.status_code == 403
    finally:
        _nettoyer(flask_app, onboarding_ids=[oid])


def test_route_creation_dossier_exige_pipeline_complet(admin_client, flask_app):
    oid, _codes = _dossier_complet(flask_app)
    try:
        r = admin_client.post(f'/api/onboarding/{oid}/dossier/creer')
        assert r.status_code == 400
        assert r.get_json()['ok'] is False
    finally:
        _nettoyer(flask_app, onboarding_ids=[oid])


def test_route_creation_dossier_ok_et_detail_affiche_carte(admin_client, flask_app):
    from app import db
    from app.models import OnboardingDossier
    oid, codes = _dossier_complet(flask_app)
    _marquer_faites(flask_app, oid, codes)
    created = []
    try:
        html = admin_client.get(f'/onboarding/{oid}').get_data(as_text=True)
        assert 'obCreationCard' in html
        assert 'Créer le dossier automatiquement' in html
        assert 'obBtnApp' in html and 'obBtnTout' in html
        assert 'plCurlCreate' in html

        r = admin_client.post(f'/api/onboarding/{oid}/dossier/creer')
        assert r.status_code == 200
        j = r.get_json()
        assert j['ok'] is True and j['cree'] is True
        created.append(j['dossier_id'])
        assert j['numero_dossier'] == 'ONB CREATION TEST'
        assert j['url'].startswith('/pennylane/dossier/')
        with flask_app.app_context():
            assert db.session.get(OnboardingDossier, oid).dossier_id == j['dossier_id']
        # second appel : relié, pas dupliqué
        j2 = admin_client.post(f'/api/onboarding/{oid}/dossier/creer').get_json()
        assert j2['ok'] is True and j2['cree'] is False
        assert j2['dossier_id'] == j['dossier_id']
    finally:
        _nettoyer(flask_app, onboarding_ids=[oid], dossier_ids=created)


def test_route_pennylane_creer_sans_config_repli_extension(admin_client, flask_app,
                                                          monkeypatch):
    from app import db
    from app.models import OnboardingDossier
    from app.integrations import pl_onboarding as plo
    monkeypatch.setattr(plo, 'chercher_societe_existante', lambda nom: None)
    oid, codes = _dossier_complet(flask_app)
    _marquer_faites(flask_app, oid, codes)
    try:
        r = admin_client.post(f'/api/onboarding/{oid}/pennylane/creer')
        assert r.status_code == 200
        j = r.get_json()
        assert j['ok'] is False and j['fallback'] == 'extension'
        with flask_app.app_context():
            d = db.session.get(OnboardingDossier, oid)
            assert d.pennylane_sync_statut == 'propose'
            assert d.pennylane_customer_id is None
    finally:
        _nettoyer(flask_app, onboarding_ids=[oid])


def test_route_pennylane_creer_serveur_lie_onboarding_et_dossier(admin_client, flask_app,
                                                                  monkeypatch):
    from app import db
    from app.models import OnboardingDossier
    from app.integrations import pl_onboarding as plo
    monkeypatch.setattr(plo, 'chercher_societe_existante', lambda nom: None)
    monkeypatch.setattr(plo, 'get_curl_create', lambda: 'curl modele')
    vus = {}

    def faux_exec(payload, curl):
        vus['payload'] = payload
        return {'ok': True, 'customer_id': '5551', 'mode': 'serveur'}

    monkeypatch.setattr(plo, 'executer_creation_serveur', faux_exec)
    oid, codes = _dossier_complet(flask_app)
    _marquer_faites(flask_app, oid, codes)
    created = []
    try:
        r_app = admin_client.post(f'/api/onboarding/{oid}/dossier/creer')
        created.append(r_app.get_json()['dossier_id'])
        r = admin_client.post(f'/api/onboarding/{oid}/pennylane/creer')
        assert r.status_code == 200
        j = r.get_json()
        assert j['ok'] is True and j['mode'] == 'serveur'
        assert j['customer_id'] == '5551'
        assert vus['payload']['raison_sociale'] == 'ONB CREATION TEST'
        assert vus['payload']['email'] == 'client@test.local'
        with flask_app.app_context():
            d = db.session.get(OnboardingDossier, oid)
            assert d.pennylane_customer_id == '5551'
            assert d.pennylane_sync_statut == 'cree'
            assert d.etape('dossier_pennylane').est_fait
            doss = d.dossier
            assert doss.pennylane_customer_id == '5551'
        # déjà créé : réponse idempotente
        j2 = admin_client.post(f'/api/onboarding/{oid}/pennylane/creer').get_json()
        assert j2['ok'] is True and j2['mode'] == 'deja'
        assert j2['customer_id'] == '5551'
    finally:
        _nettoyer(flask_app, onboarding_ids=[oid], dossier_ids=created)


def test_route_pennylane_creer_doublon_propose_liaison(admin_client, flask_app,
                                                      monkeypatch):
    from app import db
    from app.models import OnboardingDossier
    from app.integrations import pl_onboarding as plo
    monkeypatch.setattr(plo, 'chercher_societe_existante',
                        lambda nom: {'id': '77', 'name': nom})
    oid, codes = _dossier_complet(flask_app)
    _marquer_faites(flask_app, oid, codes)
    try:
        j = admin_client.post(f'/api/onboarding/{oid}/pennylane/creer').get_json()
        assert j['ok'] is False and j['fallback'] == 'lier'
        assert j['existe']['id'] == '77'
        with flask_app.app_context():
            d = db.session.get(OnboardingDossier, oid)
            assert d.pennylane_customer_id is None
            assert d.pennylane_sync_statut == 'propose'
    finally:
        _nettoyer(flask_app, onboarding_ids=[oid])


def test_route_pennylane_creer_reservee_editeurs(membre_client, flask_app):
    oid, codes = _dossier_complet(flask_app)
    _marquer_faites(flask_app, oid, codes)
    try:
        assert membre_client.post(
            f'/api/onboarding/{oid}/pennylane/creer').status_code == 403
    finally:
        _nettoyer(flask_app, onboarding_ids=[oid])


def test_config_curl_admin_et_validation(admin_client, membre_client, flask_app):
    from app.integrations import pl_onboarding as plo
    curl_ok = ("curl 'https://app.pennylane.com/api/companies' "
               "-H 'content-type: application/json' --data-raw "
               "'{\"company\":{\"name\":\"ACME\"}}'")
    try:
        assert membre_client.post(
            '/api/onboarding/pennylane/curl-create',
            json={'curl': curl_ok}).status_code == 403
        r = admin_client.post('/api/onboarding/pennylane/curl-create',
                              json={'curl': "curl 'https://evil.example/x' -d 'a=1'"})
        assert r.status_code == 400
        r = admin_client.post('/api/onboarding/pennylane/curl-create',
                              json={'curl': "curl 'https://app.pennylane.com/x'"})
        assert r.status_code == 400   # GET refusé, il faut un POST
        r = admin_client.post('/api/onboarding/pennylane/curl-create',
                              json={'curl': curl_ok})
        assert r.status_code == 200 and r.get_json()['configure'] is True
        with flask_app.app_context():
            assert plo.get_curl_create() == curl_ok
        r = admin_client.post('/api/onboarding/pennylane/curl-create',
                              json={'curl': ''})
        assert r.status_code == 200 and r.get_json()['configure'] is False
        with flask_app.app_context():
            assert plo.get_curl_create() == ''
    finally:
        _nettoyer(flask_app)


def test_curl_jamais_renvoye_dans_le_html(admin_client, flask_app):
    from app.integrations import pl_onboarding as plo
    secret = "curl 'https://app.pennylane.com/api/companies' -b 'session=SECRET-COOKIE' -d 'a=1'"
    oid, codes = _dossier_complet(flask_app)
    try:
        with flask_app.app_context():
            plo.set_curl_create(secret)
        html = admin_client.get(f'/onboarding/{oid}').get_data(as_text=True)
        assert 'SECRET-COOKIE' not in html
        assert 'Modèle configuré' in html
    finally:
        _nettoyer(flask_app, onboarding_ids=[oid])
