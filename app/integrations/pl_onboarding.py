"""Pont Pennylane — payload d'onboarding, jetons (livraison 1) et création
serveur-side via un modèle cURL capturé (livraison 2, expérimentale).

Aucun secret (cookie, jeton) n'est renvoyé par les helpers d'affichage.
Les routes (app/routes_onboarding.py) exposent ces fonctions via des endpoints.
"""
import json
import re
import secrets
import shlex
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, quote_plus, urlencode

import requests

from ..onboarding_steps import TYPES_DOSSIER

PENNYLANE_NOUVEAU_DOSSIER_URL = 'https://app.pennylane.com/portfolio/crm/companies/entry'
JETON_TTL_SECONDS = 600
JETON_PREFIX = 'ONBOARDING_PL_PREFILL_'
SETTING_AUTO = 'ONBOARDING_PL_AUTO'
SETTING_CURL = 'ONBOARDING_PL_CURL_CREATE'
_ORIGINE_PL = 'https://app.pennylane.com'


def _txt(v):
    """Chaîne nettoyée, ou None si vide (évite les '' dans le payload)."""
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def construire_payload(d):
    """Mappe un OnboardingDossier vers les champs du formulaire Pennylane.

    Les clés sont neutres (métier) : l'extension fait correspondre chaque clé
    à un champ du DOM (voir extensions/orbit-pennylane/field-map.js).
    """
    return {
        'nom': _txt(d.nom_client) or _txt(d.nom_dossier),
        'raison_sociale': _txt(d.nom_dossier),
        'email': _txt(d.mail),
        'telephone': _txt(d.telephone),
        'etablissement': _txt(d.etablissement),
        'expert_comptable': _txt(d.ec_chef_mission),
        'type_dossier': TYPES_DOSSIER.get(d.type_dossier) if d.type_dossier else None,
        'honoraires_an': d.honoraires_an,
        'collaborateurs': {
            'comptable': _txt(d.collab_comptable),
            'social': _txt(d.collab_social),
            'juridique': _txt(d.collab_juridique),
        },
    }


def creer_jeton(dossier_id, user_id, payload):
    """Crée un jeton à usage unique lié à (dossier, user). Renvoie le jeton."""
    from .. import db
    from ..models import AppSetting
    token = secrets.token_urlsafe(24)
    obj = {
        'dossier_onb_id': int(dossier_id),
        'user_id': int(user_id),
        'cree_le': datetime.utcnow().isoformat(timespec='seconds'),
        'payload': payload,
    }
    db.session.add(AppSetting(cle=JETON_PREFIX + token, type_valeur='json',
                              service='pennylane',
                              valeur=json.dumps(obj, ensure_ascii=False)))
    db.session.commit()
    return token


def charger_jeton(token, consommer=False):
    """Renvoie le contenu du jeton s'il est valide (non expiré), sinon None.

    Purge le jeton expiré au passage ; le supprime si `consommer`."""
    from .. import db
    from ..models import AppSetting
    if not token:
        return None
    row = AppSetting.query.filter_by(cle=JETON_PREFIX + token).first()
    if row is None or not row.valeur:
        return None
    try:
        obj = json.loads(row.valeur)
        cree = datetime.fromisoformat(obj.get('cree_le'))
    except (ValueError, TypeError):
        cree = None
    if cree is None or (datetime.utcnow() - cree) > timedelta(seconds=JETON_TTL_SECONDS):
        db.session.delete(row)
        db.session.commit()
        return None
    if consommer:
        db.session.delete(row)
        db.session.commit()
    return obj


def purger_jetons_expires():
    """Supprime tous les jetons préfill expirés. Renvoie le nombre purgé."""
    from .. import db
    from ..models import AppSetting
    limite = datetime.utcnow() - timedelta(seconds=JETON_TTL_SECONDS)
    nb = 0
    for row in AppSetting.query.filter(AppSetting.cle.like(JETON_PREFIX + '%')).all():
        try:
            cree = datetime.fromisoformat(json.loads(row.valeur).get('cree_le'))
        except (ValueError, TypeError):
            cree = None
        if cree is None or cree < limite:
            db.session.delete(row)
            nb += 1
    if nb:
        db.session.commit()
    return nb


