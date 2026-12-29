"""Suivi de temps : chrono (Alt+T), heartbeat, inactivité, page agenda.

Vérifie :
- démarrage validé (libellé + dossier accessible), une seule session active ;
- accumulation du temps actif par heartbeat, pauses (manuelle / inactivité) ;
- reprise auto après inactivité, arrêt manuel, arrêt auto à la fin d'une tâche ;
- visibilité des entrées par rôle (membre / manager / admin) et suppression ;
- seuil d'inactivité personnel.
"""
from datetime import datetime, timedelta

import pytest


@pytest.fixture(autouse=True)
def _reset_suivi(flask_app):
    from app import db
    from app.models import SuiviTemps, SuiviSousCategorie
    with flask_app.app_context():
        SuiviTemps.query.delete()
        SuiviSousCategorie.query.delete()
        db.session.commit()
    yield
    with flask_app.app_context():
        SuiviTemps.query.delete()
        SuiviSousCategorie.query.delete()
        db.session.commit()


@pytest.fixture()
def st_data(flask_app, seed):
    """Dossiers et tâches dédiés au suivi de temps (indépendants des mutations
    faites sur les données du seed par les autres tests)."""
    from app import db
    from app.models import SuiviTemps, User, Dossier, Tache
    from datetime import date, timedelta
    with flask_app.app_context():
        membre = User.query.filter_by(email='membre@test.local').first()
        autre = User.query.filter_by(email='autre@test.local').first()
        ds = Dossier(numero_dossier='D-ST-001', intitule='Dossier Suivi',
                     collaborateur_id=membre.id, regime_tva='ca3')
        da = Dossier(numero_dossier='D-ST-002', intitule='Dossier Suivi Autre',
                     collaborateur_id=autre.id, regime_tva='ca3')
        db.session.add_all([ds, da])
        db.session.flush()
        ts = Tache(titre='Tache suivi membre', assigne_a=membre.id, cree_par=membre.id,
                   dossier_id=ds.id, date_echeance=date.today() + timedelta(days=5))
        ta = Tache(titre='Tache suivi autre', assigne_a=autre.id, cree_par=autre.id,
                   dossier_id=da.id, date_echeance=date.today() + timedelta(days=5))
        db.session.add_all([ts, ta])
        db.session.commit()
        ids = {'ds': ds.id, 'da': da.id, 'ts': ts.id, 'ta': ta.id,
               'membre_id': membre.id, 'autre_id': autre.id}
    yield ids
    with flask_app.app_context():
        SuiviTemps.query.delete()
        db.session.commit()
        for tid in (ids['ts'], ids['ta']):
            t = Tache.query.get(tid)
            if t:
                db.session.delete(t)
        db.session.commit()
        for did in (ids['ds'], ids['da']):
            d = Dossier.query.get(did)
            if d:
                db.session.delete(d)
        db.session.commit()


@pytest.fixture()
def horloge(monkeypatch):
    etat = {'now': datetime(2026, 6, 15, 9, 0, 0)}
    monkeypatch.setattr('app.routes_suivi_temps._maintenant', lambda: etat['now'])
    return etat


def _avancer(horloge, secondes):
    horloge['now'] = horloge['now'] + timedelta(seconds=secondes)


def _demarrer(client, libelle='Prépa TVA', dossier_id=None, tache_id=None):
    payload = {'libelle': libelle}
    if dossier_id:
        payload['dossier_id'] = dossier_id
    if tache_id:
        payload['tache_id'] = tache_id
    return client.post('/api/suivi-temps/demarrer', json=payload)


def _session(flask_app, sid):
    from app.models import SuiviTemps
    with flask_app.app_context():
        return SuiviTemps.query.get(sid)


def _login_autre(flask_app):
    client = flask_app.test_client()
    r = client.post('/login', data={'email': 'autre@test.local', 'password': 'MembreTest123!'})
    assert r.status_code in (200, 302)
    return client


def test_page_suivi_temps(membre_client):
    r = membre_client.get('/suivi-temps')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'Suivi de temps' in html
    assert 'tmWidget' in html
    assert 'tmCalendar' in html


