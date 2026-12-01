"""Résumé des notifications Pennylane : achats/ventes en tête, transactions, intervalle de dates."""
from app.integrations.pennylane import _resume_pennylane


def _item(type_, date_):
    return {'type': type_, 'reference': 'X', 'montant': 10.0, 'date': date_, 'api_statut': ''}


def _dossier(flask_app, numero, email):
    """Dossier + utilisateur dédiés (destinataire unique : manager = collaborateur)."""
    from app import db
    from app.models import Dossier, Equipe, User
    with flask_app.app_context():
        u = User.query.filter_by(email=email).first()
        if u is None:
            u = User(email=email, nom='Cap', prenom='Test', role='membre', actif=True)
            u.set_password('Test123!')
            db.session.add(u)
            db.session.flush()
        eq = Equipe(nom='Eq ' + numero, manager_id=u.id)
        db.session.add(eq)
        db.session.flush()
        d = Dossier(numero_dossier=numero, intitule='Pennylane',
                    collaborateur_id=u.id, equipe_id=eq.id)
        db.session.add(d)
        db.session.commit()
        return d.id, u.id


def _messages(flask_app, uid, prefixe):
    from app.models import Notification
    with flask_app.app_context():
        return [n.message for n in Notification.query.filter(
            Notification.user_id == uid,
            Notification.message.like(prefixe + '%')).order_by(Notification.id).all()]


def test_ventes_achats_prioritaires_avec_intervalle():
    resume = _resume_pennylane([
        _item('transaction', '2026-11-15'),
        _item('facture_vente', '2026-11-02T09:00:00'),
        _item('facture_vente', '2026-11-02'),
        _item('facture_achat', '2026-11-30'),
    ])
    assert resume.startswith('2 ventes, 1 achat à traiter')
    assert '1 transaction ajoutée' in resume
    assert resume.endswith('du 02/11/2026 au 30/11/2026')


def test_transactions_seules_avec_jour_unique():
    assert _resume_pennylane([_item('transaction', '2026-11-15')]) == \
        '1 transaction ajoutée · du 15/11/2026'


def test_sans_date_pas_d_intervalle():
    assert _resume_pennylane([_item('facture_achat', ''), _item('facture_achat', '')]) == \
        '2 achats à traiter'


def test_notification_creee_sans_emoji_avec_dates(flask_app, seed):
    from app.integrations.pennylane import _notifier_nouveaux_items

    did, uid = _dossier(flask_app, 'D-PL-NOTIF', 'cap1@test.local')
    with flask_app.app_context():
        from app.models import Dossier
        d = Dossier.query.get(did)
        _notifier_nouveaux_items(d, [
            _item('facture_vente', '2026-11-02'),
            _item('facture_achat', '2026-11-30'),
        ])
    assert _messages(flask_app, uid, 'Pennylane — D-PL-NOTIF') == [
        'Pennylane — D-PL-NOTIF : 1 vente, 1 achat à traiter · du 02/11/2026 au 30/11/2026']


def test_transactions_plafonnees_a_deux_notifs_par_jour(flask_app, seed):
    from app.integrations.pennylane import _notifier_nouveaux_items

    did, uid = _dossier(flask_app, 'D-PL-CAP', 'cap2@test.local')
    with flask_app.app_context():
        from app.models import Dossier
        d = Dossier.query.get(did)
        for jour in ('2026-11-10', '2026-11-11', '2026-11-12'):
            _notifier_nouveaux_items(d, [_item('transaction', jour)])
        assert len(_messages(flask_app, uid, 'Pennylane — D-PL-CAP')) == 2

        # Les achats/ventes passent toujours, même quota transactions épuisé.
        _notifier_nouveaux_items(d, [_item('facture_vente', '2026-11-13')])
        msgs = _messages(flask_app, uid, 'Pennylane — D-PL-CAP')
        assert len(msgs) == 3
        assert msgs[-1] == 'Pennylane — D-PL-CAP : 1 vente à traiter · du 13/11/2026'


def test_digest_priorise_ventes_achats_et_dates(monkeypatch):
    from types import SimpleNamespace
    from app.integrations import brevo

    capture = {}

    def faux_envoi(**kw):
        capture.update(kw)
        return True

    monkeypatch.setattr(brevo, 'send_email_via_brevo_api', faux_envoi)
    user = SimpleNamespace(email='x@y.z', prenom='Aziz', nom='Jlassi')
    dossier = SimpleNamespace(numero_dossier='D-DIG')
    items = [
        SimpleNamespace(item_type='facture_vente', reference='F1', montant=10.0, date_item='2026-11-02'),
        SimpleNamespace(item_type='facture_achat', reference='A1', montant=20.0, date_item='2026-11-30'),
    ]
    assert brevo.send_pennylane_digest_email_brevo(user, [(dossier, items)], '09h') is True
    html = capture['html_content']
    assert '1 vente, 1 achat à traiter' in html
    assert 'du 02/11/2026 au 30/11/2026' in html