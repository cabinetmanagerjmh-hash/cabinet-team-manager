"""Livraison 2 : modèle cURL, injection du payload, extraction d'identifiant."""
import json
from types import SimpleNamespace

import pytest

from app.integrations import pl_onboarding as plo


PAYLOAD = {
    'nom': 'ACME',
    'raison_sociale': 'ACME SAS',
    'email': 'contact@acme.fr',
    'telephone': '0102030405',
    'etablissement': 'Paris',
    'expert_comptable': 'Marie Dupont',
    'type_dossier': 'creation',
    'honoraires_an': 24000.0,
    'collaborateurs': {
        'comptable': 'Marie Dupont',
        'social': 'Lea Social',
        'juridique': 'Paul Juridique',
    },
}


def test_parser_curl_bash_complet():
    curl = (
        "curl 'https://app.pennylane.com/api/companies' \\\n"
        "  -X POST \\\n"
        "  -H 'content-type: application/json' \\\n"
        "  -H 'accept: application/json' \\\n"
        "  -b '_jeancaisse_session=abc; my_csrf_token=xyz' \\\n"
        "  --data-raw '{\"company\":{\"name\":\"X\"}}'\n"
    )
    req = plo.parser_curl(curl)
    assert req['url'] == 'https://app.pennylane.com/api/companies'
    assert req['method'] == 'POST'
    assert req['headers']['content-type'] == 'application/json'
    assert req['cookies'] == '_jeancaisse_session=abc; my_csrf_token=xyz'
    assert req['body'] == '{"company":{"name":"X"}}'


def test_parser_curl_cmd_et_get():
    curl = ('curl ^"https://app.pennylane.com/api/companies^" '
            '-H ^"accept: application/json^"')
    req = plo.parser_curl(curl)
    assert req['url'] == 'https://app.pennylane.com/api/companies'
    assert req['method'] == 'GET'
    assert req['headers']['accept'] == 'application/json'


def test_parser_curl_cookies_depuis_entete():
    req = plo.parser_curl(
        "curl 'https://app.pennylane.com/x' -H 'Cookie: a=1; b=2' -d 'k=v'")
    assert req['cookies'] == 'a=1; b=2'
    assert req['method'] == 'POST'
    assert req['body'] == 'k=v'


def test_parser_curl_invalide():
    assert plo.parser_curl('') is None
    assert plo.parser_curl('bonjour') is None


def test_appliquer_payload_json_mappe_les_champs():
    body = json.dumps({'company': {
        'name': 'ANCIEN', 'legal_name': 'ANCIENNE', 'email': 'old@x.fr',
        'phone': '000', 'type': 'old', 'employees_count': 5,
        'accountant': {'name': 'NEUTRE'},
        'client_code': 'KEEP',
    }})
    corps, n, err = plo._appliquer_payload(body, 'application/json', PAYLOAD)
    assert err is None and n >= 6
    data = json.loads(corps)['company']
    assert data['name'] == 'ACME SAS'
    assert data['legal_name'] == 'ACME SAS'
    assert data['email'] == 'contact@acme.fr'
    assert data['phone'] == '0102030405'
    assert data['type'] == 'creation'
    assert data['employees_count'] == 5
    assert data['client_code'] == 'KEEP'
    assert data['accountant']['name'] == 'Marie Dupont'


def test_appliquer_payload_json_collaborateurs_par_role():
    body = json.dumps({
        'company': {'name': 'X'},
        'accounting_manager': {'name': 'A', 'email': 'keep@x.fr'},
        'social_manager': {'name': 'B'},
        'legal_manager': {'name': 'C'},
    })
    corps, _n, err = plo._appliquer_payload(body, 'application/json', PAYLOAD)
    assert err is None
    data = json.loads(corps)
    assert data['company']['name'] == 'ACME SAS'
    assert data['accounting_manager'] == {'name': 'Marie Dupont', 'email': 'keep@x.fr'}
    assert data['social_manager']['name'] == 'Lea Social'
    assert data['legal_manager']['name'] == 'Paul Juridique'


def test_appliquer_payload_formulaire_urlencoded():
    body = ('company%5Bname%5D=ANCIEN&company%5Bemail%5D=old%40x.fr'
            '&company%5Bphone%5D=000&company%5Baccountant%5D%5Bname%5D=NEUTRE'
            '&company%5Bclient_code%5D=KEEP')
    corps, n, err = plo._appliquer_payload(
        body, 'application/x-www-form-urlencoded', PAYLOAD)
    assert err is None and n >= 4
    from urllib.parse import parse_qsl
    paires = dict(parse_qsl(corps))
    assert paires['company[name]'] == 'ACME SAS'
    assert paires['company[email]'] == 'contact@acme.fr'
    assert paires['company[phone]'] == '0102030405'
    assert paires['company[accountant][name]'] == 'Marie Dupont'
    assert paires['company[client_code]'] == 'KEEP'


def test_appliquer_payload_placeholders():
    body = json.dumps({'company': {'name': '{{raison_sociale}}',
                                   'email': '{{email}}',
                                   'custom': '{{etablissement}}'}})
    corps, n, err = plo._appliquer_payload(body, 'application/json', PAYLOAD)
    assert err is None and n >= 3
    data = json.loads(corps)['company']
    assert data['name'] == 'ACME SAS'
    assert data['email'] == 'contact@acme.fr'
    assert data['custom'] == 'Paris'


def test_appliquer_payload_aucun_champ_ou_vide():
    corps, n, err = plo._appliquer_payload('', 'application/json', PAYLOAD)
    assert corps == '' and n == 0 and 'corps' in err.lower()
    corps, n, err = plo._appliquer_payload('{"foo": "bar"}', 'application/json', PAYLOAD)
    assert n == 0 and 'Aucun champ reconnu' in err


