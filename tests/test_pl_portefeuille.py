"""Sonde Portefeuille Pennylane : extraction cURL et résumé de réponse."""
import json
from types import SimpleNamespace

import pytest

from app.integrations import pl_portefeuille as pp


def test_extrait_url_et_methode_curl():
    curl = ("curl 'https://app.pennylane.com/firm/76917/customers?page=2' "
            "-H 'accept: application/json' -X POST")
    r = pp.extraire_requete(curl)
    assert r['url'] == 'https://app.pennylane.com/firm/76917/customers?page=2'
    assert r['methode'] == 'POST'


def test_get_par_defaut_et_url_nue():
    r = pp.extraire_requete('https://app.pennylane.com/firm/76917/customers')
    assert r['methode'] == 'GET'


def test_aucune_url():
    assert pp.extraire_requete('bonjour') is None
    assert pp.extraire_requete('') is None


def test_jetons_masques_dans_url():
    u = pp._sans_secret('https://x.y/a?page=1&access_token=secret&q=abc')
    assert 'secret' not in u
    assert 'page=1' in u and 'q=abc' in u


def test_resume_liste_sous_cle():
    data = {'companies': [{'id': 1, 'name': 'Alpha', 'collaborator': {'name': 'Zoe'}},
                          {'id': 2, 'name': 'Beta', 'collaborator': None}],
            'pagination': {'page': 1, 'total': 2}}
    r = pp._resumer_json(data)
    assert r['chemin_liste'] == 'companies'
    assert r['nb_items'] == 2
    assert r['exemples'][0]['name'] == 'Alpha'
    assert r['exemples'][0]['collaborator'] == '{name}'
    assert r['pagination']['page'] == 1


def test_resume_racine_liste():
    r = pp._resumer_json([{'a': 1}, {'a': 2}, {'a': 3}, {'a': 4}])
    assert r['chemin_liste'] == '(racine)'
    assert r['nb_items'] == 4
    assert len(r['exemples']) == 3


@pytest.fixture()
def pw(monkeypatch):
    from app.integrations import pennylane_web
    monkeypatch.setattr(pennylane_web, '_pl_session_loaded', True)
    return pennylane_web


def test_analyse_refuse_sans_session(pw, monkeypatch):
    monkeypatch.setattr(pw, '_pl_session_cookies', '')
    r = pp.analyser("curl 'https://app.pennylane.com/firm/76917/customers'")
    assert r['ok'] is False
    assert 'session' in r['message'].lower()


def test_analyse_json_reussi(pw, monkeypatch):
    monkeypatch.setattr(pw, '_pl_session_cookies', '_jeancaisse_session=x; my_csrf_token=y')
    payload = {'data': [{'name': 'Alpha', 'collaborator': 'Zoe'}]}
    brut = json.dumps(payload).encode()

    def faux_get(url, **kw):
        assert kw['cookies']['_jeancaisse_session'] == 'x'
        return SimpleNamespace(status_code=200,
                               headers={'content-type': 'application/json; charset=utf-8'},
                               content=brut, text=brut.decode(),
                               json=lambda: payload)

    monkeypatch.setattr(pp.requests, 'get', faux_get)
    r = pp.analyser("curl 'https://app.pennylane.com/firm/76917/customers?x=1'")
    assert r['ok'] and r['statut'] == 200
    assert r['chemin_liste'] == 'data' and r['nb_items'] == 1
    assert r['exemples'][0]['collaborator'] == 'Zoe'


def test_analyse_coquille_html(pw, monkeypatch):
    monkeypatch.setattr(pw, '_pl_session_cookies', 'my_csrf_token=y')
    html = b'<html><head><title>Pennylane</title></head></html>'

    monkeypatch.setattr(pp.requests, 'get', lambda url, **kw: SimpleNamespace(
        status_code=200, headers={'content-type': 'text/html'}, content=html,
        text=html.decode(), json=lambda: None))
    r = pp.analyser("curl 'https://app.pennylane.com/firm/76917'")
    assert r['ok'] is True
    assert r['titre'] == 'Pennylane'
    assert 'coquille' in r['message'].lower()