def test_demarrer_valide_et_session_unique(flask_app, st_data, membre_client, horloge):
    r = _demarrer(membre_client, 'Préparation bilan', st_data['ds'])
    assert r.status_code == 200
    data = r.get_json()
    assert data['ok'] is True
    active = data['active']
    assert active['libelle'] == 'Préparation bilan'
    assert active['dossier_numero'] == 'D-ST-001'
    assert active['statut'] == 'en_cours'

    # Un second démarrage tant que la session est vivante est refusé.
    r2 = _demarrer(membre_client, 'Autre tâche', st_data['ds'])
    assert r2.status_code == 409
    assert r2.get_json()['ok'] is False

    actif = membre_client.get('/api/suivi-temps/actif').get_json()
    assert actif['ok'] is True
    assert actif['active']['id'] == active['id']
    dossiers_visibles = [d['id'] for d in actif['dossiers']]
    assert st_data['ds'] in dossiers_visibles
    assert st_data['da'] not in dossiers_visibles


def test_demarrer_validations(flask_app, st_data, membre_client, horloge):
    r = _demarrer(membre_client, '', st_data['ds'])
    assert r.status_code == 400
    r = _demarrer(membre_client, 'Sans dossier', None)
    assert r.status_code == 400
    # Dossier d'un autre membre : interdit.
    r = _demarrer(membre_client, 'Traitement', st_data['da'])
    assert r.status_code == 403
    # Tâche hors périmètre : interdite.
    r = _demarrer(membre_client, 'Traitement', st_data['ds'], st_data['ta'])
    assert r.status_code == 403


def test_demarrer_associe_tache_et_dossier(flask_app, st_data, membre_client, horloge):
    r = _demarrer(membre_client, 'Prépa TVA trimestrielle', st_data['ds'], st_data['ts'])
    assert r.status_code == 200
    active = r.get_json()['active']
    assert active['tache_id'] == st_data['ts']
    assert active['tache_titre'] == 'Tache suivi membre'
    assert active['dossier_id'] == st_data['ds']


def test_heartbeat_accumule_temps_actif(flask_app, st_data, membre_client, horloge):
    sid = _demarrer(membre_client, 'Suivi client', st_data['ds']).get_json()['active']['id']

    _avancer(horloge, 25)
    r = membre_client.post('/api/suivi-temps/heartbeat', json={'inactif': False}).get_json()
    assert r['active']['duree_secondes'] == 25

    _avancer(horloge, 25)
    r = membre_client.post('/api/suivi-temps/heartbeat', json={'inactif': False}).get_json()
    assert r['active']['duree_secondes'] == 50

    # Écart supérieur au seuil d'orphelin : la session est clôturée au dernier heartbeat.
    _avancer(horloge, 20 * 60)
    r = membre_client.post('/api/suivi-temps/heartbeat', json={'inactif': False}).get_json()
    assert r['ok'] is True
    assert r['active'] is None
    s = _session(flask_app, sid)
    assert s.statut == 'terminee'
    assert s.duree_secondes == 50
    assert s.fin == horloge['now'] - timedelta(minutes=20)


def test_pause_manuelle_puis_reprise_puis_arret(flask_app, st_data, membre_client, horloge):
    sid = _demarrer(membre_client, 'Relances', st_data['ds']).get_json()['active']['id']

    _avancer(horloge, 60)
    r = membre_client.post('/api/suivi-temps/pause', json={'actif': False}).get_json()
    assert r['active']['statut'] == 'en_pause'
    assert r['active']['dernier_motif_pause'] == 'manuel'
    assert r['active']['duree_secondes'] == 60

    _avancer(horloge, 120)
    r = membre_client.post('/api/suivi-temps/pause', json={'actif': True}).get_json()
    assert r['active']['statut'] == 'en_cours'
    assert r['active']['duree_secondes'] == 60
    assert r['active']['duree_inactivite_secondes'] == 120

    _avancer(horloge, 30)
    r = membre_client.post('/api/suivi-temps/terminer', json={}).get_json()
    assert r['ok'] is True
    assert r['active'] is None
    assert r['entry']['duree_secondes'] == 90
    assert r['entry']['duree_inactivite_secondes'] == 120
    s = _session(flask_app, sid)
    assert s.statut == 'terminee'
    assert s.fin == horloge['now']


