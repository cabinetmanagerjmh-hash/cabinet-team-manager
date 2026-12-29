"""cron — planificateur EXTERNE (GitHub Actions) pour l'offre Render free.

Render endort l'instance après ~15 min sans trafic : le planificateur APScheduler
interne ne tourne presque jamais et la session web Pennylane (cookies) finit par
expirer faute d'appels. Le workflow `.github/workflows/orbit-cron.yml` appelle cet
endpoint toutes les 20 min (7h-22h Paris) pour :

  1. maintenir la session web Pennylane vivante (les cookies roulent) ;
  2. relancer la détection des nouveaux documents si > 2 h ;
  3. relancer la synchro TVA en tâche de fond si > 3 h.

Authentification : en-tête `X-Cron-Token` (ou `?token=`) comparé à la variable
d'environnement `CRON_TOKEN` (Render). Sans `CRON_TOKEN`, tout est refusé.
"""
import hmac
import os
from datetime import datetime, timezone

from flask import jsonify, request

from . import app

_INTERVALLE_DOCS_S = 2 * 3600     # détection nouveaux documents : max 1x / 2 h
_INTERVALLE_TVA_MIN = 180         # synchro TVA : max 1x / 3 h


def _token_valide() -> bool:
    attendu = (os.environ.get('CRON_TOKEN') or '').strip()
    if not attendu:
        return False
    fourni = (request.headers.get('X-Cron-Token') or request.args.get('token') or '').strip()
    return hmac.compare_digest(fourni, attendu)


def _age_secondes_iso(quand) -> float:
    """Âge (s) d'un horodatage ISO (avec ou sans 'Z') ; inf si illisible."""
    try:
        dt = datetime.fromisoformat(str(quand).replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds()
    except Exception:
        return float('inf')


def _age_minutes_tva(quand) -> float:
    """Âge (min) de la trace de dernière synchro TVA ('%d/%m/%Y %H:%M', UTC) ; inf sinon."""
    try:
        dt = datetime.strptime(str(quand), '%d/%m/%Y %H:%M')
        return (datetime.utcnow() - dt).total_seconds() / 60.0
    except Exception:
        return float('inf')


@app.route('/cron/pennylane', methods=['GET', 'POST'])
def cron_pennylane():
    """Ping externe : maintien de session + synchros gated. Idempotent."""
    if not _token_valide():
        return jsonify({'ok': False,
                        'message': 'Token cron invalide ou CRON_TOKEN non défini côté serveur.'}), 403

    rapport = {}

    # 1. Maintien de la session web (obligatoire : sans lui, tout le reste meurt)
    try:
        from app.integrations.pennylane_web import keepalive_session_web
        rapport['session'] = keepalive_session_web()
    except Exception as e:
        app.logger.exception('cron pennylane: keepalive session')
        rapport['session'] = {'ok': False, 'statut': 'erreur', 'message': str(e)[:300]}

    if rapport['session'].get('statut') == 'expiree':
        return jsonify({'ok': True,
                        'message': 'Session expirée — synchros suspendues, recolle les cookies.',
                        **rapport})

    # 2. Détection des nouveaux documents (thread de fond, gate 2 h)
    try:
        from app.integrations.pennylane import (allchk_status, allchk_running,
                                               check_all_dossiers_async)
        etat = allchk_status() or {}
        if not allchk_running(etat=etat) and _age_secondes_iso(etat.get('quand')) > _INTERVALLE_DOCS_S:
            rapport['nouveaux_docs'] = check_all_dossiers_async()
        else:
            rapport['nouveaux_docs'] = {'launched': False,
                                        'message': 'Vérifié récemment ou déjà en cours.'}
    except Exception as e:
        app.logger.warning('cron pennylane: nouveaux docs: %s', e)
        rapport['nouveaux_docs'] = {'launched': False, 'message': str(e)[:300]}

    # 3. Synchro TVA (job de fond, gate 3 h)
    try:
        from app.integrations import pl_sync_job
        from app.integrations.pennylane_web import get_last_sync
        dernier = get_last_sync() or {}
        if _age_minutes_tva(dernier.get('quand')) > _INTERVALLE_TVA_MIN:
            rapport['tva'] = pl_sync_job.start()
        else:
            rapport['tva'] = {'en_cours': False, 'message': 'Synchro TVA récente.'}
    except Exception as e:
        app.logger.warning('cron pennylane: TVA: %s', e)
        rapport['tva'] = {'en_cours': False, 'message': str(e)[:300]}

    return jsonify({'ok': True, **rapport})