# ---------------------------------------------------------------------------
# Livraison 2 — création serveur-side (session web + modèle cURL capturé)
# ---------------------------------------------------------------------------
_NOM_CHAMPS = {
    'name', 'nom', 'nomclient', 'nomcommercial', 'nomdusociete', 'nomdelasociete',
    'nomsociete', 'raisonsociale', 'denomination', 'denominationsociale',
    'legalname', 'displayname', 'label', 'libelle', 'intitule', 'tradename',
}
_EMAIL_CHAMPS = {'email', 'mail', 'courriel', 'emailcontact', 'contactemail',
                 'emailclient', 'emaildossier'}
_TEL_CHAMPS = {'phone', 'telephone', 'tel', 'phonenumber', 'telephonenumber',
               'mobile', 'portable'}
_ETAB_CHAMPS = {'etablissement', 'establishment', 'etablissementclient'}
_PREFIXES = ('company', 'customer', 'client', 'dossier', 'attributes', 'data',
             'crm', 'firm')
_MOTIF_PLACEHOLDER = re.compile(r'\{\{\s*([a-z_][a-z0-9_.]*)\s*\}\}')


def _norm_cle(cle):
    return re.sub(r'[^a-z0-9]', '', str(cle or '').lower())


def _sans_prefixe(cle):
    k = _norm_cle(cle)
    change = True
    while change:
        change = False
        for pref in _PREFIXES:
            if k.startswith(pref) and len(k) > len(pref) + 1:
                k = k[len(pref):]
                change = True
                break
    return k


def parser_curl(texte):
    """Extrait url, méthode, en-têtes, cookies et corps d'une commande cURL.

    Accepte les formats « Copy as cURL (bash) » et (cmd). Retourne None si
    aucune requête exploitable n'est trouvée.
    """
    t = (texte or '').strip()
    if not t:
        return None
    m = re.search(r'(?im)^[ \t]*\$?[ \t]*curl[ \t]+(.*)$', t)
    if not m:
        url_m = re.search(r"https?://[^\s'\"\\]+", t)
        if not url_m:
            return None
        return {'url': url_m.group(0).rstrip('.,;'), 'method': 'GET',
                'headers': {}, 'cookies': None, 'body': None}
    # Assemble la commande sur ses lignes de continuation bash (\) et cmd (^).
    lignes = [m.group(1)]
    reste = t[m.end():]
    if reste.startswith('\r\n'):
        reste = reste[2:]
    elif reste.startswith('\n'):
        reste = reste[1:]
    for suite in reste.splitlines():
        prev = lignes[-1].rstrip()
        if prev.endswith('\\') or prev.endswith('^'):
            lignes[-1] = prev[:-1]
            lignes.append(suite)
        else:
            break
    args_txt = ' '.join(lignes).replace('^"', '"')
    try:
        tokens = shlex.split(args_txt, posix=True)
    except ValueError:
        tokens = args_txt.split()

    url = None
    methode = None
    headers = {}
    cookies = None
    body_parts = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if tok in ('-X', '--request') and nxt is not None:
            methode = nxt.upper()
            i += 2
        elif tok in ('-H', '--header') and nxt is not None:
            k, sep, v = nxt.partition(':')
            if sep:
                headers[k.strip().lower()] = v.strip()
            i += 2
        elif tok in ('-b', '--cookie') and nxt is not None:
            cookies = nxt
            i += 2
        elif tok in ('-d', '--data', '--data-raw', '--data-binary', '--data-ascii') \
                and nxt is not None:
            body_parts.append(nxt)
            i += 2
        elif tok == '--data-urlencode' and nxt is not None:
            body_parts.append(nxt)
            i += 2
        elif tok == '--url' and nxt is not None:
            url = nxt
            i += 2
        elif tok in ('-A', '--user-agent', '-e', '--referer', '-u', '--user',
                     '-x', '--proxy', '-m', '--max-time', '--connect-timeout') \
                and nxt is not None:
            i += 2
        elif tok.startswith('http://') or tok.startswith('https://'):
            if url is None:
                url = tok
            i += 1
        else:
            i += 1

    if not url:
        url_m = re.search(r"https?://[^\s'\"\\]+", args_txt)
        if not url_m:
            return None
        url = url_m.group(0).rstrip('.,;')
    if cookies is None and 'cookie' in headers:
        cookies = headers['cookie']
    body = '&'.join(body_parts) if body_parts else None
    if methode is None:
        methode = 'POST' if body is not None else 'GET'
    return {'url': url, 'method': methode, 'headers': headers,
            'cookies': cookies, 'body': body}


