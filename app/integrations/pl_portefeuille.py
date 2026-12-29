# -*- coding: utf-8 -*-
"""Sonde « Portefeuille » Pennylane.

L'API officielle n'expose ni la liste des clients du cabinet ni leur
collaborateur : la seule source est l'interface web (page Portefeuille).
L'utilisateur colle donc ce qu'il a sous la main — idéalement « Tout copier »
(Réseau → clic droit → Copier → « Tout copier comme cURL »), soit 600+ appels.
La sonde nettoie ce collage, garde les appels plausibles, les rejoue avec la
session (celle du collage si elle y est, sinon celle enregistrée) et décrit la
structure reçue. Les cookies ne sortent jamais de la réponse.
"""
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

_MOTIF_CURL = re.compile(r'(?m)^[ \t]*(?:\$[ \t]*)?curl[ \t]+')
_MOTIF_URL = re.compile(r"https?://[^\s'\"\\]+")
_MOTIF_METHODE = re.compile(r"(?:-X|--request)\s+['\"]?([A-Za-z]+)")
_MOTIF_ACCEPT = re.compile(r"(?i)--?(?:H|header)\s+['\"]\s*accept\s*:\s*([^'\"]+)")
_PARAMS_SECRETS = {'token', 'key', 'api_key', 'apikey', 'access_token',
                   'auth', 'secret', 'password', 'sig', 'signature'}
_LISTES_PREFEREES = ('data', 'items', 'companies', 'customers', 'clients',
                     'results', 'rows', 'records', 'portfolio', 'dossiers',
                     'customers_list')
_HOTE_API = 'app.pennylane.com'
_EXTENSIONS = ('.js', '.css', '.png', '.jpg', '.jpeg', '.svg', '.woff', '.woff2',
               '.ico', '.map', '.gif', '.webp', '.avif', '.json.gz')
_MAX_OCTETS = 2_000_000
_MAX_ESSAIS = 4
_MAX_PAGES = 80
_TIMEOUT = 25
_MOTIF_UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.I)
_ROLES_COLLAB = (('accountant', 'comptable'),
                 ('accounting_supervisor', 'superviseur'),
                 ('accounting_manager', 'manager'))
_FORMES_PL = {'fr_sas': 'SAS', 'fr_sasu': 'SASU', 'fr_sarl': 'SARL', 'fr_sci': 'SCI',
              'fr_eurl': 'EURL', 'fr_eirl': 'EURL', 'fr_sa': 'SA'}
_TVA_PL = {'monthly': ('mensuel', 'mensuelle'),
           'quarterly': ('trimestriel', 'trimestrielle'),
           'yearly': ('annuel', 'annuelle'),
           'not_applicable': ('exonere', None)}


def _sans_secret(url: str) -> str:
    """Retire les valeurs sensibles de la query (pour l'affichage)."""
    try:
        p = urlsplit(url)
        q = [(k, '***' if k.lower() in _PARAMS_SECRETS else v)
             for k, v in parse_qsl(p.query, keep_blank_values=True)]
        return urlunsplit((p.scheme, p.netloc, p.path, urlencode(q), ''))
    except Exception:
        return url.split('?')[0]


def extraire_requete(texte: str):
    """Extrait URL + méthode d'une commande cURL (ou d'une URL nue)."""
    if not texte:
        return None
    m = _MOTIF_URL.search(texte)
    if not m:
        return None
    url = m.group(0).rstrip('.,;')
    mm = _MOTIF_METHODE.search(texte)
    methode = (mm.group(1) if mm else 'GET').upper()
    if methode not in ('GET', 'POST'):
        return None
    return {'url': url, 'methode': methode}


def _decouper(texte: str):
    """Découpe un collage « Tout copier » en blocs cURL distincts."""
    t = (texte or '')[:_MAX_OCTETS]
    parts = _MOTIF_CURL.split(t)
    blocs = [p for p in parts[1:] if 'http' in p] if len(parts) > 1 else []
    return blocs or [t]


