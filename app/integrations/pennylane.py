"""
Intégration Pennylane (Company API v2)
=======================================
Module de connexion à l'API Pennylane pour synchroniser les données
des dossiers du cabinet : factures, écritures comptables, transactions.

Documentation : https://pennylane.readme.io/docs/api-overview
Base URL API   : https://api.pennylane.com
"""

import requests
import logging
import time
import threading
import json as _json
from datetime import datetime, date, timedelta

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Cache mémoire uniquement (TTL 15 min) + stale-while-revalidate.
# L'ancien cache en base (PL_CACHE_V2_* dans app_settings) a été SUPPRIMÉ :
# chaque passage relisait puis réécrivait ~130 Ko de JSON par dossier, ce qui
# a fait exploser le quota de transfert réseau Neon (alerte 4,1 Go / 5 Go).
# Render tourne avec 1 worker gthread (8 threads) : un cache mémoire unique est
# partagé par toutes les requêtes. Après un redémarrage, la première visite
# reconstruit le cache normalement.
# ---------------------------------------------------------------------------
_CACHE_TTL = 900     # secondes
_MEM_MAX = 150       # garde-fou mémoire (~150 dossiers × 130 Ko ≈ 20 Mo)
_BG_REFRESH = set()  # dossiers en cours de rafraîchissement arrière-plan
_MEM = {}            # cache mémoire par worker


def _cache_load(dossier_id):
    """Renvoie (result_dict, is_fresh) ou (None, False)."""
    item = _MEM.get(dossier_id)
    if not item:
        return None, False
    ts, res = item
    return res, (time.time() - ts <= _CACHE_TTL)


def _cache_save(dossier_id, res):
    if dossier_id not in _MEM and len(_MEM) >= _MEM_MAX:
        _MEM.clear()
    _MEM[dossier_id] = (time.time(), res)


def invalidate_dossier_cache(dossier_id):
    """Force le rechargement API au prochain accès (ex: après action utilisateur)."""
    _MEM.pop(dossier_id, None)


def purger_caches_pennylane_obsoletes() -> int:
    """Supprime les lignes PL_CACHE_V2_* héritées du cache DB abandonné.

    Idempotent : appelée au démarrage, c'est un no-op après le premier passage.
    """
    from app import db
    from app.models import AppSetting
    try:
        n = AppSetting.query.filter(AppSetting.cle.like('PL_CACHE_V2_%')).delete(
            synchronize_session=False)
        if n:
            db.session.commit()
            logger.info(f'cache Pennylane: {n} ligne(s) DB obsolète(s) supprimée(s)')
        return n or 0
    except Exception as e:
        logger.warning(f'purge cache Pennylane: {e}')
        try:
            db.session.rollback()
        except Exception:
            pass
        return 0


def purger_items_pennylane_anciens(mois: int = 13) -> int:
    """Purge les éléments Pennylane traités depuis plus de `mois` mois (quota DB).

    Sans risque de re-notification : un item réintroduit par l'API est réinséré
    avec le statut 'traite' (déjà traité côté Pennylane) et digest_envoye=True,
    il n'entre donc jamais dans la liste des « nouveaux ».
    """
    from app import db
    from app.models import PennylaneItem
    seuil = (date.today() - timedelta(days=30 * mois)).isoformat()
    try:
        n = PennylaneItem.query.filter(
            PennylaneItem.statut == 'traite',
            PennylaneItem.digest_envoye.is_(True),
            PennylaneItem.date_item != '',
            PennylaneItem.date_item < seuil,
        ).delete(synchronize_session=False)
        if n:
            db.session.commit()
            logger.info(f'pennylane_items: {n} élément(s) traité(s) > {mois} mois purgé(s)')
        return n or 0
    except Exception as e:
        logger.warning(f'purge pennylane_items: {e}')
        try:
            db.session.rollback()
        except Exception:
            pass
        return 0


def _refresh_in_background(dossier_id):
    """Lance (au plus 1 par dossier/worker) un thread qui rafraîchit le cache via l'API."""
    if dossier_id in _BG_REFRESH:
        return
    _BG_REFRESH.add(dossier_id)

    def _work():
        from app import app as flask_app
        from app.models import Dossier as _D
        try:
            with flask_app.app_context():
                d = _D.query.get(dossier_id)
                if d is not None:
                    get_dossier_pennylane_data(d, force_refresh=True)
        except Exception as e:
            logger.warning(f'bg refresh {dossier_id}: {e}')
        finally:
            _BG_REFRESH.discard(dossier_id)

    import threading
    threading.Thread(target=_work, daemon=True).start()


# ---------------------------------------------------------------------------
# Vérification GLOBALE des nouveaux documents (bouton « Vérifier maintenant »
# + auto au chargement de /pennylane + cron toutes les 4 h).
# Sur Render free, l'instance se met en veille après ~15 min d'inactivité :
# le cron APScheduler ne tourne donc presque jamais. Pour que les notifications
# partent sans attendre, on déclenche la vérification dès l'ouverture de la
# page Pennylane (au plus 1 fois / heure) et via un bouton manuel.
# ---------------------------------------------------------------------------
_ALLCHK_LOCK = threading.Lock()
_ALLCHK_RUNNING = False
ALLCHK_KEY = 'PENNYLANE_NEWDOCS_CHECK'
# Au-delà de cette durée sans nouvelle trace, un « running » persisté est
# considéré comme un verrou orphelin (process tué par Render) et non comme un
# passage en cours. _allchk_save rafraîchit `quand` après CHAQUE dossier, donc
# un passage légitimement long reste « récent ».
ALLCHK_STALE_MINUTES = 45


def _allchk_save(payload: dict):
    """Persiste l'état de la vérification globale (AppSetting partagé entre workers).

    Appelé aussi depuis le thread de fond, notamment dans le `finally` APRÈS la
    sortie du `with app_context()` : sans le garde-fou ci-dessous l'upsert
    échouait silencieusement (« Working outside of application context ») et
    l'état restait figé sur `running: true`. L'application croyait alors qu'une
    vérification tournait encore et refusait toute relance pendant 45 min.
    """
    from flask import has_app_context
    if not has_app_context():
        from app import app as flask_app
        with flask_app.app_context():
            return _allchk_save(payload)

    from app import db
    from app.models import AppSetting
    try:
        data = dict(payload)
        data['quand'] = datetime.utcnow().isoformat() + 'Z'
        s = AppSetting.query.filter_by(cle=ALLCHK_KEY).first()
        v = _json.dumps(data, ensure_ascii=False, default=str)
        if not s:
            s = AppSetting(cle=ALLCHK_KEY, valeur=v, type_valeur='json', service='pennylane')
            db.session.add(s)
        else:
            s.valeur = v
        db.session.commit()
    except Exception as e:
        logger.warning(f'allchk save: {e}')
        try:
            db.session.rollback()
        except Exception:
            pass


def allchk_status() -> dict:
    """État de la dernière/vérification en cours de vérification globale."""
    from app.models import AppSetting
    try:
        s = AppSetting.query.filter_by(cle=ALLCHK_KEY).first()
        if s and s.valeur:
            return _json.loads(s.valeur)
    except Exception:
        pass
    return {}