def _valeur_placeholder(cle, payload):
    collabs = payload.get('collaborateurs') or {}
    mapping = {
        'nom': payload.get('nom'),
        'raison_sociale': payload.get('raison_sociale') or payload.get('nom'),
        'email': payload.get('email'),
        'telephone': payload.get('telephone'),
        'etablissement': payload.get('etablissement'),
        'expert_comptable': payload.get('expert_comptable'),
        'type_dossier': payload.get('type_dossier'),
        'honoraires_an': payload.get('honoraires_an'),
        'collaborateur_comptable': collabs.get('comptable'),
        'collaborateur_social': collabs.get('social'),
        'collaborateur_juridique': collabs.get('juridique'),
        'collaborateurs.comptable': collabs.get('comptable'),
        'collaborateurs.social': collabs.get('social'),
        'collaborateurs.juridique': collabs.get('juridique'),
    }
    return mapping.get(cle, '')


def _valeur_pour_cle(cle, payload, chemin=()):
    """Valeur du payload à injecter dans un champ de formulaire capturé."""
    collabs = payload.get('collaborateurs') or {}
    k = _sans_prefixe(cle)
    ctx = _norm_cle(' '.join(chemin))
    # Contexte collaborateur : « accountant[name] », « collaborateurs[social] », ...
    if any(x in ctx for x in ('accountant', 'collaborat', 'expert', 'comptable',
                              'social', 'juridique', 'legal', 'accounting')):
        if (k not in _NOM_CHAMPS and k not in ('fullname', 'nomcomplet')
                and not k.endswith('name')):
            return None
        if 'social' in ctx:
            return collabs.get('social')
        if 'juridique' in ctx or 'legal' in ctx:
            return collabs.get('juridique')
        if any(x in ctx for x in ('accountant', 'accounting', 'comptable')):
            return collabs.get('comptable')
        return None

    if k in _NOM_CHAMPS or k.endswith('companyname'):
        return payload.get('raison_sociale') or payload.get('nom')
    _sensible = ('collab', 'account', 'expert', 'legal', 'social', 'juridic')
    if k in _EMAIL_CHAMPS or (k.endswith('email') and not any(x in k for x in _sensible)):
        return payload.get('email')
    if k in _TEL_CHAMPS or (k.endswith('phone') and not any(x in k for x in _sensible)):
        return payload.get('telephone')
    if k in _ETAB_CHAMPS:
        return payload.get('etablissement')
    if k in ('expertcomptable', 'expert', 'chefmission', 'ec', 'signataire'):
        return payload.get('expert_comptable')
    if k in ('typedossier', 'dossiertype', 'companytype', 'type'):
        return payload.get('type_dossier')
    if k in ('honoraires', 'honorairesan', 'honorairesannuels', 'honorairesannuel',
             'annualfees', 'fees', 'fee'):
        return payload.get('honoraires_an')
    if k in ('collaborateurcomptable', 'collabcomptable', 'comptable', 'accountantname'):
        return collabs.get('comptable')
    if k in ('collaborateursocial', 'collabsocial', 'social', 'socialname'):
        return collabs.get('social')
    if k in ('collaborateurjuridique', 'collabjuridique', 'juridique'):
        return collabs.get('juridique')
    return None


