"""Filtre par dates de la page Notifications : jours calendaires de Paris."""
from datetime import datetime


def _notif(flask_app, message, quand):
    from app import db
    from app.models import Notification, User
    with flask_app.app_context():
        admin = User.query.filter_by(email='admin@test.local').first()
        db.session.add(Notification(user_id=admin.id, message=message,
                                    type_notification='systeme', date_envoi=quand))
        db.session.commit()


def test_filtre_par_jour_de_paris(flask_app, seed, admin_client):
    # 23:30 UTC le 23/11 = 00:30 heure de Paris le 24/11.
    _notif(flask_app, 'fin-de-soiree', datetime(2026, 11, 23, 23, 30))
    _notif(flask_app, 'matinee', datetime(2026, 11, 22, 10, 0))

    data = admin_client.get('/api/notifications?du=2026-11-24&au=2026-11-24').get_json()
    assert data['du'] == '2026-11-24' and data['au'] == '2026-11-24'
    messages = [n['message'] for n in data['notifications']]
    assert messages == ['fin-de-soiree']
    assert data['notifications'][0]['date'] == '24/11/2026 00:30'

    data = admin_client.get('/api/notifications?du=2026-11-22&au=2026-11-22').get_json()
    assert [n['message'] for n in data['notifications']] == ['matinee']


def test_date_invalide_ignoree(flask_app, seed, admin_client):
    data = admin_client.get('/api/notifications?du=pas-une-date').get_json()
    assert data['ok'] is True
    assert data['du'] is None