def _pertinence(bloc: str, url: str, methode: str, accept: str) -> int:
    """Score heuristique : on cherche la liste de clients du portefeuille."""
    p = urlsplit(url).path.lower()
    s = 0
    if '/portfolio/crm/companies' in p:
        s += 100
    elif '/portfolio/' in p:
        s += 40
    if '/customers' in p or '/companies' in p:
        s += 30
    if '/firm_groups/' in p:
        s += 20
    if '/users/me' in p or p.rstrip('/').endswith('/me'):
        s -= 60
    if 'json' in accept:
        s += 10
    if 'html' in accept:
        s -= 40
    s += 5 if methode == 'GET' else -20
    return s


def _candidats(texte: str):
    """Liste les appels plausibles du collage, classés du plus prometteur au moins."""
    vus = set()
    cands = []
    for bloc in _decouper(texte):
        req = extraire_requete(bloc)
        if not req:
            continue
        url = req['url']
        p = urlsplit(url)
        if p.netloc != _HOTE_API:
            continue
        chemin = p.path.lower()
        if chemin in ('', '/') or chemin.endswith(_EXTENSIONS):
            continue
        m = _MOTIF_ACCEPT.search(bloc)
        accept = (m.group(1).strip() if m else '')
        if 'html' in accept:
            continue
        cle = (req['methode'], url)
        if cle in vus:
            continue
        vus.add(cle)
        cands.append({'url': url, 'methode': req['methode'], 'accept': accept,
                      'score': _pertinence(bloc, url, req['methode'], accept)})
    cands.sort(key=lambda c: -c['score'])
    return cands


def _court(v, n: int = 70):
    if isinstance(v, str):
        return v if len(v) <= n else v[:n] + '…'
    if isinstance(v, (int, float, bool)) or v is None:
        return v
    if isinstance(v, list):
        return f'[{len(v)} éléments]'
    if isinstance(v, dict):
        return '{' + ', '.join(list(v)[:12]) + '}'
    return str(v)[:n]


def _resume_pagination(v):
    if isinstance(v, dict):
        return {k: _court(x, 60) for k, x in list(v.items())[:12]}
    return _court(v, 120)


def _liste_principale(data):
    """Trouve la liste d'objets d'une réponse JSON (ou (None, None))."""
    if isinstance(data, list):
        return data, None
    if isinstance(data, dict):
        for k in _LISTES_PREFEREES:
            if isinstance(data.get(k), list):
                return data[k], k
        for k, v in data.items():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return v, k
    return None, None


def _avec_page(url: str, page: int) -> str:
    p = urlsplit(url)
    q = dict(parse_qsl(p.query, keep_blank_values=True))
    q['page'] = str(page)
    return urlunsplit((p.scheme, p.netloc, p.path, urlencode(q), p.fragment))


def _resumer_json(data) -> dict:
    info = {}
    liste, chemin = _liste_principale(data)
    if isinstance(data, list):
        info['racine'] = 'liste'
    elif isinstance(data, dict):
        info['racine'] = 'objet'
        info['cles_racine'] = sorted(data.keys())[:40]
        if 'pagination' in data:
            info['pagination'] = _resume_pagination(data['pagination'])
        for k in ('meta', 'total', 'total_count', 'count'):
            if k in data:
                info[k] = _resume_pagination(data[k])
    else:
        info['racine'] = type(data).__name__

    if liste is not None:
        info['chemin_liste'] = chemin or '(racine)'
        info['nb_items'] = len(liste)
        exemples = []
        for it in liste[:3]:
            if isinstance(it, dict):
                exemples.append({k: _court(v) for k, v in list(it.items())[:30]})
            else:
                exemples.append(_court(it))
        info['exemples'] = exemples
    return info