def allchk_running(max_age_minutes: int = ALLCHK_STALE_MINUTES, etat: dict = None) -> bool:
    """True seulement si une vérification est RÉELLEMENT en cours.

    Sur Render (offre gratuite), l'instance est mise en veille ou redéployée
    sans prévenir : le thread daemon est tué avant son `finally`, et l'état
    ``running: True`` reste gravé dans AppSetting. Toutes les ouvertures
    suivantes de /pennylane lisent alors « déjà en cours » et ne relancent
    JAMAIS la détection : les compteurs « à traiter / traité / archivé »
    restent figés indéfiniment (observé en prod : blocage du 09/10 au 07/11,
    soit 29 jours de données périmées).

    `_allchk_save` rafraîchit `quand` après chaque dossier : un passage long
    garde donc une trace récente. Au-delà de `max_age_minutes` sans trace, le
    verrou est périmé et une relance est autorisée.
    """
    from datetime import datetime as _dt, timezone as _tz
    etat = etat if etat is not None else allchk_status()
    if not etat.get('running'):
        return False
    q = etat.get('quand')
    if not q:
        return False
    try:
        horodatage = _dt.fromisoformat(str(q).replace('Z', '+00:00'))
        if horodatage.tzinfo is None:
            horodatage = horodatage.replace(tzinfo=_tz.utc)
        age_min = (_dt.now(_tz.utc) - horodatage).total_seconds() / 60.0
    except (ValueError, TypeError, OverflowError):
        return False
    # Un horodatage absent, invalide ou dans le futur ne doit jamais bloquer.
    return 0 <= age_min <= max_age_minutes


def allchk_status_public() -> dict:
    """État exposé à l'UI : un verrou orphelin n'est pas présenté comme « en cours »."""
    etat = dict(allchk_status())
    if etat.get('running') and not allchk_running(etat=etat):
        etat['running'] = False
        etat['perime'] = True
        etat['message'] = ('Vérification interrompue (instance redémarrée). '
                           'Relance possible : les compteurs affichés datent du dernier passage.')
    return etat


def check_all_dossiers_async() -> dict:
    """Lance (au plus 1 à la fois) la vérification force_refresh de TOUS les
    dossiers connectés : détection des nouveaux documents -> notifications
    in-app + emails Brevo. Non bloquant : l'état est suivi dans AppSetting
    (PENNYLANE_NEWDOCS_CHECK) et l'UI le consulte via /pennylane/check_new_docs_status.
    """
    global _ALLCHK_RUNNING
    with _ALLCHK_LOCK:
        if _ALLCHK_RUNNING:
            return {'launched': False, 'running': True}
        _etat = allchk_status()
        if allchk_running(etat=_etat):
            return {'launched': False, 'running': True}
        if _etat.get('running'):
            logger.warning('allchk: verrou orphelin détecté (quand=%s) — relance autorisée',
                           _etat.get('quand'))
        _ALLCHK_RUNNING = True
    _allchk_save({'running': True, 'faits': 0, 'dossiers': 0, 'nouveaux': 0, 'erreurs': 0})

    def _work():
        global _ALLCHK_RUNNING
        from app import app as flask_app
        from app.models import Dossier as _D
        stats = {'running': True, 'faits': 0, 'dossiers': 0, 'nouveaux': 0, 'erreurs': 0}
        try:
            with flask_app.app_context():
                conn = _D.query.filter(_D.pennylane_api_token.isnot(None),
                                       _D.pennylane_api_token != '').all()
                cust = _D.query.filter(
                    _D.pennylane_customer_id.isnot(None),
                    (_D.pennylane_api_token.is_(None)) | (_D.pennylane_api_token == '')
                ).all()
                tous = list(conn) + list(cust)
                stats['dossiers'] = len(tous)
                _allchk_save(stats)
                logger.info(f'allchk: vérification de {len(tous)} dossier(s) lancée')
                for d in tous:
                    try:
                        res = get_dossier_pennylane_data(d, force_refresh=True)
                        if res.get('nouveaux'):
                            stats['nouveaux'] += len(res['nouveaux'])
                    except Exception as e:
                        logger.warning(f'allchk dossier {d.id}: {e}')
                        stats['erreurs'] += 1
                    stats['faits'] += 1
                    _allchk_save(stats)
                logger.info(f'allchk terminé: {stats}')
        except Exception as e:
            logger.error(f'allchk global: {e}')
            stats['erreurs'] += 1
        finally:
            stats['running'] = False
            _allchk_save(stats)
            with _ALLCHK_LOCK:
                _ALLCHK_RUNNING = False

    threading.Thread(target=_work, daemon=True).start()
    return {'launched': True, 'running': True}


PENNYLANE_API_URL = 'https://app.pennylane.com/api/external'
PENNYLANE_API_VERSION = 'v2'
PENNYLANE_FIRM_API_URL = 'https://app.pennylane.com/api/external/firm/v1'


def _get_token_setting(cle: str) -> str:
    from app.models import AppSetting
    try:
        setting = AppSetting.query.filter_by(cle=cle).first()
        return (setting.valeur or '').strip() if setting else ''
    except Exception:
        return ''


def _save_token_setting(cle: str, token: str) -> None:
    from app.models import AppSetting
    from app import db
    token = (token or '').strip()
    setting = AppSetting.query.filter_by(cle=cle).first()
    if token:
        if not setting:
            setting = AppSetting(cle=cle, valeur=token,
                                 type_valeur='password', service='pennylane', masque=True)
            db.session.add(setting)
        else:
            setting.valeur = token
        db.session.commit()
    else:
        if setting:
            db.session.delete(setting)
            db.session.commit()


def get_pennylane_token() -> str:
    """Token Company API global (rattaché à une seule société)."""
    return _get_token_setting('PENNYLANE_API_TOKEN')


def save_pennylane_token(token: str) -> None:
    _save_token_setting('PENNYLANE_API_TOKEN', token)


def get_pennylane_firm_token() -> str:
    """Token API Firm (cabinet) : couvre tout le portefeuille de sociétés."""
    return _get_token_setting('PENNYLANE_API_FIRM_TOKEN')


def save_pennylane_firm_token(token: str) -> None:
    _save_token_setting('PENNYLANE_API_FIRM_TOKEN', token)


def get_pennylane_effective_token() -> str:
    """Token par défaut : le Firm, s'il est configuré, remplace la Company API
    globale (pas besoin d'un token par société) ; sinon Company API global."""
    return get_pennylane_firm_token() or get_pennylane_token()


def _headers(token: str, company_id: str = None) -> dict:
    headers = {
        'Authorization': f'Bearer {token}',
        'Content-Type': 'application/json',
        'accept': 'application/json',
    }
    if company_id:
        headers['X-Company-Id'] = str(company_id)
    return headers


def _api_url(path: str) -> str:
    return f'{PENNYLANE_API_URL}/{PENNYLANE_API_VERSION}/{path.lstrip("/")}'