def test_analyse_404_signale_mauvais_appel(pw, monkeypatch):
    monkeypatch.setattr(pw, '_pl_session_cookies', 'my_csrf_token=y')
    monkeypatch.setattr(pp.requests, 'get', lambda url, **kw: SimpleNamespace(
        status_code=404, headers={'content-type': 'application/json'},
        content=b'{"error":"nf"}', text='{"error":"nf"}', json=lambda: {'error': 'nf'}))
    r = pp.analyser("curl 'https://app.pennylane.com/firm/1/customers'")
    assert 'introuvable' in r['message']


def test_decoupe_plusieurs_curl():
    dump = ("curl 'https://app.pennylane.com/static/a.js' \\\n  -H 'accept: */*'\n"
            "curl 'https://app.pennylane.com/portfolio/crm/companies/entry?page=1' \\\n"
            "  -H 'accept: application/json'\n")
    blocs = pp._decouper(dump)
    assert len(blocs) == 2


def test_candidats_ignore_assets_et_classe_le_portefeuille():
    dump = ("curl 'https://assets.pennylane.com/assets/app.js' -H 'accept: */*'\n"
            "curl 'https://app.pennylane.com/crm/firm_groups/1/flow' -H 'accept: text/html'\n"
            "curl 'https://app.pennylane.com/portfolio/crm/companies/entry?page=1' "
            "-H 'accept: application/json'\n"
            "curl 'https://app.pennylane.com/users/me' -H 'accept: application/json'\n")
    c = pp._candidats(dump)
    assert c[0]['url'].startswith('https://app.pennylane.com/portfolio/crm/companies/entry')
    assert all('assets.' not in x['url'] for x in c)
    assert all(x['url'] != 'https://app.pennylane.com/crm/firm_groups/1/flow' for x in c)


def test_analyse_dump_utilise_session_du_collage(pw, monkeypatch):
    """Le dump contient les cookies (-b) : la sonde les utilise sans toucher
    à la session enregistrée."""
    monkeypatch.setattr(pw, '_pl_session_cookies', '')
    dump = ("curl 'https://app.pennylane.com/assets/x.js' -H 'accept: */*'\n"
            "curl 'https://app.pennylane.com/portfolio/crm/companies/entry?page=1' \\\n"
            "  -b '_jeancaisse_session=abc; my_csrf_token=def' \\\n"
            "  -H 'accept: application/json'\n")
    payload = {'companies': [{'name': 'A'}, {'name': 'B'}]}
    brut = json.dumps(payload).encode()

    def faux_get(url, **kw):
        assert url.endswith('/portfolio/crm/companies/entry?page=1')
        assert kw['cookies']['_jeancaisse_session'] == 'abc'
        return SimpleNamespace(status_code=200,
                               headers={'content-type': 'application/json'},
                               content=brut, text=brut.decode(),
                               json=lambda: payload)

    monkeypatch.setattr(pp.requests, 'get', faux_get)
    r = pp.analyser(dump)
    assert r['ok'] and r['nb_items'] == 2
    assert r['session_du_collage'] is True
    assert r['appels_du_collage'] == 2
    assert pw._pl_session_cookies == ''  # rien persisté


def test_normaliser_societe_mapping():
    c = {'id': 42, 'display_name': 'ALPHA SAS', 'client_code': 'ABC',
         'siren': '123 456 789', 'legal_form': 'fr_sasu',
         'vat_regime': 'standard', 'vat_frequency': 'quarterly',
         'accountant': {'email': 'zoe@cabinet-jmh.com', 'full_name': 'Zoe Martin'}}
    s = pp.normaliser_societe(c)
    assert s['pl_id'] == 42 and s['numero_propose'] == 'ABC'
    assert s['siren'] == '123456789'
    assert (s['regime_tva'], s['frequence_tva']) == ('trimestriel', 'trimestrielle')
    assert s['forme_juridique'] == 'SASU'
    assert s['collab_pl']['role'] == 'comptable'
    assert s['collab_pl']['email'] == 'zoe@cabinet-jmh.com'


