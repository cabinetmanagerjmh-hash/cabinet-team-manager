"""Préférences d'e-mails par compte : admins exclus du flux quotidien par défaut,
réglage personnel exposé via /api/mes-prefs-notifications."""
import pytest


def _user(flask_app, email):
    from app.models import User
    return User.query.filter_by(email=email).first()


def test_defaut_par_role(flask_app, seed):
    """admin = pas d'email du flux quotidien ; manager/membre = tout activé."""
    with flask_app.app_context():
        admin = _user(flask_app, 'admin@test.local')
        membre = _user(flask_app, 'membre@test.local')
        assert admin.mail_actif('pennylane') is False
        assert admin.mail_actif('taches') is False
        assert membre.mail_actif('pennylane') is True
        assert membre.mail_actif('taches') is True


def test_definir_pref_prime_sur_le_defaut(flask_app, seed):
    from app import db
    with flask_app.app_context():
        admin = _user(flask_app, 'admin@test.local')
        admin.definir_pref_mail('pennylane', True)
        db.session.commit()
        try:
            assert admin.mail_actif('pennylane') is True
            # L'autre catégorie garde son défaut de rôle.
            assert admin.mail_actif('taches') is False
            admin.definir_pref_mail('pennylane', False)
            db.session.commit()
            assert admin.mail_actif('pennylane') is False
        finally:
            admin.definir_pref_mail('pennylane', False)
            db.session.commit()


def test_api_get_post_persiste(membre_client, flask_app):
    r = membre_client.get('/api/mes-prefs-notifications')
    assert r.status_code == 200
    assert r.get_json()['prefs'] == {'pennylane': True, 'taches': True}

    r = membre_client.post('/api/mes-prefs-notifications',
                           json={'categorie': 'taches', 'actif': False})
    assert r.status_code == 200
    assert r.get_json()['prefs']['taches'] is False

    with flask_app.app_context():
        assert _user(flask_app, 'membre@test.local').mail_actif('taches') is False
        # Remise à l'état d'origine pour ne pas polluer les autres tests.
        from app import db
        u = _user(flask_app, 'membre@test.local')
        u.definir_pref_mail('taches', True)
        db.session.commit()


def test_api_categorie_inconnue(membre_client):
    r = membre_client.post('/api/mes-prefs-notifications',
                           json={'categorie': 'autre', 'actif': True})
    assert r.status_code == 400


def test_api_valeur_non_booleenne(membre_client):
    r = membre_client.post('/api/mes-prefs-notifications',
                           json={'categorie': 'taches', 'actif': 'oui'})
    assert r.status_code == 400


def test_envoi_tache_email_respecte_la_pref(flask_app, seed, monkeypatch):
    """Un destinataire qui a coupé les mails de tâches n'est jamais appelé."""
    from app.integrations import brevo
    from app.models import Tache

    appels = []
    monkeypatch.setattr(brevo, 'send_email_via_brevo_api',
                        lambda **kw: appels.append(kw) or True)
    with flask_app.app_context():
        from app import db
        membre = _user(flask_app, 'membre@test.local')
        t = Tache.query.get(seed['t1'])
        assert brevo.send_task_assigned_email_brevo(t, membre.id) is True
        assert len(appels) == 1
        membre.definir_pref_mail('taches', False)
        db.session.commit()
        try:
            assert brevo.send_task_assigned_email_brevo(t, membre.id) is False
            assert len(appels) == 1
        finally:
            membre.definir_pref_mail('taches', True)
            db.session.commit()


def test_alerter_session_reservee_au_developpeur(flask_app, seed, monkeypatch):
    """Les alertes de panne ne vont qu'aux adresses du développeur, jamais aux admins."""
    from app.integrations import pennylane_web as pw
    from app.integrations import brevo

    dests = []
    monkeypatch.setattr(brevo, 'send_email_via_brevo_api',
                        lambda to_email, subject, body: dests.append(to_email) or True)
    pw._last_alert['msg'] = None
    pw._last_alert['ts'] = 0
    with flask_app.app_context():
        from app import db
        admin = _user(flask_app, 'admin@test.local')
        admin.definir_pref_mail('pennylane', True)   # même activé, il ne reçoit pas
        db.session.commit()
        try:
            pw._alerter_session('LETO: Session expirée (test)')
            assert dests == list(pw.ALERTES_DEV_EMAILS)
            assert 'admin@test.local' not in dests
        finally:
            admin.definir_pref_mail('pennylane', False)
            db.session.commit()
            pw._last_alert['msg'] = None
            pw._last_alert['ts'] = 0


def test_digest_pennylane_ignore_destinataire_desactive(flask_app, seed, monkeypatch):
    """Le récapitulatif Pennylane n'est pas envoyé à un compte ayant coupé l'option."""
    from app.integrations import pennylane as pl
    from app.integrations import brevo
    from app.models import PennylaneItem

    envois = []
    monkeypatch.setattr(brevo, 'send_pennylane_digest_email_brevo',
                        lambda user, par_dossier, creneau: envois.append(user.email) or True)
    with flask_app.app_context():
        from app import db
        admin = _user(flask_app, 'admin@test.local')
        # Dossier dont l'unique destinataire est l'admin (pas de collaborateur).
        pl_dossier_id = _creer_dossier_admin(flask_app, admin.id)
        db.session.add(PennylaneItem(dossier_id=pl_dossier_id, item_type='facture_vente',
                                     item_id='TEST-PREF-1', reference='F-1',
                                     statut='a_traiter', digest_envoye=False))
        db.session.commit()
        try:
            res = pl.envoyer_digest_pennylane(force=True)
            assert res['ok'] is True
            assert 'admin@test.local' not in envois
        finally:
            PennylaneItem.query.filter_by(item_id='TEST-PREF-1').delete()
            db.session.commit()


def _creer_dossier_admin(flask_app, admin_id):
    """Crée une équipe dirigée par l'admin + un dossier rattaché. Rend l'id du dossier."""
    from app import db
    from app.models import Dossier, Equipe
    eq = Equipe(nom='TEST-PREF-EQ', manager_id=admin_id)
    db.session.add(eq)
    db.session.flush()
    d = Dossier(numero_dossier='D-TEST-PREF-001', intitule='Dossier Pref', equipe_id=eq.id)
    db.session.add(d)
    db.session.commit()
    return d.id
