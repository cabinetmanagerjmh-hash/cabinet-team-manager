# -*- coding: utf-8 -*-
"""Création du dossier métier (Dossier) depuis un suivi onboarding.

Quand le pipeline de création est terminé, les informations déjà saisies
(nom, responsables, honoraires, option sociale/juridique) suffisent à créer
un dossier prêt à l'emploi dans JMH Orbit : collaborateur, équipe, régime TVA
par défaut, référents, honoraires mensuels et planification fiscale.
"""
import re
import unicodedata

TVA_FREQUENCE = {
    'mensuel': 'mensuelle',
    'trimestriel': 'trimestrielle',
    'annuel': 'annuelle',
    'exonere': None,
}


def _norm_key(s):
    s = unicodedata.normalize('NFKD', str(s or ''))
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return re.sub(r'[^A-Za-z0-9]+', ' ', s).strip().upper()


def _compact(s):
    return _norm_key(s).replace(' ', '')


def slug_numero(nom, max_len=50):
    base = _norm_key(nom)
    return (base or 'DOSSIER')[:max_len].rstrip()


def resoudre_utilisateur_par_nom(texte, users=None):
    """Retrouve un utilisateur actif par nom complet (ou nom/prénom unique)."""
    from .models import User
    cible = _compact(texte)
    if not cible:
        return None
    users = list(users) if users is not None else User.query.filter_by(actif=True).all()
    matches = [u for u in users
               if _compact(f'{u.prenom or ""} {u.nom or ""}') == cible]
    if len(matches) == 1:
        return matches[0]
    if matches:
        return None
    matches = [u for u in users
               if _compact(u.nom) == cible or _compact(u.prenom) == cible]
    return matches[0] if len(matches) == 1 else None


def _choisir_collaborateur(d, createur, users):
    from . import db
    from .models import User
    for uid in (d.chef_mission_id, d.expert_comptable_id):
        if uid:
            u = db.session.get(User, uid)
            if u is not None:
                return u
    u = resoudre_utilisateur_par_nom(d.collab_comptable, users)
    if u is None:
        u = resoudre_utilisateur_par_nom(d.ec_chef_mission, users)
    if u is None:
        u = createur
    if u is None and users:
        u = users[0]
    return u


def _choisir_resp(d, attr_id, texte, users):
    from . import db
    from .models import User
    uid = getattr(d, attr_id, None)
    if uid:
        u = db.session.get(User, uid)
        if u is not None:
            return u
    return resoudre_utilisateur_par_nom(texte, users)


def creer_ou_lier_dossier(d, createur=None, *, collaborateur=None, social=None,
                          juridique=None, regime_tva='mensuel',
                          date_limite=None, regime_fiscale='IS'):
    """Crée (ou relie) le Dossier correspondant à un OnboardingDossier.

    Retourne (dossier, cree) ; `cree` vaut False si un dossier existant a été
    relié. Les champs absents côté onboarding prennent des valeurs par défaut
    cohérentes avec le reste de l'application.
    """
    from . import db
    from .models import Dossier, OnboardingDossier, User
    from .tva_scheduler import planifier_impots_dossier
    from .social_service import generer_taches_dsn

    if d.dossier_id:
        dossier = db.session.get(Dossier, d.dossier_id)
        if dossier is not None:
            if not dossier.pennylane_customer_id and d.pennylane_customer_id:
                dossier.pennylane_customer_id = str(d.pennylane_customer_id)
                db.session.commit()
            return dossier, False

    intitule = (d.nom_dossier or '').strip()[:200]
    if not intitule:
        raise ValueError("Le nom du dossier est obligatoire.")

    # Rapprochement sûr : société Pennylane déjà connue, ou dossier de même
    # numéro ET même intitulé (jamais un homonyme avec un autre numéro).
    dossier = None
    if d.pennylane_customer_id:
        dossier = Dossier.query.filter_by(
            pennylane_customer_id=str(d.pennylane_customer_id)).first()
    if dossier is None:
        base = slug_numero(intitule)
        candidat = Dossier.query.filter_by(numero_dossier=base).first()
        if candidat is not None and _norm_key(candidat.intitule) == _norm_key(intitule):
            dossier = candidat
    if dossier is not None:
        d.dossier_id = dossier.id
        if not dossier.pennylane_customer_id and d.pennylane_customer_id:
            dossier.pennylane_customer_id = str(d.pennylane_customer_id)
        db.session.commit()
        return dossier, False

    users = User.query.filter_by(actif=True).order_by(User.prenom, User.nom).all()
    collab = collaborateur or _choisir_collaborateur(d, createur, users)
    resp_social = None
    if d.social or social is not None:
        resp_social = social or _choisir_resp(d, 'resp_social_id', d.collab_social, users)
    resp_jurid = None
    if d.polyacte or d.collab_juridique or juridique is not None:
        resp_jurid = juridique or _choisir_resp(d, 'resp_juridique_id',
                                                d.collab_juridique, users)

    base = slug_numero(intitule)
    numero = base
    n = 1
    while Dossier.query.filter_by(numero_dossier=numero).first() is not None:
        n += 1
        suffix = f'-{n}'
        numero = base[:50 - len(suffix)].rstrip() + suffix

    regime = regime_tva if regime_tva in TVA_FREQUENCE else 'mensuel'
    frequence = TVA_FREQUENCE[regime]
    honoraires = (d.honoraires_an / 12.0) if d.honoraires_an else None
    fiscal = regime_fiscale if regime_fiscale in ('IS', 'IRPP') else 'IS'
    equipe_id = getattr(collab, 'equipe_id', None) if collab else None
    if equipe_id is None and createur is not None:
        equipe_id = getattr(createur, 'equipe_id', None)

    dossier = Dossier(
        numero_dossier=numero,
        intitule=intitule,
        collaborateur_id=collab.id if collab else None,
        equipe_id=equipe_id,
        regime_tva=regime,
        frequence_tva=frequence,
        date_limite_declaration=date_limite or d.date_debut_mission,
        regime_fiscale=fiscal,
        has_cfe=False,
        honoraires_mensuel=honoraires,
        collaborateur_social_id=resp_social.id if resp_social else None,
        charge_juridique_id=resp_jurid.id if resp_jurid else None,
        pennylane_customer_id=(str(d.pennylane_customer_id)
                               if d.pennylane_customer_id else None),
    )
    db.session.add(dossier)
    db.session.flush()
    d.dossier_id = dossier.id
    db.session.commit()

    try:
        planifier_impots_dossier(dossier)
    except Exception:
        db.session.rollback()
    if dossier.collaborateur_social_id:
        try:
            generer_taches_dsn(dossier)
            db.session.commit()
        except Exception:
            db.session.rollback()
    return dossier, True