def _session_pour_collage(texte: str):
    """Session à utiliser : cookies du collage s'ils contiennent la session, sinon
    celle enregistrée. Renvoie (cookies, origine) ou (None, motif d'échec)."""
    from app.integrations import pennylane_web as plw
    from app.integrations.pl_cookies import nettoyer_cookies

    info = nettoyer_cookies(texte or '')
    if info.get('ok') and '_jeancaisse_session' in (info.get('cles') or []):
        return plw._parse_cookie_header(info['header']), 'collage'

    plw._load_from_db()
    if plw._pl_session_cookies:
        return plw._parse_cookie_header(plw._pl_session_cookies), 'enregistrée'
    return None, ("Aucune session Pennylane trouvée — ni dans le collage, ni "
                  "enregistrée. Colle d'abord les cookies dans « Déclarations "
                  "TVA & session web ».")


def _entetes(cand: dict, plw) -> dict:
    entetes = plw._headers()
    entetes['referer'] = cand['url'].split('?')[0]
    if cand.get('accept'):
        entetes['accept'] = cand['accept']
    return entetes


def _rejouer(cand: dict, cookies: dict, plw):
    entetes = _entetes(cand, plw)
    if cand['methode'] == 'POST':
        return requests.post(cand['url'], headers=entetes, cookies=cookies, timeout=_TIMEOUT)
    return requests.get(cand['url'], headers=entetes, cookies=cookies, timeout=_TIMEOUT)


def _resumer_reponse(r) -> dict:
    ctype = (r.headers.get('content-type') or '').split(';')[0].strip().lower()
    res = {'statut': r.status_code, 'type': ctype or '(inconnu)', 'taille': len(r.content)}
    if r.status_code in (401, 403, 418, 429):
        res['message'] = ('Pennylane refuse l\'appel : session expirée ou URL hors '
                          'périmètre. Recolle des cookies frais puis réessaie.')
    elif r.status_code == 404:
        res['message'] = ("Ressource introuvable (404) — cet appel ne pointe pas la "
                          "liste des clients.")
    elif 300 <= r.status_code < 400:
        res['message'] = "Redirection : ce n'est probablement pas le bon appel."

    if 'json' in ctype:
        try:
            data = r.json()
        except ValueError:
            data = None
        if data is None:
            res['message'] = 'Réponse annoncée JSON mais illisible.'
        else:
            res.update(_resumer_json(data))
    elif 'html' in ctype:
        m = re.search(r'<title[^>]*>(.*?)</title>', r.text, re.S | re.I)
        titre = (m.group(1).strip()[:120] if m else None)
        res['titre'] = titre
        if titre and 'pennylane' in titre.lower():
            res['message'] = ("Coquille HTML de l'application, pas les données — ce "
                              "n'est pas le bon appel.")
    else:
        res['extrait'] = (r.text or '')[:300]
    return res


def analyser(texte: str) -> dict:
    """Rejoue le(s) appel(s) collé(s) et résume la structure reçue."""
    texte = (texte or '').strip()
    if not texte:
        return {'ok': False, 'message': 'Colle d\'abord l\'appel du Portefeuille.'}

    from app.integrations import pennylane_web as plw

    candidats = _candidats(texte)
    if not candidats:
        return {'ok': False,
                'message': "Aucun appel vers app.pennylane.com dans le collage — "
                           "ouvre le Portefeuille, recharge (F12 › Réseau) puis "
                           "« Tout copier comme cURL »."}

    cookies, origine = _session_pour_collage(texte)
    if cookies is None:
        return {'ok': False, 'message': origine, 'candidats': len(candidats)}

    essais = []
    gagnant = None
    for cand in candidats[:_MAX_ESSAIS]:
        try:
            r = _rejouer(cand, cookies, plw)
        except requests.RequestException as e:
            essais.append({'url': _sans_secret(cand['url']), 'statut': None,
                           'erreur': type(e).__name__})
            continue
        resume = _resumer_reponse(r)
        essais.append({'url': _sans_secret(cand['url']), 'methode': cand['methode'],
                       'statut': resume.get('statut'), 'type': resume.get('type'),
                       'nb_items': resume.get('nb_items'),
                       'chemin_liste': resume.get('chemin_liste')})
        if resume.get('nb_items'):
            gagnant = resume
            gagnant['url'] = _sans_secret(cand['url'])
            gagnant['methode'] = cand['methode']
            break
        if gagnant is None:
            gagnant = resume
            gagnant['url'] = _sans_secret(cand['url'])
            gagnant['methode'] = cand['methode']

    res = dict(gagnant or {})
    res['ok'] = True
    res['session_du_collage'] = (origine == 'collage')
    res['session_origine'] = origine
    res['appels_du_collage'] = len(_decouper(texte))
    res['candidats_analyses'] = len(essais)
    res['essais'] = essais
    if not res.get('nb_items'):
        res.setdefault('message', ("Aucun des appels rejoués ne renvoie de liste "
                                   "de clients — vérifie l'URL affichée ci-dessus."))
    return res