def test_inactivite_pause_et_reprise_automatique(flask_app, st_data, membre_client, horloge):
    sid = _demarrer(membre_client, 'Saisie comptable', st_data['ds']).get_json()['active']['id']

    _avancer(horloge, 10)
    r = membre_client.post('/api/suivi-temps/heartbeat', json={'inactif': False}).get_json()
    assert r['active']['duree_secondes'] == 10

    # Seuil souris dépassé : passage en pause d'inactivité.
    _avancer(horloge, 25)
    r = membre_client.post('/api/suivi-temps/heartbeat', json={'inactif': True}).get_json()
    assert r['active']['statut'] == 'en_pause'
    assert r['active']['dernier_motif_pause'] == 'inactivite'
    assert r['active']['duree_secondes'] == 35

    # Keepalive pendant la pause : l'inactivité s'accumule, le temps actif fige.
    _avancer(horloge, 40)
    r = membre_client.post('/api/suivi-temps/heartbeat', json={'inactif': True}).get_json()
    assert r['active']['statut'] == 'en_pause'
    assert r['active']['duree_secondes'] == 35
    assert r['active']['duree_inactivite_secondes'] == 40

    # Mouvement de souris : reprise automatique.
    _avancer(horloge, 15)
    r = membre_client.post('/api/suivi-temps/heartbeat', json={'inactif': False}).get_json()
    assert r['active']['statut'] == 'en_cours'
    assert r['active']['duree_inactivite_secondes'] == 55
    assert r['active']['duree_secondes'] == 35

    _avancer(horloge, 5)
    r = membre_client.post('/api/suivi-temps/terminer', json={}).get_json()
    assert r['entry']['duree_secondes'] == 40
    assert r['entry']['duree_inactivite_secondes'] == 55
    assert _session(flask_app, sid).statut == 'terminee'


def test_arret_auto_tache_terminee(flask_app, st_data, membre_client, horloge, monkeypatch):
    monkeypatch.setattr('app.integrations.brevo.send_email_via_brevo_api',
                        lambda **kwargs: True)
    from app import db
    from app.models import Tache
    sid = _demarrer(membre_client, 'Prépa TVA trimestrielle', st_data['ds'], st_data['ts']).get_json()['active']['id']
    _avancer(horloge, 30)
    membre_client.post('/api/suivi-temps/heartbeat', json={'inactif': False})
    _avancer(horloge, 20)

    try:
        r = membre_client.post(f"/terminer_tache/{st_data['ts']}")
        assert r.status_code == 302
        s = _session(flask_app, sid)
        assert s.statut == 'terminee'
        assert s.dernier_motif_pause == 'tache_terminee'
        assert s.duree_secondes == 50
        actif = membre_client.get('/api/suivi-temps/actif').get_json()
        assert actif['active'] is None
    finally:
        with flask_app.app_context():
            t = Tache.query.get(st_data['ts'])
            t.statut = 'a_faire'
            t.date_completion = None
            t.date_prise_en_charge = None
            db.session.commit()


def test_entrees_visibilite_et_suppression(flask_app, st_data, membre_client, admin_client, horloge):
    from app.models import User

    # Session du membre (30 min, heartbeats réguliers sous le seuil d'orphelin)
    _demarrer(membre_client, 'Travail membre', st_data['ds'])
    for _ in range(6):
        _avancer(horloge, 300)
        membre_client.post('/api/suivi-temps/heartbeat', json={'inactif': False})
    membre_client.post('/api/suivi-temps/terminer', json={})

    # Session d'un autre membre (1 h)
    autre = _login_autre(flask_app)
    _avancer(horloge, 60)
    _demarrer(autre, 'Travail autre', st_data['da'])
    for _ in range(12):
        _avancer(horloge, 300)
        autre.post('/api/suivi-temps/heartbeat', json={'inactif': False})
    autre.post('/api/suivi-temps/terminer', json={})

    # Membre : ne voit que sa propre entrée.
    data = membre_client.get('/api/suivi-temps/entrees?debut=2026-06-15&fin=2026-06-15').get_json()
    assert data['ok'] is True
    assert len(data['entrees']) == 1
    assert data['entrees'][0]['libelle'] == 'Travail membre'
    assert data['totaux']['actif_secondes'] == 1800
    assert data['totaux']['nb_sessions'] == 1

    # Admin : voit tout, et peut filtrer par membre.
    data_admin = admin_client.get('/api/suivi-temps/entrees?debut=2026-06-15&fin=2026-06-15').get_json()
    assert len(data_admin['entrees']) == 2
    assert data_admin['totaux']['actif_secondes'] == 1800 + 3600

    with flask_app.app_context():
        membre_id = User.query.filter_by(email='membre@test.local').first().id
        autre_id = User.query.filter_by(email='autre@test.local').first().id
    filtre = admin_client.get(f'/api/suivi-temps/entrees?debut=2026-06-15&fin=2026-06-15&membre={membre_id}').get_json()
    assert len(filtre['entrees']) == 1
    assert filtre['entrees'][0]['libelle'] == 'Travail membre'

    # Membre : un filtre sur un autre membre ne révèle rien.
    espion = membre_client.get(f'/api/suivi-temps/entrees?debut=2026-06-15&fin=2026-06-15&membre={autre_id}').get_json()
    assert espion['entrees'] == []

    # Suppression : interdite sur l'entrée d'autrui, autorisée sur la sienne.
    entree_autre = data_admin['entrees'][0]
    entree_membre = data['entrees'][0]
    if entree_autre['libelle'] != 'Travail autre':
        entree_autre = data_admin['entrees'][1]
    r = membre_client.delete(f"/api/suivi-temps/{entree_autre['id']}")
    assert r.status_code == 403
    r = membre_client.delete(f"/api/suivi-temps/{entree_membre['id']}")
    assert r.status_code == 200
    assert r.get_json()['ok'] is True
    data_apres = admin_client.get('/api/suivi-temps/entrees?debut=2026-06-15&fin=2026-06-15').get_json()
    assert len(data_apres['entrees']) == 1