def test_normaliser_societe_uuid_et_exonere():
    c = {'id': 7, 'name': 'SCI TEST', 'client_code': '019e8368-379d-7333-8fbd-b1c8855747b1',
         'siren': None, 'legal_form': 'fr_sci',
         'vat_regime': 'not_subject_to_vat', 'vat_frequency': 'monthly',
         'accounting_manager': {'email': 'm@x.fr', 'full_name': 'M X'}}
    s = pp.normaliser_societe(c)
    assert s['numero_propose'] == ''
    assert (s['regime_tva'], s['frequence_tva']) == ('exonere', None)
    assert s['forme_juridique'] == 'SCI' and s['regime_fiscale'] == 'IRPP'
    assert s['collab_pl']['role'] == 'manager'


def test_normaliser_societe_sans_collaborateur():
    s = pp.normaliser_societe({'id': 1, 'name': 'X', 'client_code': 'X1'})
    assert s['collab_pl'] is None and s['siren'] is None


def test_avec_page_garde_les_filtres():
    u = pp._avec_page('https://app.pennylane.com/portfolio/crm/companies/entry?page=1&per_page=50&filter=a', 4)
    assert 'page=4' in u and 'per_page=50' in u and 'filter=a' in u


def test_recuperer_portefeuille_pagine(pw, monkeypatch):
    monkeypatch.setattr(pw, '_pl_session_cookies', 'my_csrf_token=y')
    pages = {
        '2': {'companies': [{'id': 3, 'name': 'C'}, {'id': 1, 'name': 'A'}],
              'pagination': {'pages': 2}},
    }
    # page 1 (premier appel) et page 2 (pagination)
    rep1 = {'companies': [{'id': 1, 'name': 'A'}, {'id': 2, 'name': 'B'}],
            'pagination': {'pages': 2}}

    def faux_get(url, **kw):
        body = pages['2'] if 'page=2' in url else rep1
        brut = json.dumps(body).encode()
        return SimpleNamespace(status_code=200,
                               headers={'content-type': 'application/json'},
                               content=brut, text=brut.decode(), json=lambda: body)

    monkeypatch.setattr(pp.requests, 'get', faux_get)
    r = pp.recuperer_portefeuille(
        "curl 'https://app.pennylane.com/portfolio/crm/companies/entry?page=1' -H 'accept: application/json'")
    assert r['ok'] and r['pages'] == 2
    assert [x['id'] for x in r['societes']] == [1, 2, 3]  # doublon de page 2 ignoré


def test_analyse_session_expiree(pw, monkeypatch):
    monkeypatch.setattr(pw, '_pl_session_cookies', 'my_csrf_token=y')
    monkeypatch.setattr(pp.requests, 'get', lambda url, **kw: SimpleNamespace(
        status_code=401, headers={'content-type': 'application/json'},
        content=b'{}', text='{}', json=lambda: {}))
    r = pp.analyser("curl 'https://app.pennylane.com/firm/76917/customers'")
    assert 'refuse' in r['message'].lower()


def _effacer_portefeuille(flask_app):
    from app import db
    from app.models import AppSetting
    with flask_app.app_context():
        AppSetting.query.filter_by(cle='PENNYLANE_PORTEFEUILLE').delete()
        db.session.commit()


def test_portefeuille_enregistre_puis_recharge(admin_client, flask_app):
    from app.routes_pennylane import _sauver_portefeuille

    _effacer_portefeuille(flask_app)
    lignes = [
        {'pl_id': 101, 'nom': 'ALPHA SAS', 'client_code': 'ALPHA',
         'numero_propose': 'ALPHA', 'siren': '123456789', 'regime_tva': 'mensuel',
         'frequence_tva': 'mensuelle', 'regime_fiscale': 'IS',
         'forme_juridique': 'SAS',
         'collab_pl': {'role': 'comptable', 'email': 'membre@test.local',
                       'nom': 'Marie Dupont'}},
        {'pl_id': 102, 'nom': 'BETA', 'client_code': '', 'numero_propose': '',
         'siren': None, 'regime_tva': '', 'frequence_tva': None,
         'regime_fiscale': 'IS', 'forme_juridique': '', 'collab_pl': None},
    ]
    with flask_app.app_context():
        obj = _sauver_portefeuille(lignes, {'pages': 1, 'origine': 'collage',
                                            'erreurs': []})
    assert obj and obj['total'] == 2

    d = admin_client.get('/pennylane/portefeuille/etat').get_json()
    assert d['ok'] and d['enregistre'] is True and d['total'] == 2

    d = admin_client.post('/pennylane/portefeuille/apercu', json={}).get_json()
    assert d['ok'] and d['total'] == 2
    s0, s1 = d['societes']
    assert s0['numero_propose'] == 'ALPHA'
    assert s0['collab_id'] and s0['collab_jmh']
    assert s1['numero_manquant'] is True
    assert d['snapshot']['quand']
    _effacer_portefeuille(flask_app)