def recuperer_portefeuille(texte: str) -> dict:
    """Repère l'appel liste du collage et récupère toutes les pages."""
    from app.integrations import pennylane_web as plw

    candidats = _candidats(texte or '')
    if not candidats:
        return {'ok': False,
                'message': "Aucun appel vers app.pennylane.com dans le collage — "
                           "ouvre le Portefeuille, recharge (F12 › Réseau) puis "
                           "« Tout copier comme cURL »."}

    cookies, origine = _session_pour_collage(texte)
    if cookies is None:
        return {'ok': False, 'message': origine}

    for cand in candidats[:_MAX_ESSAIS]:
        try:
            r = _rejouer(cand, cookies, plw)
        except requests.RequestException:
            continue
        ctype = (r.headers.get('content-type') or '')
        if r.status_code != 200 or 'json' not in ctype:
            continue
        try:
            data = r.json()
        except ValueError:
            continue
        liste, _cle = _liste_principale(data)
        if not liste:
            continue

        pag = data.get('pagination') if isinstance(data, dict) else None
        try:
            pages = int((pag or {}).get('pages') or 1)
        except (TypeError, ValueError):
            pages = 1
        pages = max(1, min(pages, _MAX_PAGES))

        entetes = _entetes(cand, plw)
        societes, vus, erreurs = [], set(), []
        for s in liste:
            cle = s.get('id') if isinstance(s, dict) else None
            if cle in vus:
                continue
            vus.add(cle)
            societes.append(s)
        if pages > 1:
            for page in range(2, pages + 1):
                try:
                    r2 = requests.get(_avec_page(cand['url'], page),
                                      headers=entetes, cookies=cookies, timeout=_TIMEOUT)
                    if r2.status_code != 200:
                        erreurs.append(f'page {page} : HTTP {r2.status_code}')
                        continue
                    l2, _ = _liste_principale(r2.json())
                    for s in l2 or []:
                        cle = s.get('id') if isinstance(s, dict) else None
                        if cle in vus:
                            continue
                        vus.add(cle)
                        societes.append(s)
                except (requests.RequestException, ValueError) as e:
                    erreurs.append(f'page {page} : {type(e).__name__}')
        return {'ok': True, 'societes': societes, 'origine': origine,
                'url': _sans_secret(cand['url']), 'pages': pages,
                'erreurs': erreurs}

    return {'ok': False,
            'message': "Aucun appel rejoué ne renvoie la liste des sociétés. "
                       "Vérifie que la page Portefeuille était ouverte avant "
                       "le « Tout copier »."}


def _collaborateur_pl(c: dict):
    """Premier rôle renseigné : comptable, sinon superviseur, sinon manager."""
    for cle, label in _ROLES_COLLAB:
        v = c.get(cle)
        if isinstance(v, dict) and (v.get('email') or v.get('full_name')):
            return {'role': label,
                    'email': (v.get('email') or '').strip(),
                    'nom': (v.get('full_name') or v.get('display_name') or '').strip()}
    return None


