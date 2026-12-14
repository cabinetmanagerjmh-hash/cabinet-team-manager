"""Pont Pennylane — payload d'onboarding et jetons à usage unique (livraison 1).

Aucun appel HTTP ici : mapping pur des champs + stockage en base (AppSetting).
Les routes (app/routes_onboarding.py) exposent ces fonctions via des endpoints.
"""
import json
import secrets
from datetime import datetime, timedelta

from ..onboarding_steps import TYPES_DOSSIER

PENNYLANE_NOUVEAU_DOSSIER_URL = 'https://app.pennylane.com/portfolio/crm/companies/entry'
JETON_TTL_SECONDS = 600
JETON_PREFIX = 'ONBOARDING_PL_PREFILL_'
SETTING_AUTO = 'ONBOARDING_PL_AUTO'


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
