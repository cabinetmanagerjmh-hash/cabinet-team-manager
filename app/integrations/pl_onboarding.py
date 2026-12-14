"""Pont Pennylane — payload d'onboarding et jetons à usage unique (livraison 1).

Aucun appel HTTP ici : mapping pur des champs + stockage en base (AppSetting).
Les routes (app/routes_onboarding.py) exposent ces fonctions via des endpoints.
"""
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
