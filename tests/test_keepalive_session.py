"""Maintien de session Pennylane : statuts et alerte uniquement à la transition."""
import pytest


@pytest.fixture()
def pw(monkeypatch):
    from app.integrations import pennylane_web
    monkeypatch.setattr(pennylane_web, '_pl_session_loaded', True)
    monkeypatch.setattr(pennylane_web, '_save_keepalive', lambda etat: None)
    return pennylane_web


def test_non_configuree_sans_cookies(pw, monkeypatch):
    monkeypatch.setattr(pw, '_pl_session_cookies', '')
    etat = pw.keepalive_session_web()
    assert etat['statut'] == 'non_configuree'


def test_ping_ok_quand_session_valide(pw, monkeypatch):
    monkeypatch.setattr(pw, '_pl_session_cookies', '_jeancaisse_session=x; my_csrf_token=y')
    monkeypatch.setattr(pw, '_compagnie_de_test', lambda: '123')
    monkeypatch.setattr(pw, 'fetch_vat_forms',
                        lambda *a, **k: {'ok': True, 'vat_returns': [], 'future_vat_returns': []})
    saved = {}
    monkeypatch.setattr(pw, '_save_keepalive', lambda etat: saved.update(etat))
    monkeypatch.setattr(pw, 'etat_keepalive', lambda: {})

    etat = pw.keepalive_session_web()
    assert etat['statut'] == 'ok'
    assert saved['statut'] == 'ok'


def test_422_dossier_ignore_reste_ok(pw, monkeypatch):
    """Un refus métier (422) prouve que la session fonctionne."""
    monkeypatch.setattr(pw, '_pl_session_cookies', '_jeancaisse_session=x')
    monkeypatch.setattr(pw, '_compagnie_de_test', lambda: '123')
    monkeypatch.setattr(pw, 'fetch_vat_forms',
                        lambda *a, **k: {'ok': False, 'dossier_ignore': True, 'message': 'HTTP 422'})
    monkeypatch.setattr(pw, 'etat_keepalive', lambda: {})
    assert pw.keepalive_session_web()['statut'] == 'ok'


def test_418_transitoire_ne_declenche_pas_expiree(pw, monkeypatch):
    monkeypatch.setattr(pw, '_pl_session_cookies', '_jeancaisse_session=x')
    monkeypatch.setattr(pw, '_compagnie_de_test', lambda: '123')
    monkeypatch.setattr(pw, 'fetch_vat_forms',
                        lambda *a, **k: {'ok': False, 'bloque': True,
                                         'message': 'Pennylane limite temporairement les appels (HTTP 418).'})
    monkeypatch.setattr(pw, 'etat_keepalive', lambda: {})
    assert pw.keepalive_session_web()['statut'] == 'limite'


def test_expiree_alerte_une_seule_fois(pw, monkeypatch):
    monkeypatch.setattr(pw, '_pl_session_cookies', '_jeancaisse_session=x')
    monkeypatch.setattr(pw, '_compagnie_de_test', lambda: '123')
    monkeypatch.setattr(pw, 'fetch_vat_forms',
                        lambda *a, **k: {'ok': False, 'message': 'Session expirée — recolle les cookies.'})
    alertes = []
    monkeypatch.setattr(pw, '_alerter_session', alertes.append)

    monkeypatch.setattr(pw, 'etat_keepalive', lambda: {'statut': 'ok'})
    assert pw.keepalive_session_web()['statut'] == 'expiree'
    assert len(alertes) == 1

    monkeypatch.setattr(pw, 'etat_keepalive', lambda: {'statut': 'expiree'})
    assert pw.keepalive_session_web()['statut'] == 'expiree'
    assert len(alertes) == 1