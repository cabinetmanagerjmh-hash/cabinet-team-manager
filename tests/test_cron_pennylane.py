"""/cron/pennylane : ping externe protégé par token (maintien de session + synchros)."""
import pytest


@pytest.fixture()
def cron_token(monkeypatch):
    monkeypatch.setenv('CRON_TOKEN', 'jeton-test-cron')
    return 'jeton-test-cron'


def test_refuse_sans_token(client, cron_token):
    r = client.post('/cron/pennylane')
    assert r.status_code == 403
    assert r.get_json()['ok'] is False


def test_refuse_mauvais_token(client, cron_token):
    r = client.post('/cron/pennylane', headers={'X-Cron-Token': 'faux'})
    assert r.status_code == 403


def test_refuse_si_cron_token_absent(client, monkeypatch):
    monkeypatch.delenv('CRON_TOKEN', raising=False)
    r = client.post('/cron/pennylane', headers={'X-Cron-Token': 'nimporte'})
    assert r.status_code == 403


def test_ping_complet(client, monkeypatch, cron_token):
    """Session OK + synchros dues : les trois étapes sont déclenchées."""
    from app.integrations import pennylane as pl
    from app.integrations import pennylane_web, pl_sync_job

    appels = []

    def _keepalive():
        appels.append('keepalive')
        return {'ok': True, 'statut': 'ok'}

    monkeypatch.setattr(pennylane_web, 'keepalive_session_web', _keepalive)
    monkeypatch.setattr(pl, 'allchk_status', lambda: {})
    monkeypatch.setattr(pl, 'allchk_running', lambda etat=None: False)
    monkeypatch.setattr(pl, 'check_all_dossiers_async',
                        lambda: appels.append('docs') or {'launched': True})
    monkeypatch.setattr(pennylane_web, 'get_last_sync', lambda: {})
    monkeypatch.setattr(pl_sync_job, 'start',
                        lambda: appels.append('tva') or {'en_cours': True})

    r = client.post('/cron/pennylane', headers={'X-Cron-Token': cron_token})
    assert r.status_code == 200
    data = r.get_json()
    assert data['ok'] is True
    assert data['session']['statut'] == 'ok'
    assert data['nouveaux_docs']['launched'] is True
    assert data['tva']['en_cours'] is True
    assert appels == ['keepalive', 'docs', 'tva']


def test_session_expiree_suspend_les_synchros(client, monkeypatch, cron_token):
    from app.integrations import pennylane as pl
    from app.integrations import pennylane_web, pl_sync_job

    appels = []
    monkeypatch.setattr(pennylane_web, 'keepalive_session_web',
                        lambda: {'ok': False, 'statut': 'expiree'})
    monkeypatch.setattr(pl, 'check_all_dossiers_async',
                        lambda: appels.append('docs') or {'launched': True})
    monkeypatch.setattr(pl_sync_job, 'start',
                        lambda: appels.append('tva') or {'en_cours': True})

    r = client.post('/cron/pennylane', headers={'X-Cron-Token': cron_token})
    assert r.status_code == 200
    assert r.get_json()['session']['statut'] == 'expiree'
    assert appels == []


def test_synchros_recentes_ignorees(client, monkeypatch, cron_token):
    """Détection faite il y a 10 min et TVA récente : aucun relancement."""
    from datetime import datetime, timezone
    from app.integrations import pennylane as pl
    from app.integrations import pennylane_web, pl_sync_job

    appels = []
    recent_iso = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
    recent_tva = datetime.utcnow().strftime('%d/%m/%Y %H:%M')
    monkeypatch.setattr(pennylane_web, 'keepalive_session_web',
                        lambda: {'ok': True, 'statut': 'ok'})
    monkeypatch.setattr(pl, 'allchk_status', lambda: {'quand': recent_iso})
    monkeypatch.setattr(pl, 'allchk_running', lambda etat=None: False)
    monkeypatch.setattr(pl, 'check_all_dossiers_async',
                        lambda: appels.append('docs') or {'launched': True})
    monkeypatch.setattr(pennylane_web, 'get_last_sync', lambda: {'quand': recent_tva})
    monkeypatch.setattr(pl_sync_job, 'start',
                        lambda: appels.append('tva') or {'en_cours': True})

    r = client.post('/cron/pennylane', headers={'X-Cron-Token': cron_token})
    assert r.status_code == 200
    assert r.get_json()['nouveaux_docs']['launched'] is False
    assert appels == []