def normaliser_societe(c: dict) -> dict:
    """Convertit une société Pennylane en ligne d'aperçu d'import JMH."""
    code = (c.get('client_code') or '').strip()
    numero = '' if (not code or _MOTIF_UUID.match(code)) else code[:50]
    siren = re.sub(r'\D', '', c.get('siren') or '') or None
    forme = _FORMES_PL.get((c.get('legal_form') or '').strip().lower(), '')
    if (c.get('vat_regime') or '') == 'not_subject_to_vat':
        regime_tva, frequence = 'exonere', None
    else:
        regime_tva, frequence = _TVA_PL.get((c.get('vat_frequency') or '').strip().lower(),
                                            ('', None))
    return {
        'pl_id': c.get('id'),
        'nom': (c.get('display_name') or c.get('name') or '').strip(),
        'client_code': code,
        'numero_propose': numero,
        'siren': siren,
        'regime_tva': regime_tva,
        'frequence_tva': frequence,
        'regime_fiscale': 'IRPP' if forme == 'SCI' else 'IS',
        'forme_juridique': forme,
        'vat_regime': c.get('vat_regime'),
        'vat_frequency': c.get('vat_frequency'),
        'collab_pl': _collaborateur_pl(c),
    }


def normaliser_societes(liste) -> list:
    return [normaliser_societe(c) for c in liste if isinstance(c, dict)]


def _cle_nom(nom: str) -> str:
    import unicodedata
    s = unicodedata.normalize('NFKD', nom or '')
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return re.sub(r'[^A-Za-z0-9]+', ' ', s).strip().upper()


def _vide(v) -> bool:
    return v is None or v == '' or v == {} or v == []


_CHAMPS_FUSION = ('pl_id', 'nom', 'client_code', 'numero_propose', 'siren',
                  'regime_tva', 'frequence_tva', 'regime_fiscale',
                  'forme_juridique', 'collab_pl')


def fusionner_societes(base, ajout, ecraser=False):
    """Fusionne deux listes de sociétés (API Firm + portefeuille web).

    Rapprochement par id Pennylane, puis SIREN, puis nom normalisé.
    `ecraser=True` (source web, plus riche) : les valeurs renseignées de
    `ajout` priment. `ecraser=False` (API Firm) : elles ne complètent que les
    champs vides, pour ne jamais effacer un enrichissement web.
    Renvoie (lignes fusionnées, nombre de sociétés ajoutées).
    """
    lignes = [dict(x) for x in (base or []) if isinstance(x, dict)]
    par_id, par_siren, par_nom = {}, {}, {}
    for l in lignes:
        if l.get('pl_id') not in (None, ''):
            par_id[str(l['pl_id'])] = l
        if l.get('siren'):
            par_siren[l['siren']] = l
        k = _cle_nom(l.get('nom'))
        if k:
            par_nom.setdefault(k, l)

    ajoutes = 0
    for src in (ajout or []):
        if not isinstance(src, dict):
            continue
        cible = None
        if src.get('pl_id') not in (None, ''):
            cible = par_id.get(str(src['pl_id']))
        if cible is None and src.get('siren'):
            cible = par_siren.get(src['siren'])
        if cible is None:
            k = _cle_nom(src.get('nom'))
            if k:
                cible = par_nom.get(k)
        if cible is None:
            nl = dict(src)
            lignes.append(nl)
            if nl.get('pl_id') not in (None, ''):
                par_id[str(nl['pl_id'])] = nl
            if nl.get('siren'):
                par_siren[nl['siren']] = nl
            k = _cle_nom(nl.get('nom'))
            if k:
                par_nom.setdefault(k, nl)
            ajoutes += 1
            continue
        for champ in _CHAMPS_FUSION:
            v = src.get(champ)
            if ecraser:
                if not _vide(v):
                    cible[champ] = v
            elif _vide(cible.get(champ)) and not _vide(v):
                cible[champ] = v
    return lignes, ajoutes


def _dumps(obj) -> str:  # utilitaire de test / debug local
    return json.dumps(obj, ensure_ascii=False, indent=1)