def test_seuil_inactivite_personnalise(flask_app, st_data, membre_client):
    from app import db
    from app.models import User
    r = membre_client.post('/api/suivi-temps/seuil', json={'minutes': 12})
    assert r.status_code == 200
    assert r.get_json()['seuil_minutes'] == 12
    with flask_app.app_context():
        u = User.query.filter_by(email='membre@test.local').first()
        assert u.seuil_inactivite_min == 12
    # Bornage.
    assert membre_client.post('/api/suivi-temps/seuil', json={'minutes': 999}).get_json()['seuil_minutes'] == 120
    assert membre_client.post('/api/suivi-temps/seuil', json={'minutes': 0}).get_json()['seuil_minutes'] == 1
    assert membre_client.post('/api/suivi-temps/seuil', json={'minutes': 'abc'}).status_code == 400
    actif = membre_client.get('/api/suivi-temps/actif').get_json()
    assert actif['seuil_minutes'] == 1
    # Restaure la valeur par défaut pour les autres tests.
    with flask_app.app_context():
        u = User.query.filter_by(email='membre@test.local').first()
        u.seuil_inactivite_min = 5
        db.session.commit()


def test_session_orpheline_cloturee_et_demarrage_libere(flask_app, st_data, membre_client, horloge):
    sid = _demarrer(membre_client, 'Tâche abandonnée', st_data['ds']).get_json()['active']['id']
    _avancer(horloge, 20 * 60)
    # GET actif : la session sans heartbeat est clôturée au dernier heartbeat.
    actif = membre_client.get('/api/suivi-temps/actif').get_json()
    assert actif['active'] is None
    s = _session(flask_app, sid)
    assert s.statut == 'terminee'
    assert s.fin == s.derniere_activite

    # Un nouveau démarrage est possible immédiatement.
    r = _demarrer(membre_client, 'Nouvelle tâche', st_data['ds'])
    assert r.status_code == 200
    assert r.get_json()['active']['libelle'] == 'Nouvelle tâche'