def test_appliquer_payload_json_invalide():
    _c, _n, err = plo._appliquer_payload('{"company":', 'application/json', PAYLOAD)
    assert 'JSON' in err


def test_extraire_id_location_url_et_json():
    r = SimpleNamespace(headers={'location': 'https://app.pennylane.com/companies/12345'},
                        url='https://app.pennylane.com/companies', json=lambda: {})
    assert plo.extraire_id_creation(r) == '12345'
    r = SimpleNamespace(headers={}, url='https://app.pennylane.com/companies/67890/edit',
                        json=lambda: {})
    assert plo.extraire_id_creation(r) == '67890'
    r = SimpleNamespace(headers={}, url='https://app.pennylane.com/companies/entry',
                        json=lambda: {'company': {'id': 4321}})
    assert plo.extraire_id_creation(r) == '4321'
    r = SimpleNamespace(headers={}, url='https://app.pennylane.com/companies/new',
                        json=lambda: {'data': {'company': {'id': '99'}}})
    assert plo.extraire_id_creation(r) == '99'
    r = SimpleNamespace(headers={}, url='https://app.pennylane.com/companies/entry',
                        json=lambda: {'foo': 'bar'})
    assert plo.extraire_id_creation(r) is None


@pytest.fixture()
def pw_session(monkeypatch):
    from app.integrations import pennylane_web as plw
    monkeypatch.setattr(plw, '_pl_session_loaded', True)
    monkeypatch.setattr(plw, '_pl_session_cookies',
                        '_jeancaisse_session=abc; my_csrf_token=csrf123')
    monkeypatch.setattr(plw, '_refresh_session_cookies', lambda r: None)
    return plw


CURL_CREATE = (
    "curl 'https://app.pennylane.com/api/companies' -X POST "
    "-H 'content-type: application/json' "
    "-H 'x-custom: 1' "
    "--data-raw '{\"company\":{\"name\":\"ANCIEN\",\"email\":\"old@x.fr\"}}'"
)


def test_executer_creation_serveur_ok(pw_session, monkeypatch):
    vus = {}

    def faux_post(url, headers=None, cookies=None, data=None, timeout=None,
                  allow_redirects=None):
        vus.update(url=url, headers=dict(headers or {}), cookies=cookies,
                   data=data, timeout=timeout, allow_redirects=allow_redirects)
        return SimpleNamespace(
            status_code=201,
            headers={'location': 'https://app.pennylane.com/companies/8899'},
            url='https://app.pennylane.com/api/companies',
            json=lambda: {'company': {'id': 8899}})

    monkeypatch.setattr(plo.requests, 'post', faux_post)
    res = plo.executer_creation_serveur(PAYLOAD, CURL_CREATE)
    assert res['ok'] is True and res['customer_id'] == '8899'
    assert vus['url'] == 'https://app.pennylane.com/api/companies'
    assert vus['cookies'] == {'_jeancaisse_session': 'abc', 'my_csrf_token': 'csrf123'}
    assert vus['headers']['x-csrf-token'] == 'csrf123'
    assert vus['headers']['x-requested-with'] == 'XMLHttpRequest'
    assert vus['headers']['x-custom'] == '1'
    assert vus['headers']['content-type'] == 'application/json'
    corps = json.loads(vus['data'].decode('utf-8'))
    assert corps['company']['name'] == 'ACME SAS'
    assert corps['company']['email'] == 'contact@acme.fr'


def test_executer_creation_serveur_repli_sur_418(pw_session, monkeypatch):
    monkeypatch.setattr(plo.requests, 'post', lambda *a, **k: SimpleNamespace(
        status_code=418, headers={}, url='https://app.pennylane.com/x',
        json=lambda: {}))
    res = plo.executer_creation_serveur(PAYLOAD, CURL_CREATE)
    assert res['ok'] is False and res['fallback'] is True
    assert res['statut'] == 418
    assert 'pré-remplissage' in res['message']


def test_executer_creation_serveur_refuse_mauvais_modele(pw_session):
    assert plo.executer_creation_serveur(PAYLOAD, '')['ok'] is False
    get_curl = "curl 'https://app.pennylane.com/api/companies'"
    assert plo.executer_creation_serveur(PAYLOAD, get_curl)['ok'] is False
    evil = "curl 'https://evil.example/api/companies' -X POST -d 'a=1'"
    assert plo.executer_creation_serveur(PAYLOAD, evil)['ok'] is False
    sans_corps = ("curl 'https://app.pennylane.com/api/companies' -X POST "
                  "-H 'content-type: application/json'")
    assert plo.executer_creation_serveur(PAYLOAD, sans_corps)['ok'] is False


def test_executer_creation_serveur_sans_session(monkeypatch):
    from app.integrations import pennylane_web as plw
    monkeypatch.setattr(plw, '_pl_session_loaded', True)
    monkeypatch.setattr(plw, '_pl_session_cookies', '')
    res = plo.executer_creation_serveur(PAYLOAD, CURL_CREATE)
    assert res['ok'] is False and 'Session web' in res['message']


def test_chercher_societe_existante_par_nom(flask_app, monkeypatch):
    from app.integrations import pennylane as pl
    monkeypatch.setattr(pl, 'list_companies', lambda token=None: [
        {'id': 1, 'name': 'Autre'}, {'id': 2, 'name': 'ACME SAS'}])
    with flask_app.app_context():
        pl.save_pennylane_firm_token('firm-tok')
        try:
            assert plo.chercher_societe_existante('acme  sas') == {
                'id': '2', 'name': 'ACME SAS'}
            assert plo.chercher_societe_existante('Inconnue') is None
            assert plo.chercher_societe_existante('') is None
        finally:
            pl.save_pennylane_firm_token('')