def test_connexion(token: str = None) -> dict:
    """Teste la connexion à l'API Pennylane. Retourne {ok, message, ...}."""
    token = (token or get_pennylane_effective_token()).strip()
    if not token:
        return {'ok': False, 'message': 'Token API Pennylane non configuré.'}
    try:
        resp = requests.get(_api_url('me'), headers=_headers(token), timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            company = data.get('company', {}) if isinstance(data, dict) else {}
            return {'ok': True,
                    'message': 'Connexion réussie',
                    'societe': company.get('name', 'Société Pennylane'),
                    'siret': company.get('siret', '')}
        elif resp.status_code == 401:
            return {'ok': False, 'message': 'Token invalide (401 Unauthorized).'}
        elif resp.status_code == 403:
            return {'ok': False, 'message': 'Accès refusé (403) : vérifiez les scopes du token.'}
        else:
            return {'ok': False, 'message': f'Erreur API ({resp.status_code}) : {resp.text[:200]}'}
    except requests.exceptions.Timeout:
        return {'ok': False, 'message': 'Délai dépassé : API Pennylane injoignable.'}
    except Exception as e:
        logger.error(f'Test connexion Pennylane: {e}')
        return {'ok': False, 'message': f'Erreur: {str(e)}'}


def test_connexion_firm(token: str = None) -> dict:
    """Teste le token API Firm (cabinet) : liste les sociétés du portefeuille."""
    token = (token or get_pennylane_firm_token()).strip()
    if not token:
        return {'ok': False, 'message': 'Token API Firm non configuré.'}
    try:
        resp = requests.get(f'{PENNYLANE_FIRM_API_URL}/companies',
                            headers=_headers(token),
                            params={'page': 1, 'per_page': 1}, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            if not isinstance(data, dict):
                data = {}
            total = data.get('total_items') or 0
            return {'ok': True,
                    'message': f'Connexion Firm réussie — {total} société(s) couverte(s).',
                    'societe': f'{total} société(s) du cabinet (token Firm)',
                    'siret': '',
                    'societes': total}
        elif resp.status_code == 401:
            return {'ok': False, 'message': 'Token Firm invalide (401 Unauthorized).'}
        elif resp.status_code == 403:
            return {'ok': False, 'message': 'Accès refusé (403) : le token Firm doit avoir le scope companies:readonly.'}
        else:
            return {'ok': False, 'message': f'Erreur API Firm ({resp.status_code}) : {resp.text[:200]}'}
    except requests.exceptions.Timeout:
        return {'ok': False, 'message': 'Délai dépassé : API Pennylane injoignable.'}
    except Exception as e:
        logger.error(f'Test connexion Pennylane Firm: {e}')
        return {'ok': False, 'message': f'Erreur: {str(e)}'}


def _paginated_get(path: str, params: dict = None, token: str = None,
                   max_pages: int = 60, company_id: str = None) -> list:
    """Récupère tous les éléments d'un endpoint paginé (cursor-based).
    Avec un token Firm, `company_id` est envoyé dans l'en-tête X-Company-Id."""
    token = (token or get_pennylane_effective_token()).strip()
    if not token:
        return []
    params = dict(params or {})
    results = []
    for _ in range(max_pages):
        resp = None
        for attempt in range(3):  # retry sur 429/5xx (erreur silencieuse = données tronquées)
            try:
                resp = requests.get(_api_url(path), headers=_headers(token, company_id=company_id),
                                    params=params, timeout=20)
            except Exception as e:
                logger.error(f'Pennylane GET {path}: {e}')
                break
            if resp.status_code == 200:
                break
            if resp.status_code == 429 or resp.status_code >= 500:
                import time as _time
                _time.sleep(2 * (attempt + 1))
                continue
            break
        if resp is None or resp.status_code != 200:
            logger.warning(f'Pennylane GET {path} -> {getattr(resp, "status_code", "?")}: '
                           f'{getattr(resp, "text", "")[:200]}')
            break
        data = resp.json()
        key = None
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, list):
                    key = k
                    break
        if key:
            results.extend(data.get(key, []))
        # Pagination : Pennylane renvoie `has_more` + `next_cursor` au niveau RACINE
        next_cursor = None
        if isinstance(data, dict):
            pagination = data.get('pagination') or {}
            next_cursor = pagination.get('next_cursor') or data.get('next_cursor')
            has_more = data.get('has_more')
            if has_more is False:
                next_cursor = None
        if next_cursor:
            params['cursor'] = next_cursor
        else:
            break
    return results


def get_customer_invoices(token: str = None, limit: int = 50) -> list:
    invoices = _paginated_get('customer_invoices', params={'limit': limit}, token=token)
    return [{
        'id': inv.get('id'),
        'numero': inv.get('invoice_number') or inv.get('invoice_number_formatted') or '',
        'client': (inv.get('customer') or {}).get('name', ''),
        'montant_ht': inv.get('total_without_tax'),
        'montant_ttc': inv.get('total_with_tax'),
        'statut': inv.get('status') or inv.get('invoice_status') or '',
        'date': inv.get('date'),
        'devise': inv.get('currency') or 'EUR',
    } for inv in invoices]


def get_supplier_invoices(token: str = None, limit: int = 50) -> list:
    invoices = _paginated_get('supplier_invoices', params={'limit': limit}, token=token)
    return [{
        'id': inv.get('id'),
        'numero': inv.get('invoice_number') or '',
        'fournisseur': (inv.get('supplier') or {}).get('name', ''),
        'montant_ht': inv.get('total_without_tax'),
        'montant_ttc': inv.get('total_with_tax'),
        'statut': inv.get('accounting_status') or inv.get('payment_status') or '',
        'date': inv.get('date'),
    } for inv in invoices]


def get_ledger_entries(token: str = None, limit: int = 50) -> list:
    entries = _paginated_get('ledger_entries', params={'limit': limit}, token=token)
    return [{
        'id': e.get('id'),
        'date': e.get('date'),
        'libelle': e.get('label') or '',
        'montant_debit': e.get('amount') if (e.get('direction') or '').lower() == 'debit' else 0,
        'montant_credit': e.get('amount') if (e.get('direction') or '').lower() == 'credit' else 0,
        'compte': (e.get('ledger_account') or {}).get('label', ''),
    } for e in entries]


def get_transactions(token: str = None, limit: int = 50) -> list:
    txs = _paginated_get('transactions', params={'limit': limit}, token=token)
    return [{
        'id': t.get('id'),
        'date': t.get('transaction_date') or t.get('date'),
        'libelle': t.get('label') or '',
        'montant': t.get('amount'),
        'statut': 'unaffected' if t.get('attachment_required') in (True, 'true') else 'affected',
        'attachment_required': t.get('attachment_required'),
    } for t in txs]


def _list_companies_firm(token: str) -> list:
    """Liste les sociétés du cabinet via l'API Firm (pagination page/per_page)."""
    out = []
    page = 1
    while page <= 100:
        try:
            resp = requests.get(f'{PENNYLANE_FIRM_API_URL}/companies',
                                headers=_headers(token),
                                params={'page': page, 'per_page': 1000}, timeout=20)
        except Exception as e:
            logger.error(f'Pennylane Firm GET companies: {e}')
            break
        if resp.status_code != 200:
            logger.warning(f'Pennylane Firm GET companies -> {resp.status_code}: {resp.text[:200]}')
            break
        data = resp.json()
        if not isinstance(data, dict):
            data = {}
        items = data.get('items') or []
        out.extend(items)
        total_pages = data.get('total_pages') or 1
        if page >= total_pages or not items:
            break
        page += 1
    return out


def list_companies(token: str = None) -> list:
    """Liste les companies (dossiers) visibles par ce token.
    Token Firm -> API Firm (tout le portefeuille) ; sinon Company API v2."""
    token = (token or get_pennylane_effective_token()).strip()
    if not token:
        return []
    firm_tok = get_pennylane_firm_token()
    if firm_tok and token == firm_tok:
        return _list_companies_firm(token)
    return _paginated_get('companies', params={'limit': 100}, token=token)


def _norm_name(s) -> str:
    """Normalise un nom pour le matching : minuscules, sans accents/ponctuation."""
    import re as _re
    import unicodedata as _ud
    s = (s or '').strip().lower()
    s = _ud.normalize('NFKD', s)
    s = ''.join(c for c in s if not _ud.combining(c))
    s = _re.sub(r'[^a-z0-9]+', ' ', s).strip()
    return s


def resolve_company_for_dossier(dossier, token: str = None) -> dict:
    """Retrouve AUTOMATIQUEMENT le company ID Pennylane d'un dossier.

    Ordre de résolution :
      1. token du dossier -> GET /companies -> match par nom (exact puis inclusif)
      2. token du dossier -> si /companies renvoie UNE seule company -> la prendre
         (token dédié au dossier = cette company)
      3. token du dossier -> GET /me -> company.id (token rattaché à une company)
      4. token global du cabinet -> GET /companies -> match par nom
    Ne logge JAMAIS le token.
    Retour : {'ok', 'company_id', 'company_name', 'via', 'message'}
    """
    tok_dossier = (getattr(dossier, 'pennylane_api_token', None) or '').strip()
    token = (token or tok_dossier or get_pennylane_effective_token()).strip()
    if not token:
        return {'ok': False, 'message': 'Aucun token API (ni sur le dossier, ni global).'}

    nom_d = _norm_name(getattr(dossier, 'intitule', ''))
    num_d = _norm_name(getattr(dossier, 'numero_dossier', ''))

    def _match(companies):
        for c in companies:  # 1. match exact sur l'intitulé
            if nom_d and _norm_name(c.get('name')) == nom_d:
                return c
        for c in companies:  # 2. inclusion : "dms permis" dans "dms permis sarl"
            cn = _norm_name(c.get('name'))
            if nom_d and (nom_d in cn or cn in nom_d):
                return c
        for c in companies:  # 3. numéro de dossier (ex. "DMS PERMIS")
            cn = _norm_name(c.get('name'))
            if num_d and (cn == num_d or num_d in cn):
                return c
        return None

    dedicated = bool(tok_dossier) and token == tok_dossier
    companies = []
    try:
        companies = list_companies(token=token)
    except Exception as e:
        logger.warning(f'list_companies failed: {e}')

    if companies:
        c = _match(companies)
        if c:
            return {'ok': True, 'company_id': str(c.get('id')), 'company_name': c.get('name'),
                    'via': 'companies:match'}
        if dedicated and len(companies) == 1:
            c = companies[0]
            return {'ok': True, 'company_id': str(c.get('id')), 'company_name': c.get('name'),
                    'via': 'companies:unique'}

    # Fallback GET /me : token rattaché à une seule company
    try:
        resp = requests.get(_api_url('me'), headers=_headers(token), timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            comp = data.get('company', {}) if isinstance(data, dict) else {}
            cid = comp.get('id')
            if cid:
                return {'ok': True, 'company_id': str(cid), 'company_name': comp.get('name'),
                        'via': 'me'}
            u = data.get('user') or {}
            if u.get('company_id'):
                return {'ok': True, 'company_id': str(u['company_id']),
                        'company_name': u.get('company_name'), 'via': 'me:user'}
        elif resp.status_code == 401:
            return {'ok': False, 'message': 'Token invalide (401 Unauthorized).'}
    except Exception as e:
        logger.warning(f'/me fallback failed: {e}')

    if companies:
        return {'ok': False,
                'message': f'Company introuvable parmi {len(companies)} (match par nom échoué).'}
    return {'ok': False, 'message': 'Aucune company accessible avec ce token (vérifiez le token et ses scopes).'}


def get_customers(token: str = None, limit: int = 200) -> list:
    return _paginated_get('customers', params={'limit': limit}, token=token)


def sync_dossiers_pennylane(token: str = None) -> dict:
    from app import db
    from app.models import Dossier
    token = (token or get_pennylane_effective_token()).strip()
    if not token:
        return {'ok': False, 'message': 'Token non configuré.'}
    try:
        firm_tok = get_pennylane_firm_token()
        if firm_tok and token == firm_tok:
            customers = list_companies(token=token)
        else:
            customers = get_customers(token=token)
        dossiers = Dossier.query.all()
        associe = 0
        for d in dossiers:
            if d.pennylane_customer_id and d.pennylane_api_token:
                continue
            nom = (d.intitule or '').strip().lower()
            siret = (getattr(d, 'siret', None) or '').strip()
            siren = (getattr(d, 'siren', None) or '').strip()
            for c in customers:
                cid = str(c.get('id', ''))
                cname = (c.get('name') or '').strip().lower()
                csiret = (c.get('siret') or '').strip()
                csiren = (c.get('siren') or '').strip()
                match_siret = bool(
                    (siret and csiret and siret == csiret)
                    or (siren and csiren and siren == csiren)
                    or (siren and csiret and csiret.startswith(siren))
                    or (siret and csiren and siret.startswith(csiren)))
                if match_siret or (nom and cname and nom == cname):
                    d.pennylane_customer_id = cid
                    associe += 1
                    break
        db.session.commit()
        return {'ok': True, 'message': f'{associe} dossier(s) associé(s).'}
    except Exception as e:
        logger.error(f'sync_dossiers_pennylane: {e}')
        return {'ok': False, 'message': str(e)}


def _to_float(v):
    if v is None or v == '':
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _pl_montant(d: dict, *keys):
    """Premier montant numérique trouvé parmi les champs donnés.

    L'API v2 Pennylane renvoie les montants TTC dans `amount` (les champs
    total_with_tax/total_without_tax n'existent pas ou sont vides selon
    l'endpoint) — on teste plusieurs noms pour rester robuste.
    """
    for k in keys:
        f = _to_float(d.get(k))
        if f is not None:
            return f
    return None


def traduire_statut_pl(statut_raw: str, item_type: str = 'facture_vente') -> str:
    """Traduit le statut brut Pennylane en français (Traité / À traiter / Archivé).

    3 statuts uniquement (décision métier 2026-09) : À traiter, Traité, Archivé.
    L'ancien statut "Pré-traité" est supprimé et compté comme "À traiter".

    Ventes (customer_invoices) : champ `status`
    Achats (supplier_invoices) : champ `accounting_status`
    Banque (transactions)       : inféré (attachment_required → unaffected)
    """
    status = (statut_raw or '').strip().lower()
    if not status:
        return '—'

    # Banque (transactions)
    if item_type == 'transaction':
        mapping = {
            # API INTERNE (accountants/transactions) : les 5 statuts de l'UI
            # (chunk Transactions-Qd-OJqI2.js : scope à traiter = les 3 premiers)
            'accounting_needed': 'À traiter',
            'waiting_details': 'À traiter',
            'validation_needed': 'À traiter',
            'complete': 'Traité',
            'archived': 'Archivé',
            # API externe (fallback) : statut inféré
            'unaffected': 'À traiter',
            'partially_affected': 'À traiter',
            'affected': 'Traité',
            'marked_as_unexpected': 'Marqué',
        }
        return mapping.get(status, status.replace('_', ' ').title())

    # Factures clients (ventes)
    # IMPORTANT : sur Pennylane, le statut "Traitée" = facture comptabilisée (ledger_entry).
    # Le champ API `status` est un statut de cycle de vie (paid/late/archived...).
    # Mapping UI réel (validé 2026-09-10) : l'UI compte « Traité » = `complete`
    # UNIQUEMENT ; les `archived` vont dans l'onglet Archivé (jamais Traité) ;
    # validation_needed/entry (imports FEC/liasse) = À traiter.
    if item_type == 'facture_vente':
        if status == 'archived':
            return 'Archivé'
        if status in ('incomplete', 'validation_needed', 'entry'):
            return 'À traiter'
        elif status in ('draft', 'to_be_sent', 'sent', 'pending', 'overdue_invoice'):
            return 'À traiter'
        # paid, late, upcoming, credit_note, partially_paid, completed, cancelled, void, refunded
        # → toutes considérées comme TRAITÉES (factures comptabilisées)
        return 'Traité'

    # Factures fournisseurs (achats) — champ `accounting_status`
    if item_type == 'facture_achat':
        if status == 'archived':
            return 'Archivé'
        elif status in ('complete', 'paid', 'approved', 'affected'):
            return 'Traité'
        elif status in ('validation_needed', 'to_be_processed', 'pending_approval',
                        'draft', 'pending', 'unpaid', 'unaffected'):
            return 'À traiter'
        elif status in ('cancelled', 'void'):
            return 'Annulé'
        return status.replace('_', ' ').title()

    return status.replace('_', ' ').title()


def _fetch_internal_payroll(company_id, per_page=200, max_pages=4):
    """Sonde le journal de paie via l'API INTERNE Pennylane (cookies web).

    Endpoints essayes dans l'ordre (le 1er qui repond 200 avec une liste gagne) :
      /companies/<id>/accountants/payroll_entries
      /companies/<id>/accountants/payrolls
      /companies/<id>/payroll_entries
    Chaque entree contient normalement un mois/date de paie. On ne retourne que
    des periodes identifiables (annee + mois) — aucune ecriture en base ici.
    Retourne [] si cookies absents / endpoint inconnu / aucune donnee.
    """
    out = []
    try:
        from app.integrations import pennylane_web as _plw
        _plw._load_from_db()
        _ck = _plw._parse_cookie_header(_plw._pl_session_cookies or '')
        if not _ck:
            return out
        _hj = {'accept': 'application/json', 'user-agent': 'Mozilla/5.0',
               'x-reseller': 'pennylane'}
        paths = [
            f'https://app.pennylane.com/companies/{company_id}/accountants/payroll_entries',
            f'https://app.pennylane.com/companies/{company_id}/accountants/payrolls',
            f'https://app.pennylane.com/companies/{company_id}/payroll_entries',
        ]
        for url in paths:
            got = []
            try:
                rr = requests.get(f'{url}?per_page={per_page}', headers=_hj,
                                  cookies=_ck, timeout=20)
                if rr.status_code != 200:
                    continue
                body = rr.json()
                lst = (body.get('payroll_entries') or body.get('payrolls')
                       or body.get('entries') or body.get('data') or [])
                if not isinstance(lst, list):
                    continue
                for p in lst:
                    if not isinstance(p, dict):
                        continue
                    y = mo = None
                    for ky in ('period', 'month', 'date', 'payroll_date', 'paid_at'):
                        v = p.get(ky)
                        if isinstance(v, str) and len(v) >= 7 and v[4] == '-':
                            y, mo = int(v[:4]), int(v[5:7]); break
                    if not y or not mo:
                        continue
                    got.append({
                        'annee': y, 'mois': mo,
                        'id': str(p.get('id') or ''),
                        'libelle': (p.get('label') or p.get('reference') or '')[:120],
                        'montant': _pl_montant(p, 'total', 'amount', 'gross_amount', 'net_amount'),
                        'statut': (p.get('status') or ''),
                        'source': url.rsplit('/', 1)[-1],
                    })
                if got:
                    out = got
                    logger.info(f'_fetch_internal_payroll OK via {url.rsplit("/", 1)[-1]} ({len(got)} periodes)')
                    break
            except Exception:
                continue
    except Exception as e:
        logger.warning(f'_fetch_internal_payroll: {e}')
    return out


def _fetch_internal_transactions(company_id, per_page=500, max_pages=8):
    """Télécharge TOUTES les transactions via l'API INTERNE Pennylane (cookies web).

    L'API externe ne connait pas le statut réel ; l'endpoint interne
    /companies/<id>/accountants/transactions expose le champ `status`
    ('accounting_needed' = À traiter, 'complete' = Traité) — match exact
    avec les compteurs de l'UI Pennylane (Pro Store : 152 / 1026).
    Retourne [] si les cookies ne sont pas disponibles.
    """
    out = []
    try:
        from app.integrations import pennylane_web as _plw
        _plw._load_from_db()
        _ck = _plw._parse_cookie_header(_plw._pl_session_cookies or '')
        if not _ck:
            return out
        _hj = {'accept': 'application/json', 'user-agent': 'Mozilla/5.0',
               'x-reseller': 'pennylane'}
        seen = set()
        for pg in range(1, max_pages + 1):
            rr = requests.get(
                f'https://app.pennylane.com/companies/{company_id}/accountants/transactions'
                f'?page={pg}&per_page={per_page}',
                headers=_hj, cookies=_ck, timeout=30)
            if rr.status_code != 200:
                break
            lst = rr.json().get('transactions') or []
            for t in lst:
                if t.get('id') not in seen:
                    seen.add(t.get('id'))
                    out.append(t)
            if len(lst) < per_page:
                break
    except Exception as e:
        logger.warning(f'_fetch_internal_transactions: {e}')
        return []
    return out


def _fetch_accountant_customer_invoices(company_id, per_page=300, max_pages=6):
    """Télécharge les factures VENTES via l'API INTERNE comptable Pennylane.

    Endpoint réellement utilisé par la page « Ventes » de l'UI comptable :
    /companies/<id>/accountants/customer_invoices?per_page=300&page=N&sort=-date
    → 823 items (712 web_accountant_invoicing + 111 fec « Import comptable »),
    statuts officiels UI : complete / archived / validation_needed / entry.
    C'est LA source unifiée : contient TOUT (externe + imports FEC),
    dont FAC202601952. Compteur UI = count_summary?period=2026 → 776.
    PAS de dédup : l'UI compte brut (776 = total liste 2026).
    Retourne [] si les cookies ne sont pas disponibles.
    """
    out = []
    try:
        from app.integrations import pennylane_web as _plw
        _plw._load_from_db()
        _ck = _plw._parse_cookie_header(_plw._pl_session_cookies or '')
        if not _ck:
            return out
        _hj = {'accept': 'application/json', 'user-agent': 'Mozilla/5.0',
               'x-reseller': 'pennylane'}
        _year = str(datetime.utcnow().year)
        # Filtre dates au FORMAT UI (JSON, cf. referer page accountants/invoices) :
        # sans lui, l'endpoint ne renvoie que les items hors période (liasse 2025).
        _fltr = _json.dumps(
            [{'field': 'date', 'operator': 'between',
              'value': [f'{_year}-01-01', f'{_year}-12-31']}],
            separators=(',', ':'))
        seen_ids = set()
        for pg in range(1, max_pages + 1):
            rr = requests.get(
                f'https://app.pennylane.com/companies/{company_id}/'
                f'accountants/customer_invoices',
                params={'page': pg, 'per_page': per_page, 'sort': '-date',
                        'filter': _fltr},
                headers=_hj, cookies=_ck, timeout=30)
            if rr.status_code != 200:
                break
            data = rr.json() or {}
            lst = data.get('invoices') or data.get('customer_invoices') or []
            for t in lst:
                _tid = t.get('id')
                if _tid is not None:
                    if _tid in seen_ids:
                        continue
                    seen_ids.add(_tid)
                # filtre période = année civile courante (période UI)
                _d = str(t.get('date') or '')
                if _d and not _d.startswith(_year):
                    continue
                # PAS de transformation des statuts : les statuts BRUTS
                # (complete/archived/validation_needed/entry) sont transmis
                # tels quels à traduire_statut_pl qui applique le mapping UI :
                #   complete          -> Traité
                #   archived          -> Archivé (onglet dédié, JAMAIS À traiter)
                #   validation_needed/entry -> À traiter
                # montants : aligner sur les clés attendues par _pl_montant
                if t.get('total_with_tax') is None and t.get('amount') is not None:
                    t['total_with_tax'] = t['amount']
                t['_source'] = t.get('source') or ''
                out.append(t)
            pag = data.get('pagination') or {}
            if not lst or not pag.get('hasNextPage', len(lst) >= per_page):
                break
    except Exception as e:
        logger.warning(f'_fetch_accountant_customer_invoices: {e}')
        return []
    return out


def est_pl_traite(statut_raw: str, item_type: str = 'facture_vente') -> bool:
    """Un item est-il explicitement marqué comme traité côté Pennylane ?"""
    fr = traduire_statut_pl(statut_raw, item_type)
    return fr in ('Traité', 'Avoir', 'Archivé')


def est_pl_a_traiter(statut_raw: str, item_type: str = 'facture_vente') -> bool:
    """Un item nécessite-t-il une action ?
    Retourne True pour À traiter (y compris ex-Prétraité) ou statut inconnu (sécurité : on prévient par défaut)."""
    fr = traduire_statut_pl(statut_raw, item_type)
    if fr == '—':
        return True  # statut inconnu = à traiter par sécurité
    return fr == 'À traiter'

def _detecter_nouveaux_items(dossier, invs, sinvs, txs) -> list:
    """Compare les items reçus avec la table pennylane_items.
    - Nouveau item → inséré en DB avec api_statut + statut 'a_traiter'.
    - Item connu → mis à jour.
    - Seuls les items NON explicitement traités côté Pennylane sont retournés comme nouveaux.
    """
    from app import db
    from app.models import PennylaneItem

    nouveaux = []
    all_rows = PennylaneItem.query.filter_by(dossier_id=dossier.id).all()
    existing = {(it.item_type, it.item_id): it for it in all_rows}
    dirty = False

    def _process(item_type, items, ref_keys, montant_key, date_keys, status_key='status'):
        nonlocal dirty
        for it in items or []:
            iid = str(it.get('id') or '')
            if not iid:
                continue
            ref = ''
            for k in ref_keys:
                if it.get(k):
                    ref = str(it[k])
                    break
            montant = _to_float(it.get(montant_key))
            date_item = ''
            for k in date_keys:
                if it.get(k):
                    date_item = str(it[k])
                    break
            api_statut = str(it.get(status_key) or '').strip()
            row = existing.get((item_type, iid))
            if row is None:
                initial_statut = 'traite' if est_pl_traite(api_statut, item_type) else 'a_traiter'
                row = PennylaneItem(
                    dossier_id=dossier.id, item_type=item_type, item_id=iid,
                    reference=ref[:120], montant=montant, date_item=date_item[:30],
                    api_statut=api_statut[:30], statut=initial_statut,
                    digest_envoye=(initial_statut == 'traite'),
                )
                db.session.add(row)
                existing[(item_type, iid)] = row
                if not est_pl_traite(api_statut, item_type):
                    nouveaux.append({'type': item_type, 'reference': ref, 'montant': montant, 'date': date_item, 'api_statut': api_statut})
                dirty = True
            else:
                if ref and row.reference != ref[:120]:
                    row.reference = ref[:120]; dirty = True
                if montant is not None and row.montant != montant:
                    row.montant = montant; dirty = True
                if api_statut and row.api_statut != api_statut[:30]:
                    row.api_statut = api_statut[:30]; dirty = True
                if row.statut == 'a_traiter' and api_statut and est_pl_traite(api_statut, item_type):
                    row.statut = 'traite'; dirty = True
                elif row.statut == 'traite' and api_statut and not est_pl_traite(api_statut, item_type):
                    row.statut = 'a_traiter'; dirty = True

    _process('facture_vente', invs, ('invoice_number', 'invoice_number_formatted'), 'total_with_tax', ('date',))
    _process('facture_achat', sinvs, ('invoice_number',), 'total_with_tax', ('date',), status_key='accounting_status')
    # Transactions : si le statut brut est déjà présent (API interne), l'utiliser
    # tel quel ; sinon inférer depuis attachment_required (ancien fallback externe).
    txs_mapped = []
    for t in txs or []:
        t2 = dict(t)
        if not t2.get('status'):
            t2['status'] = 'unaffected' if t.get('attachment_required') in (True, 'true') else 'affected'
        txs_mapped.append(t2)
    _process('transaction', txs_mapped, ('label',), 'amount', ('transaction_date', 'date'))

    if dirty:
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            logger.warning(f'commit pennylane_items: {e}')
    return nouveaux


def _jour_fr_pennylane(valeur) -> str:
    """'2026-11-01' (ou ISO daté) -> '01/11/2026' ; '' si non reconnu."""
    v = str(valeur or '').strip()[:10]
    if len(v) == 10 and v[4] == '-' and v[7] == '-':
        return f"{v[8:10]}/{v[5:7]}/{v[0:4]}"
    return ''


def _intervalle_pennylane(nouveaux: list) -> str:
    """'du 01/11/2026 au 30/11/2026' (ou 'du 01/11/2026') sur les items notifiés."""
    isos = sorted({str(n.get('date') or '').strip()[:10] for n in nouveaux
                   if _jour_fr_pennylane(n.get('date'))})
    if not isos:
        return ''
    debut, fin = _jour_fr_pennylane(isos[0]), _jour_fr_pennylane(isos[-1])
    return f"du {debut}" if debut == fin else f"du {debut} au {fin}"


def _resume_pennylane(nouveaux: list) -> str:
    """Résumé lisible : achats/ventes en tête, puis transactions, puis intervalle de dates."""
    compteur = {'facture_vente': 0, 'facture_achat': 0, 'transaction': 0}
    for n in nouveaux:
        if n.get('type') in compteur:
            compteur[n['type']] += 1

    def _n(nb, mot):
        return f"{nb} {mot}{'s' if nb > 1 else ''}"

    morceaux = []
    docs = []
    if compteur['facture_vente']:
        docs.append(_n(compteur['facture_vente'], 'vente'))
    if compteur['facture_achat']:
        docs.append(_n(compteur['facture_achat'], 'achat'))
    if docs:
        morceaux.append(', '.join(docs) + ' à traiter')
    if compteur['transaction']:
        nb = compteur['transaction']
        morceaux.append(_n(nb, 'transaction') + (' ajoutée' if nb == 1 else ' ajoutées'))
    if not morceaux:
        morceaux.append(_n(len(nouveaux), 'élément') + ' à traiter')
    intervalle = _intervalle_pennylane(nouveaux)
    if intervalle:
        morceaux.append(intervalle)
    return ' · '.join(morceaux)


MAX_NOTIF_TRANSACTIONS_PAR_JOUR = 2  # anti-spam : la synchro tourne toutes les heures


def _notifs_transactions_du_jour(uid) -> int:
    """Notifications Pennylane « transactions » déjà envoyées aujourd'hui (jour de Paris)."""
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    from app.models import Notification
    from app.route_common import borne_utc
    debut = borne_utc(_dt.now(ZoneInfo('Europe/Paris')).date())
    return Notification.query.filter(
        Notification.user_id == uid,
        Notification.type_notification == 'pennylane',
        Notification.message.contains('transaction'),
        Notification.date_envoi >= debut,
    ).count()


def _notifier_nouveaux_items(dossier, nouveaux: list):
    """Notifie manager + collaborateur du dossier : notification in-app + EMAIL.

    L'email (Brevo) est un bonus : s'il échoue, la notification in-app reste
    créée et le flux de synchronisation n'est jamais interrompu.
    Les achats/ventes notifient toujours ; les transactions sont plafonnées à
    MAX_NOTIF_TRANSACTIONS_PAR_JOUR notifications par destinataire et par jour.
    """
    if not nouveaux:
        return
    from app import db
    from app.models import Notification
    eq = getattr(dossier, 'equipe', None)
    manager = getattr(eq, 'manager', None) if eq else None
    collab = getattr(dossier, 'collaborateur', None)
    # Préférence par compte : respecter le choix de ne pas recevoir le flux
    # Pennylane (par défaut les admins en sont exclus).
    destinataires = {}
    for u in (manager, collab):
        if u is not None and u.mail_actif('pennylane'):
            destinataires[u.id] = u
    docs = [n for n in nouveaux if n['type'] in ('facture_vente', 'facture_achat')]
    txs = [n for n in nouveaux if n['type'] == 'transaction']
    try:
        for uid in destinataires:
            quota_tx = _notifs_transactions_du_jour(uid) < MAX_NOTIF_TRANSACTIONS_PAR_JOUR
            lot = docs + (txs if quota_tx else [])
            if not lot:
                continue
            resume = _resume_pennylane(lot)
            db.session.add(Notification(
                user_id=uid,
                message=f"Pennylane — {dossier.numero_dossier} : {resume}",
                type_notification='pennylane'))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        logger.warning(f'notif nouveaux: {e}')

    # Pas d'email immediat : les nouveaux items sont regroupes dans le
    # recapitulatif envoye par envoyer_digest_pennylane() aux heures configurees.


# ---------------------------------------------------------------------------
# Recapitulatif Pennylane : un seul mail par destinataire et par creneau
# (au lieu d'un mail a chaque detection). Creneaux reglables dans Parametres.
# ---------------------------------------------------------------------------
DIGEST_CLE = 'PENNYLANE_DIGEST_HEURES'
DIGEST_HEURES_DEFAUT = (9, 13, 17)
DIGEST_FUSEAU = 'Europe/Paris'


def normaliser_heures_digest(valeur) -> str:
    """'17, 9,13' -> '9,13,17'. Chaine vide = envoi desactive. Leve ValueError si invalide."""
    texte = '' if valeur is None else str(valeur).strip()
    if not texte:
        return ''
    heures = set()
    for morceau in texte.split(','):
        morceau = morceau.strip()
        if not morceau.isdigit() or not 0 <= int(morceau) <= 23:
            raise ValueError('Heure invalide : indiquez des heures entre 0 et 23, separees par des virgules (ex : 9,13,17).')
        heures.add(int(morceau))
    return ','.join(str(h) for h in sorted(heures))


def get_digest_heures() -> list:
    """Heures d'envoi configurees (heure de Paris). Liste vide = envoi desactive."""
    from app.models import AppSetting
    setting = AppSetting.query.filter_by(cle=DIGEST_CLE).first()
    if setting is None:
        return list(DIGEST_HEURES_DEFAUT)
    try:
        texte = normaliser_heures_digest(setting.valeur)
    except ValueError:
        return list(DIGEST_HEURES_DEFAUT)
    return [int(h) for h in texte.split(',') if h]


def envoyer_digest_pennylane(force: bool = False) -> dict:
    """Envoie le recapitulatif des nouveaux documents non encore notifies par mail.

    Appele chaque heure par le scheduler : n'envoie que si l'heure courante (Paris)
    fait partie des creneaux configurés, sauf si force=True.
    Un seul mail par destinataire (manager + collaborateur) et par creneau.
    Un item est marque digest_envoye des qu'au moins un destinataire a recu le mail.
    """
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    from app import db
    from app.models import Dossier, PennylaneItem, User
    from app.integrations.brevo import send_pennylane_digest_email_brevo

    heures = get_digest_heures()
    maintenant = _dt.now(ZoneInfo(DIGEST_FUSEAU))
    if not force and maintenant.hour not in heures:
        return {'ok': True, 'skipped': True, 'sent': 0, 'items': 0}

    en_attente = (PennylaneItem.query.filter_by(digest_envoye=False)
                  .order_by(PennylaneItem.dossier_id, PennylaneItem.id).all())
    if not en_attente:
        return {'ok': True, 'skipped': False, 'sent': 0, 'items': 0}

    dossiers = {}
    users = {}
    cibles = {}    # item.id -> set(user_id) joignables par email
    par_user = {}  # user_id -> {dossier_id: [items]}
    for it in en_attente:
        if it.dossier_id not in dossiers:
            dossiers[it.dossier_id] = db.session.get(Dossier, it.dossier_id)
        d = dossiers[it.dossier_id]
        cibles[it.id] = set()
        if d is None:
            continue
        eq = getattr(d, 'equipe', None)
        manager = getattr(eq, 'manager', None) if eq else None
        collab = getattr(d, 'collaborateur', None)
        for u in (manager, collab):
            if u and u.email and u.mail_actif('pennylane'):
                users[u.id] = u
                cibles[it.id].add(u.id)
                par_user.setdefault(u.id, {}).setdefault(d.id, []).append(it)

    creneau = f"{maintenant.hour:02d}h"
    reussis = set()
    mails = 0
    for uid, par_dossier in par_user.items():
        liste = [(dossiers[did], items) for did, items in sorted(par_dossier.items())]
        try:
            if send_pennylane_digest_email_brevo(users[uid], liste, creneau):
                reussis.add(uid)
                mails += 1
            else:
                logger.warning(f'digest Pennylane: envoi refuse pour user {uid}')
        except Exception as e:
            logger.warning(f'digest Pennylane user {uid}: {e}')

    marques = 0
    for it in en_attente:
        if not cibles[it.id] or cibles[it.id] & reussis:
            it.digest_envoye = True
            marques += 1
    db.session.commit()
    logger.info(f'digest Pennylane {creneau}: {mails} mail(s), {marques}/{len(en_attente)} item(s) marques')
    return {'ok': True, 'skipped': False, 'sent': mails, 'items': len(en_attente)}


def get_dossier_pennylane_data(dossier, token: str = None, force_refresh: bool = False) -> dict:
    from app import db
    from app.models import PennylaneItem

    # Stale-while-revalidate : servir le cache IMMÉDIATEMENT (même expiré),
    # rafraîchir en arrière-plan si expiré. Page toujours rapide.
    if not force_refresh and token is None:
        cached, fresh = _cache_load(dossier.id)
        if cached is not None:
            if not fresh:
                _refresh_in_background(dossier.id)
            return cached

    tok_dossier = (getattr(dossier, 'pennylane_api_token', None) or '').strip()
    firm_tok = get_pennylane_firm_token()
    token = (token or tok_dossier or firm_tok or get_pennylane_token()).strip()
    customer_id = getattr(dossier, 'pennylane_customer_id', None)
    if not token:
        return {'ok': False, 'message': 'Token non configuré.',
                'factures': [], 'factures_fournisseurs': [], 'transactions': [],
                'nouveaux': [], 'resume_nouveaux': '', 'source_token': None}

    has_dossier_token = bool(tok_dossier)
    is_firm = bool(firm_tok) and token == firm_tok
    # Garde-fou : si un token de dossier est posé mais ne couvre PAS la company
    # liée (ex. Pro Store relié à la company du vrai Pro Store alors que le token
    # du dossier appartient à une autre société), l'API ignore silencieusement le
    # filtre company_id et renvoie les données de la MAUVAISE société. On détecte
    # le mismatch et on bascule sur le token global du cabinet.
    # (source : incident PROST 09.09.2026 — données Impermisol sur le dossier Pro Store)
    if has_dossier_token and customer_id:
        try:
            covered = {str(c.get('id')) for c in list_companies(token=token)}
            if covered and str(customer_id).strip() not in covered:
                global_tok = get_pennylane_effective_token()
                if global_tok and global_tok != token:
                    logger.warning(
                        f'dossier {dossier.id}: token dédié ne couvre pas la company '
                        f'{customer_id} -> bascule sur le token global du cabinet')
                    token = global_tok
                    has_dossier_token = False
                    is_firm = bool(firm_tok) and token == firm_tok
        except Exception as e:
            logger.warning(f'dossier {dossier.id}: vérif couverture token: {e}')
    result = {'ok': True, 'factures': [], 'transactions': [], 'factures_fournisseurs': [],
              'nouveaux': [], 'resume_nouveaux': '',
              'source_token': 'dossier' if has_dossier_token else ('firm' if is_firm else 'global')}

    try:
        # Auto-résolution du company_id si absent : même mécanisme que la synchro
        # checklist (list_companies + match nom + fallback /me) — cf. demande Aziz :
        # "dès que j'ajoute l'API au dossier, tout se branche tout seul".
        if (has_dossier_token or is_firm) and not customer_id:
            try:
                res_auto = resolve_company_for_dossier(dossier, token=token)
                if res_auto.get('ok'):
                    dossier.pennylane_customer_id = str(res_auto['company_id'])
                    db.session.commit()
                    customer_id = str(res_auto['company_id'])
                    logger.info(f"auto-assoc dossier {dossier.id} -> company "
                                f"{customer_id} via {res_auto.get('via')}")
            except Exception as e:
                logger.warning(f'auto-assoc dossier {dossier.id}: {e}')

        invs_params = {'limit': 100}
        if customer_id:
            # API v2 : filtre par COMPANY du dossier (customer_id v2 = le CLIENT, pas le dossier)
            invs_params['company_id'] = customer_id
        invs = _paginated_get('customer_invoices', params=invs_params, token=token,
                              company_id=customer_id if is_firm else None)

        # VENTES via API INTERNE comptable (cookies) : endpoint UI réel
        # /accountants/customer_invoices — contient TOUT (externe + imports
        # FEC), statuts officiels UI, dédup par numéro, filtre année civile.
        # Fallback : si pas de cookies ou erreur → fetch API externe classique.
        try:
            _ainvs = _fetch_accountant_customer_invoices(customer_id) if customer_id else []
            if _ainvs:
                invs = _ainvs
                result['invoices_source'] = 'accountants_internal'
                result['internal_invoices_added'] = len(_ainvs)
            else:
                logger.info('ventes: fallback API externe (pas de cookies internes)')
        except Exception as _me:
            logger.warning(f'ventes interne: {_me}')

        result['factures'] = [{
            'id': i.get('id'), 'numero': i.get('invoice_number') or i.get('invoice_number_formatted') or '',
            'montant_ht': _pl_montant(i, 'total_without_tax', 'amount_without_tax', 'amount_ht'),
            'montant_ttc': _pl_montant(i, 'total_with_tax', 'amount', 'amount_with_tax', 'amount_ttc'),
            'statut': i.get('status') or '', 'statut_fr': traduire_statut_pl(i.get('status') or '', 'facture_vente'),
            'date': i.get('date'),
        } for i in invs]

        try:
            sinvs_params = {'limit': 100}
            if customer_id:
                sinvs_params['company_id'] = customer_id
            sinvs = _paginated_get('supplier_invoices', params=sinvs_params, token=token,
                                   company_id=customer_id if is_firm else None)
            result['factures_fournisseurs'] = [{
                'id': s.get('id'), 'numero': s.get('invoice_number') or s.get('supplier_invoice_number') or s.get('reference') or '',
                'montant_ttc': _pl_montant(s, 'total_with_tax', 'amount', 'amount_with_tax'),
                'statut': s.get('accounting_status') or '',
                'statut_fr': traduire_statut_pl(s.get('accounting_status') or '', 'facture_achat'),
                'date': s.get('date'),
            } for s in sinvs]
        except Exception as e:
            logger.warning(f'supplier_invoices: {e}')
            result['factures_fournisseurs'] = []
            sinvs = []

        try:
            # API INTERNE (cookies) : champ `status` officiel de l'UI
            # ('accounting_needed' = À traiter, 'complete' = Traité).
            # Match exact Pro Store : 152 à traiter / 1026 traitées.
            itxs = _fetch_internal_transactions(customer_id) if customer_id else []
            if itxs:
                txs = itxs
                result['transactions'] = [{
                    'id': t.get('id'), 'date': t.get('date'),
                    'libelle': (t.get('label') or '').replace('\n', ' ')[:200],
                    'montant': _pl_montant(t, 'amount', 'currency_amount', 'gross_amount'),
                    'statut': t.get('status') or '',
                    'statut_fr': traduire_statut_pl(t.get('status') or '', 'transaction'),
                } for t in txs]
            else:
                # FALLBACK API externe (pas de cookies ou erreur) : statut inféré
                txs_params = {'limit': 100}
                if customer_id:
                    txs_params['company_id'] = customer_id
                txs = _paginated_get('transactions', params=txs_params, token=token,
                                     company_id=customer_id if is_firm else None)
                result['transactions'] = [{
                    'id': t.get('id'), 'date': t.get('transaction_date') or t.get('date'),
                    'libelle': t.get('label') or '', 'montant': _pl_montant(t, 'amount', 'amount_with_tax', 'value'),
                    'statut': 'affected' if (t.get('categories') or []) else 'unaffected',
                    'statut_fr': traduire_statut_pl(
                        'affected' if (t.get('categories') or []) else 'unaffected',
                        'transaction'),
                } for t in txs]
        except Exception as e:
            logger.warning(f'transactions: {e}')
            result['transactions'] = []
            txs = []

        # Detection nouveaux items
        nouveaux = _detecter_nouveaux_items(dossier, invs, sinvs, txs)
        if nouveaux:
            _notifier_nouveaux_items(dossier, nouveaux)
            result['nouveaux'] = nouveaux
            parts = []
            if sum(1 for n in nouveaux if n['type'] == 'facture_vente'): parts.append(f"{sum(1 for n in nouveaux if n['type'] == 'facture_vente')} vente(s)")
            if sum(1 for n in nouveaux if n['type'] == 'facture_achat'): parts.append(f"{sum(1 for n in nouveaux if n['type'] == 'facture_achat')} achat(s)")
            if sum(1 for n in nouveaux if n['type'] == 'transaction'): parts.append(f"{sum(1 for n in nouveaux if n['type'] == 'transaction')} transaction(s)")
            result['resume_nouveaux'] = ' + '.join(parts)

        # Statut de traitement : dérivé du STATUT PENNYLANE (source de vérité),
        # avec possibilité de surcharge manuelle (traite/ignore) enregistrée en DB.
        tracked = {(it.item_type, it.item_id): it for it in PennylaneItem.query.filter_by(dossier_id=dossier.id).all()}

        def _stt(item_type, iid, statut_fr):
            row = tracked.get((item_type, str(iid)))
            if row and row.statut in ('traite', 'ignore'):
                # surcharge manuelle explicite
                return row.statut, row.vu_premiere_fois
            # sinon le statut Pennylane fait foi
            if statut_fr in ('Traité', 'Avoir', 'Annulé'):
                return 'traite', (row.vu_premiere_fois if row else None)
            return 'a_traiter', (row.vu_premiere_fois if row else None)

        for f in result['factures']:
            f['statut_traitement'], f['ajout_date'] = _stt('facture_vente', f['id'], f['statut_fr'])
            f['nouveau'] = f['statut_traitement'] == 'a_traiter'
        for f in result['factures_fournisseurs']:
            f['statut_traitement'], f['ajout_date'] = _stt('facture_achat', f['id'], f['statut_fr'])
            f['nouveau'] = f['statut_traitement'] == 'a_traiter'
        for t in result['transactions']:
            t['statut_traitement'], t['ajout_date'] = _stt('transaction', t['id'], t['statut_fr'])
            t['nouveau'] = t['statut_traitement'] == 'a_traiter'

        # Mise en cache mémoire (TTL 15 min, partagé par les threads du worker)
        # NB: token a été réassigné plus haut, il n'est jamais None ici -> cache inconditionnel
        _cache_save(dossier.id, result)
    except Exception as e:
        logger.error(f'get_dossier_pennylane_data: {e}')
        result['ok'] = False
        result['message'] = str(e)
    return result