def test_apercu_sans_portefeuille_enregistre(admin_client, flask_app):
    _effacer_portefeuille(flask_app)
    d = admin_client.post('/pennylane/portefeuille/apercu', json={}).get_json()
    assert d['ok'] is False
    assert 'Aucun portefeuille' in d['message']


def _ligne(pl_id, nom, **kw):
    base = {'pl_id': pl_id, 'nom': nom, 'client_code': '', 'numero_propose': '',
            'siren': None, 'regime_tva': '', 'frequence_tva': None,
            'regime_fiscale': 'IS', 'forme_juridique': '', 'collab_pl': None}
    base.update(kw)
    return base


def test_fusionner_societes_par_id_siren_et_nom():
    firm = [
        _ligne(1, 'ALPHA SAS', client_code='A1', numero_propose='ALPHA SAS',
               siren='111222333'),
        _ligne(2, 'BETA SARL', numero_propose='BETA SARL'),
    ]
    web = [
        _ligne(1, 'ALPHA SAS', client_code='A1', numero_propose='A1',
               siren='111222333', regime_tva='mensuel', frequence_tva='mensuelle',
               forme_juridique='SAS',
               collab_pl={'role': 'comptable', 'email': 'membre@test.local',
                          'nom': 'Marie Dupont'}),
        _ligne(77, 'BETA SARL', numero_propose='B2', siren='999888777',
               regime_tva='trimestriel', frequence_tva='trimestrielle'),
        _ligne(3, 'GAMMA', numero_propose='G3'),
    ]
    fusion, ajoutes = pp.fusionner_societes(firm, web, ecraser=True)
    assert ajoutes == 1 and len(fusion) == 3
    par_nom = {l['nom']: l for l in fusion}
    assert par_nom['ALPHA SAS']['numero_propose'] == 'A1'
    assert par_nom['ALPHA SAS']['regime_tva'] == 'mensuel'
    assert par_nom['ALPHA SAS']['forme_juridique'] == 'SAS'
    assert par_nom['ALPHA SAS']['collab_pl']['email'] == 'membre@test.local'
    # BETA rapprochée par nom (ids différents), donc enrichie sans doublon
    assert par_nom['BETA SARL']['regime_tva'] == 'trimestriel'
    assert par_nom['BETA SARL']['siren'] == '999888777'
    assert par_nom['GAMMA']['pl_id'] == 3


def test_fusionner_societes_firm_preserve_enrichissement_web():
    web = [_ligne(1, 'ALPHA SAS', client_code='A1', numero_propose='A1',
                  siren='111222333', regime_tva='mensuel', frequence_tva='mensuelle',
                  regime_fiscale='IRPP', forme_juridique='SCI',
                  collab_pl={'role': 'comptable', 'email': 'membre@test.local',
                             'nom': 'Marie Dupont'})]
    firm = [_ligne(1, 'ALPHA SAS', numero_propose='ALPHA SAS', siren='111222333',
                   regime_tva='', regime_fiscale='IS', forme_juridique=''),
            _ligne(2, 'DELTA', numero_propose='DELTA')]
    fusion, ajoutes = pp.fusionner_societes(web, firm, ecraser=False)
    assert ajoutes == 1 and len(fusion) == 2
    a = next(l for l in fusion if l['nom'] == 'ALPHA SAS')
    assert a['numero_propose'] == 'A1'
    assert a['regime_tva'] == 'mensuel'
    assert a['regime_fiscale'] == 'IRPP'
    assert a['forme_juridique'] == 'SCI'
    assert a['collab_pl']['email'] == 'membre@test.local'
    assert any(l['nom'] == 'DELTA' for l in fusion)