def test_demarrer_pas_specifique_et_sous_categories(flask_app, st_data, membre_client, horloge):
    from app.models import SuiviSousCategorie, User

    # Le mode « Pas spécifique » exige le drapeau explicite (sans quoi le dossier reste obligatoire).
    r = membre_client.post('/api/suivi-temps/demarrer', json={
        'libelle': 'Formation TVA', 'sous_categorie': 'Formation',
    })
    assert r.status_code == 400

    r = membre_client.post('/api/suivi-temps/demarrer', json={
        'libelle': 'Formation TVA', 'sans_dossier': True, 'sous_categorie': 'Formation',
    })
    assert r.status_code == 200
    active = r.get_json()['active']
    assert active['sans_dossier'] is True
    assert active['dossier_id'] is None
    assert active['dossier_numero'] is None
    assert active['sous_categorie'] == 'Formation'

    with flask_app.app_context():
        u = User.query.filter_by(email='membre@test.local').first()
        scs = SuiviSousCategorie.query.filter_by(user_id=u.id).all()
        assert [s.nom for s in scs] == ['Formation']

    actif = membre_client.get('/api/suivi-temps/actif').get_json()
    assert [s['nom'] for s in actif['sous_categories']] == ['Formation']

    _avancer(horloge, 90)
    r = membre_client.post('/api/suivi-temps/terminer', json={}).get_json()
    assert r['entry']['sous_categorie'] == 'Formation'
    assert r['entry']['sans_dossier'] is True

    data = membre_client.get('/api/suivi-temps/entrees?debut=2026-06-15&fin=2026-06-15&sans_dossier=1').get_json()
    assert len(data['entrees']) == 1
    assert data['entrees'][0]['libelle'] == 'Formation TVA'
    assert data['entrees'][0]['sous_categorie'] == 'Formation'

    data_sc = membre_client.get('/api/suivi-temps/entrees?debut=2026-06-15&fin=2026-06-15&sous_categorie=formation').get_json()
    assert len(data_sc['entrees']) == 1
    data_autre = membre_client.get('/api/suivi-temps/entrees?debut=2026-06-15&fin=2026-06-15&sous_categorie=Autre').get_json()
    assert data_autre['entrees'] == []


def test_sous_categories_crud_et_isolation(flask_app, st_data, membre_client, admin_client):
    r = membre_client.post('/api/suivi-temps/sous-categories', json={'nom': 'Formation'})
    assert r.status_code == 200
    data = r.get_json()
    assert data['sous_categorie']['nom'] == 'Formation'

    # Doublon insensible à la casse : renvoie l'entrée existante.
    r2 = membre_client.post('/api/suivi-temps/sous-categories', json={'nom': 'formation'})
    assert r2.get_json()['sous_categorie']['id'] == data['sous_categorie']['id']

    # Plusieurs sous-catégories personnelles par utilisateur.
    r3 = membre_client.post('/api/suivi-temps/sous-categories', json={'nom': 'Réunion interne'})
    assert [s['nom'] for s in r3.get_json()['sous_categories']] == ['Formation', 'Réunion interne']
    assert membre_client.post('/api/suivi-temps/sous-categories', json={'nom': '  '}).status_code == 400

    sc_id = data['sous_categorie']['id']

    # Un autre membre ne voit pas la liste et ne peut pas supprimer la sous-catégorie.
    autre = _login_autre(flask_app)
    assert autre.get('/api/suivi-temps/sous-categories').get_json()['sous_categories'] == []
    assert autre.delete(f'/api/suivi-temps/sous-categories/{sc_id}').status_code == 403

    # L'admin retrouve « Pas spécifique » et les sous-catégories dans les filtres de la page.
    html = admin_client.get('/suivi-temps').get_data(as_text=True)
    assert 'Pas spécifique' in html
    assert 'Formation' in html

    r = membre_client.delete(f'/api/suivi-temps/sous-categories/{sc_id}')
    assert r.status_code == 200
    assert [s['nom'] for s in r.get_json()['sous_categories']] == ['Réunion interne']


def test_demarrer_cree_une_nouvelle_tache(flask_app, st_data, membre_client, horloge):
    from app import db
    from app.models import Tache
    from datetime import date

    r = membre_client.post('/api/suivi-temps/demarrer', json={
        'libelle': 'Contrôle liasse',
        'dossier_id': st_data['ds'],
        'nouvelle_tache': 'Contrôle liasse fiscale',
    })
    assert r.status_code == 200
    active = r.get_json()['active']
    assert active['tache_id'] is not None
    assert active['tache_titre'] == 'Contrôle liasse fiscale'
    tid = active['tache_id']
    try:
        with flask_app.app_context():
            t = db.session.get(Tache, tid)
            assert t is not None
            assert t.dossier_id == st_data['ds']
            assert t.assigne_a == st_data['membre_id']
            assert t.cree_par == st_data['membre_id']
            assert t.statut == 'a_faire'
            assert t.date_echeance == date.today()
        taches = membre_client.get(f"/api/suivi-temps/taches?dossier_id={st_data['ds']}").get_json()['taches']
        assert any(x['id'] == tid and x['titre'] == 'Contrôle liasse fiscale' for x in taches)
    finally:
        membre_client.post('/api/suivi-temps/terminer', json={})
        with flask_app.app_context():
            t = db.session.get(Tache, tid)
            if t:
                db.session.delete(t)
                db.session.commit()