def _appliquer_payload(body, content_type, payload):
    """Injecte le payload dans le corps capturé. Retourne (corps, nb_champs, erreur)."""
    if not body:
        return body, 0, "Le modèle cURL ne contient pas de corps de requête."

    def _esc(v):
        s = '' if v is None else str(v)
        if 'json' in (content_type or '').lower() or body.lstrip()[:1] in ('{', '['):
            return json.dumps(s, ensure_ascii=False)[1:-1]
        return quote_plus(s)

    n_ph = 0

    def _rempl(m):
        nonlocal n_ph
        n_ph += 1
        return _esc(_valeur_placeholder(m.group(1), payload))

    corps = _MOTIF_PLACEHOLDER.sub(_rempl, body)
    n_map = 0
    ctype = (content_type or '').lower()
    est_json = 'json' in ctype or corps.lstrip()[:1] in ('{', '[')
    if est_json:
        try:
            data = json.loads(corps)
        except ValueError:
            return corps, n_map + n_ph, (
                "Corps JSON invalide dans le modèle cURL." if n_ph else
                "Corps JSON illisible — vérifiez le modèle cURL.")

        def _walk(obj, chemin=()):
            nonlocal n_map
            if isinstance(obj, dict):
                for k, v in list(obj.items()):
                    if isinstance(v, (dict, list)):
                        _walk(v, chemin + (_norm_cle(k),))
                        continue
                    val = _valeur_pour_cle(k, payload, chemin)
                    if val is not None:
                        if isinstance(v, (int, float)) and not isinstance(v, bool):
                            try:
                                val = float(val) if '.' in str(val) else int(val)
                            except (TypeError, ValueError):
                                pass
                        obj[k] = val
                        n_map += 1
            elif isinstance(obj, list):
                for it in obj:
                    _walk(it, chemin)

        _walk(data)
        corps = json.dumps(data, ensure_ascii=False)
    elif '=' in corps:
        paires = parse_qsl(corps, keep_blank_values=True)
        nouvelles = []
        for k, v in paires:
            chemin = tuple(_norm_cle(x) for x in re.split(r'[\[\]]+', k) if x)[:-1]
            val = _valeur_pour_cle(k, payload, chemin)
            if val is not None:
                nouvelles.append((k, '' if val is None else str(val)))
                n_map += 1
            else:
                nouvelles.append((k, v))
        corps = urlencode(nouvelles)

    total = n_map + n_ph
    if total == 0:
        return corps, 0, ("Aucun champ reconnu dans le modèle cURL — utilisez les "
                          "variables {{nom}}, {{email}}, {{telephone}}…")
    return corps, total, None


def extraire_id_creation(r):
    """Extrait l'identifiant de la société créée (Location, URL finale ou JSON)."""
    for val in ((r.headers.get('location') if getattr(r, 'headers', None) else None),
                getattr(r, 'url', None)):
        if not val:
            continue
        m = re.search(r'/companies/([A-Za-z0-9_-]+)', str(val))
        if m and m.group(1) not in ('entry', 'new'):
            return m.group(1)

    def _valide(v):
        if isinstance(v, bool):
            return None
        if isinstance(v, int):
            return str(v)
        if isinstance(v, str) and re.fullmatch(r'\d+', v.strip()):
            return v.strip()
        return None

    try:
        data = r.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        for chemin in (('company', 'id'), ('data', 'id'), ('data', 'company', 'id'),
                       ('result', 'id')):
            cur = data
            for p in chemin:
                cur = cur.get(p) if isinstance(cur, dict) else None
            v = _valide(cur)
            if v:
                return v
        for cle in ('company_id', 'id'):
            v = _valide(data.get(cle))
            if v:
                return v
    return None


def get_curl_create():
    from ..models import AppSetting
    row = AppSetting.query.filter_by(cle=SETTING_CURL).first()
    return (row.valeur or '').strip() if row else ''


def set_curl_create(valeur):
    from .. import db
    from ..models import AppSetting
    texte = (valeur or '').strip()
    row = AppSetting.query.filter_by(cle=SETTING_CURL).first()
    if not texte:
        if row is not None:
            db.session.delete(row)
            db.session.commit()
        return True
    if row is None:
        row = AppSetting(cle=SETTING_CURL, type_valeur='text', service='pennylane',
                         masque=True)
        db.session.add(row)
    row.valeur = texte
    db.session.commit()
    return True


def chercher_societe_existante(nom):
    """Recherche un doublon Pennylane par nom exact (API Firm ou Company)."""
    from .pennylane import get_pennylane_effective_token, list_companies, _norm_name
    cible = _norm_name(nom or '')
    if not cible:
        return None
    token = get_pennylane_effective_token()
    if not token:
        return None
    try:
        companies = list_companies(token=token)
    except Exception:
        return None
    for c in companies or []:
        if _norm_name(c.get('name')) == cible:
            return {'id': str(c.get('id')), 'name': c.get('name')}
    return None


def executer_creation_serveur(payload, curl_template, timeout=25):
    """Rejoue la création Pennylane avec la session web + modèle cURL.

    Retourne {'ok': True, 'customer_id', 'mode': 'serveur'} ou
    {'ok': False, 'fallback': True, 'message', 'statut'}.
    Ne journalise jamais les cookies ni les en-têtes.
    """
    from . import pennylane_web as plw

    req = parser_curl(curl_template)
    if not req:
        return {'ok': False, 'fallback': True,
                'message': "Modèle cURL de création invalide ou vide."}
    if not req['url'].startswith(_ORIGINE_PL + '/'):
        return {'ok': False, 'fallback': True,
                'message': "Le modèle cURL doit pointer vers app.pennylane.com."}
    if (req.get('method') or '').upper() != 'POST':
        return {'ok': False, 'fallback': True,
                'message': "Le modèle cURL doit être une requête POST de création."}

    plw._load_from_db()
    cookie_tpl = req.get('cookies') or ''
    cookie_src = plw._pl_session_cookies or cookie_tpl
    if not cookie_src:
        return {'ok': False, 'fallback': True,
                'message': "Session web Pennylane non configurée."}
    cookies = plw._parse_cookie_header(cookie_src)
    headers = plw._headers(cookie_src)
    for k, v in (req.get('headers') or {}).items():
        if k in ('cookie', 'content-length', 'host'):
            continue
        headers[k] = v

    corps, nb_champs, err = _appliquer_payload(
        req.get('body') or '', (req.get('headers') or {}).get('content-type', ''), payload)
    if err:
        return {'ok': False, 'fallback': True, 'message': err}
    if 'content-type' not in headers:
        headers['content-type'] = (
            'application/json; charset=utf-8'
            if (corps or '').lstrip()[:1] in ('{', '[')
            else 'application/x-www-form-urlencoded; charset=UTF-8')

    try:
        r = requests.post(req['url'], headers=headers, cookies=cookies,
                          data=(corps.encode('utf-8') if corps is not None else None),
                          timeout=timeout, allow_redirects=False)
    except requests.RequestException as e:
        return {'ok': False, 'fallback': True,
                'message': f"Pennylane injoignable ({type(e).__name__})."}
    try:
        plw._refresh_session_cookies(r)
    except Exception:
        pass

    statut = getattr(r, 'status_code', None)
    cid = extraire_id_creation(r) if statut is not None and statut < 400 else None
    if cid:
        return {'ok': True, 'customer_id': str(cid), 'statut': statut,
                'mode': 'serveur'}

    if statut in (401, 403, 418, 429):
        msg = ("Pennylane a refusé l'appel (session expirée ou protection "
               "anti-bot) — repli sur le pré-remplissage.")
    elif statut == 404:
        msg = ("Endpoint de création introuvable (404) — le modèle cURL n'est "
               "plus valide, repli sur le pré-remplissage.")
    elif statut is not None and 300 <= statut < 400:
        msg = "Redirection sans identifiant de société — repli sur le pré-remplissage."
    elif statut is not None and statut >= 400:
        msg = f"Pennylane a refusé la création (HTTP {statut}) — repli sur le pré-remplissage."
    else:
        msg = "Réponse de création illisible — repli sur le pré-remplissage."
    return {'ok': False, 'fallback': True, 'statut': statut, 'message': msg}
