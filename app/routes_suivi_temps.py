"""suivi_temps — chronomètre personnel par tâche/dossier + page « Suivi de temps ».

Chaque membre lance un chrono (raccourci Alt+T ou bouton de la barre du haut)
en choisissant un libellé, un dossier et éventuellement une tâche. Le temps
actif est cumulé côté serveur par heartbeat ; le chrono se met en pause au-delà
du seuil d'inactivité souris (réglable par membre, 5 min par défaut) et reprend
au premier mouvement ou manuellement. Les sessions sont consultables dans une
vue calendrier type agenda (/suivi-temps), avec filtres membre/dossier.
"""
from datetime import date, datetime, timedelta

from flask import render_template, request, jsonify
from flask_login import login_required, current_user

from . import app, db
from .models import SuiviTemps, SuiviSousCategorie, Tache, Dossier, User
from .route_common import (
    borne_utc, membres_visibles_query, dossiers_visibles_query, _tache_accessible,
)

# Au-delà de cet écart sans heartbeat, la session est considérée abandonnée
# (onglet fermé, machine en veille) et clôturée à l'heure du dernier heartbeat.
STALE_SECONDS = 600
SEUIL_DEFAUT_MIN = 5
SEUIL_MIN, SEUIL_MAX = 1, 120


def _maintenant():
    return datetime.utcnow()


def _seuil_minutes(user):
    valeur = getattr(user, 'seuil_inactivite_min', None)
    if not valeur or valeur < SEUIL_MIN:
        return SEUIL_DEFAUT_MIN
    return min(int(valeur), SEUIL_MAX)


def _parse_date(brut, defaut):
    try:
        return datetime.strptime(str(brut), '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return defaut


def _session_active(user_id):
    """Session non terminée (en cours ou en pause) de l'utilisateur."""
    return (
        SuiviTemps.query
        .filter(SuiviTemps.user_id == user_id, SuiviTemps.statut.in_(('en_cours', 'en_pause')))
        .order_by(SuiviTemps.debut.desc())
        .first()
    )


def _accumuler(session, jusqu):
    """Ajoute le temps écoulé depuis le dernier heartbeat (ou la pause)."""
    ref = session.derniere_activite or (session.pause_debut if session.statut == 'en_pause' else session.debut)
    if ref is None or jusqu is None:
        return
    delta = int((jusqu - ref).total_seconds())
    if delta <= 0:
        return
    if session.statut == 'en_cours':
        session.duree_secondes = (session.duree_secondes or 0) + delta
    elif session.statut == 'en_pause':
        session.duree_inactivite_secondes = (session.duree_inactivite_secondes or 0) + delta
    session.derniere_activite = jusqu


def _cloturer(session, fin=None, motif='manuel'):
    """Termine une session en figeant sa fin et son motif."""
    maintenant = _maintenant()
    if session.statut in ('en_cours', 'en_pause'):
        fin = fin or session.derniere_activite or maintenant
        if fin > maintenant:
            fin = maintenant
        _accumuler(session, fin)
        session.fin = fin
        session.statut = 'terminee'
        session.pause_debut = None
        session.dernier_motif_pause = motif
        session.derniere_activite = fin
        session.modifie_le = maintenant


def _nettoyer_session(user_id):
    """Clôture une session abandonnée (plus de heartbeat depuis STALE_SECONDS,
    ouvelee la veille) et renvoie la session active éventuelle."""
    maintenant = _maintenant()
    active = _session_active(user_id)
    if active is None:
        return None
    dernier = active.derniere_activite or active.pause_debut or active.debut
    if dernier is None or (maintenant - dernier).total_seconds() <= STALE_SECONDS:
        return active
    _cloturer(active, fin=dernier, motif='inactivite')
    db.session.commit()
    return None


def _sous_categories_utilisateur(user_id):
    """Sous-catégories personnelles « Pas spécifique » d'un utilisateur."""
    lignes = (
        SuiviSousCategorie.query
        .filter(SuiviSousCategorie.user_id == user_id)
        .order_by(SuiviSousCategorie.ordre.asc(), SuiviSousCategorie.nom.asc())
        .all()
    )
    return [{'id': s.id, 'nom': s.nom} for s in lignes]


def _sous_categories_pour_select(user):
    """Noms de sous-catégories visibles (filtre de la page Suivi de temps)."""
    if user.role == 'admin':
        ids = None
    elif user.role == 'manager':
        ids = [u.id for u in membres_visibles_query(user).all()]
    else:
        ids = [user.id]
    noms = set()
    q = SuiviSousCategorie.query
    if ids is not None:
        q = q.filter(SuiviSousCategorie.user_id.in_(ids))
    for s in q.all():
        if s.nom:
            noms.add(s.nom)
    q2 = SuiviTemps.query.filter(SuiviTemps.sous_categorie.isnot(None))
    if ids is not None:
        q2 = q2.filter(SuiviTemps.user_id.in_(ids))
    for (nom,) in q2.with_entities(SuiviTemps.sous_categorie).distinct().all():
        if nom:
            noms.add(nom)
    return sorted(noms, key=lambda s: s.lower())


def _assurer_sous_categorie(user_id, nom):
    """Retourne la sous-catégorie de l'utilisateur, en la créant si besoin."""
    nom = (nom or '').strip()[:80]
    if not nom:
        return None
    existante = SuiviSousCategorie.query.filter(
        SuiviSousCategorie.user_id == user_id,
        db.func.lower(SuiviSousCategorie.nom) == nom.lower(),
    ).first()
    if existante:
        return existante
    sc = SuiviSousCategorie(user_id=user_id, nom=nom)
    db.session.add(sc)
    db.session.flush()
    return sc


def _serialiser(session):
    seuil = _seuil_minutes(session.user) if session.user else SEUIL_DEFAUT_MIN
    duree = session.duree_secondes or 0
    inact = session.duree_inactivite_secondes or 0
    user = session.user
    tache = session.tache
    dossier = session.dossier
    return {
        'id': session.id,
        'libelle': session.libelle,
        'tache_id': session.tache_id,
        'tache_titre': tache.titre if tache else None,
        'dossier_id': session.dossier_id,
        'dossier_numero': dossier.numero_dossier if dossier else None,
        'dossier_intitule': dossier.intitule if dossier else None,
        'sans_dossier': session.dossier_id is None,
        'sous_categorie': session.sous_categorie,
        'user_id': session.user_id,
        'membre': user.nom_complet() if user else None,
        'debut': (session.debut.isoformat() + 'Z') if session.debut else None,
        'fin': (session.fin.isoformat() + 'Z') if session.fin else None,
        'duree_secondes': duree,
        'duree_inactivite_secondes': inact,
        'statut': session.statut,
        'pause_debut': (session.pause_debut.isoformat() + 'Z') if session.pause_debut else None,
        'derniere_activite': (session.derniere_activite.isoformat() + 'Z') if session.derniere_activite else None,
        'dernier_motif_pause': session.dernier_motif_pause,
        'seuil_minutes': seuil,
    }


def _peut_voir_dossier(dossier, user):
    if user.role == 'admin':
        return True
    return dossiers_visibles_query(user).filter(Dossier.id == dossier.id).first() is not None


def _dossiers_pour_select(user):
    """Liste compacte des dossiers accessibles pour le sélecteur du chrono."""
    q = dossiers_visibles_query(user).order_by(Dossier.numero_dossier)
    return [{'id': d.id, 'numero': d.numero_dossier, 'intitule': d.intitule} for d in q.limit(500).all()]


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------
@app.route('/suivi-temps')
@login_required
def suivi_temps():
    seuil = _seuil_minutes(current_user)
    peut_filtrer = current_user.role in ('admin', 'manager')
    membres = []
    if peut_filtrer:
        membres = [{'id': u.id, 'nom': u.nom_complet()} for u in
                   membres_visibles_query(current_user).order_by(User.prenom, User.nom).all()]
    return render_template(
        'suivi_temps.html',
        seuil_minutes=seuil,
        peut_filtrer_membres=peut_filtrer,
        membres=membres,
        dossiers=_dossiers_pour_select(current_user),
        sous_categories=_sous_categories_pour_select(current_user),
    )


# ---------------------------------------------------------------------------
# API chrono
# ---------------------------------------------------------------------------
@app.route('/api/suivi-temps/actif')
@login_required
def api_suivi_temps_actif():
    active = _nettoyer_session(current_user.id)
    return jsonify({
        'ok': True,
        'active': _serialiser(active) if active else None,
        'seuil_minutes': _seuil_minutes(current_user),
        'dossiers': _dossiers_pour_select(current_user),
        'sous_categories': _sous_categories_utilisateur(current_user.id),
    })


@app.route('/api/suivi-temps/demarrer', methods=['POST'])
@login_required
def api_suivi_temps_demarrer():
    data = request.get_json(silent=True) or {}
    libelle = (data.get('libelle') or '').strip()[:200]
    if not libelle:
        return jsonify({'ok': False, 'message': 'Un libellé est obligatoire.'}), 400

    deja = _nettoyer_session(current_user.id)
    if deja is not None:
        return jsonify({'ok': False, 'message': 'Un suivi est déjà en cours.', 'active': _serialiser(deja)}), 409

    sans_dossier = bool(data.get('sans_dossier'))
    dossier = None
    tache = None
    sous_categorie = None
    if sans_dossier:
        # Suivi « Pas spécifique » (formation, réunion…) : aucune tâche ni
        # dossier requis, sous-catégorie personnelle facultative.
        nom_sc = (data.get('sous_categorie') or '').strip()[:80]
        if nom_sc:
            sc = _assurer_sous_categorie(current_user.id, nom_sc)
            sous_categorie = sc.nom if sc else None
    else:
        dossier_id = data.get('dossier_id')
        if dossier_id:
            try:
                dossier = Dossier.query.get(int(dossier_id))
            except (TypeError, ValueError):
                dossier = None
            if dossier is None:
                return jsonify({'ok': False, 'message': 'Dossier introuvable.'}), 404
            if not _peut_voir_dossier(dossier, current_user):
                return jsonify({'ok': False, 'message': 'Accès refusé à ce dossier.'}), 403

        tache_id = data.get('tache_id')
        if tache_id:
            try:
                tache = Tache.query.get(int(tache_id))
            except (TypeError, ValueError):
                tache = None
            if tache is not None and not _tache_accessible(tache, current_user):
                return jsonify({'ok': False, 'message': 'Accès refusé à cette tâche.'}), 403
            if tache is not None and tache.dossier_id and not dossier_id:
                dossier = tache.dossier

        if dossier is None:
            return jsonify({'ok': False, 'message': 'Un dossier est obligatoire.'}), 400

        # Création à la volée d'une tâche absente de la liste, rattachée au dossier
        # et assignée au membre qui lance le chrono.
        nouvelle_tache = (data.get('nouvelle_tache') or '').strip()[:200]
        if tache is None and nouvelle_tache:
            tache = Tache(
                titre=nouvelle_tache,
                dossier_id=dossier.id,
                assigne_a=current_user.id,
                cree_par=current_user.id,
                priorite='moyenne',
                statut='a_faire',
                date_echeance=date.today(),
            )
            db.session.add(tache)
            db.session.flush()

    maintenant = _maintenant()
    session = SuiviTemps(
        user_id=current_user.id,
        tache_id=tache.id if tache else None,
        dossier_id=dossier.id if dossier else None,
        sous_categorie=sous_categorie,
        libelle=libelle,
        debut=maintenant,
        derniere_activite=maintenant,
        statut='en_cours',
    )
    db.session.add(session)
    db.session.commit()
    return jsonify({'ok': True, 'active': _serialiser(session), 'message': 'Chrono démarré.'})


@app.route('/api/suivi-temps/heartbeat', methods=['POST'])
@login_required
def api_suivi_temps_heartbeat():
    """Point d'étape périodique : cumule le temps actif ou la pause.

    Le client indique `inactif` (bool) quand le seuil souris est dépassé ; la
    valeur `minutes_inactif` permet au serveur de corriger le delta si le
    heartbeat arrive après coup. L'écart est borné pour absorber les onglets
    fermés ou les micro-coupures.
    """
    data = request.get_json(silent=True) or {}
    maintenant = _maintenant()
    active = _nettoyer_session(current_user.id)
    if active is None:
        return jsonify({'ok': True, 'active': None})

    dernier = active.derniere_activite or active.debut or maintenant
    ecart = (maintenant - dernier).total_seconds()
    # Écart anormal (veille / coupure réseau) : on n'ajoute rien, on fige l'état.
    if ecart > STALE_SECONDS:
        _cloturer(active, fin=dernier, motif='inactivite')
        db.session.commit()
        return jsonify({'ok': True, 'active': None})

    inactif = bool(data.get('inactif'))
    etait_en_cours = active.statut == 'en_cours'
    _accumuler(active, maintenant)
    if inactif and etait_en_cours:
        active.statut = 'en_pause'
        active.pause_debut = maintenant
        active.dernier_motif_pause = 'inactivite'
        active.modifie_le = maintenant
    elif not inactif and not etait_en_cours:
        active.statut = 'en_cours'
        active.pause_debut = None
        active.dernier_motif_pause = None
        active.modifie_le = maintenant
    db.session.commit()
    return jsonify({'ok': True, 'active': _serialiser(active)})


@app.route('/api/suivi-temps/pause', methods=['POST'])
@login_required
def api_suivi_temps_pause():
    data = request.get_json(silent=True) or {}
    actif = data.get('actif')
    maintenant = _maintenant()
    active = _nettoyer_session(current_user.id)
    if active is None:
        return jsonify({'ok': False, 'message': 'Aucun suivi en cours.'}), 404

    if actif is False and active.statut == 'en_cours':
        _accumuler(active, maintenant)
        active.statut = 'en_pause'
        active.pause_debut = maintenant
        active.dernier_motif_pause = 'manuel'
        active.modifie_le = maintenant
        message = 'Suivi en pause.'
    elif actif is True and active.statut == 'en_pause':
        _accumuler(active, maintenant)
        active.statut = 'en_cours'
        active.pause_debut = None
        active.dernier_motif_pause = None
        active.derniere_activite = maintenant
        active.modifie_le = maintenant
        message = 'Suivi repris.'
    else:
        message = 'État inchangé.'
    db.session.commit()
    return jsonify({'ok': True, 'active': _serialiser(active), 'message': message})


@app.route('/api/suivi-temps/terminer', methods=['POST'])
@login_required
def api_suivi_temps_terminer():
    maintenant = _maintenant()
    active = _nettoyer_session(current_user.id)
    if active is None:
        return jsonify({'ok': False, 'message': 'Aucun suivi en cours.'}), 404
    _cloturer(active, fin=maintenant, motif='manuel')
    db.session.commit()
    return jsonify({'ok': True, 'active': None, 'entry': _serialiser(active), 'message': 'Suivi enregistré.'})


@app.route('/api/suivi-temps/seuil', methods=['POST'])
@login_required
def api_suivi_temps_seuil():
    data = request.get_json(silent=True) or {}
    try:
        valeur = int(data.get('minutes'))
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'message': 'Valeur invalide.'}), 400
    valeur = max(SEUIL_MIN, min(SEUIL_MAX, valeur))
    current_user.seuil_inactivite_min = valeur
    db.session.commit()
    return jsonify({'ok': True, 'seuil_minutes': valeur, 'message': f'Seuil d\'inactivité : {valeur} min.'})


@app.route('/api/suivi-temps/sous-categories', methods=['GET', 'POST'])
@login_required
def api_suivi_temps_sous_categories():
    """Sous-catégories personnelles « Pas spécifique » de l'utilisateur connecté."""
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        nom = (data.get('nom') or '').strip()[:80]
        if not nom:
            return jsonify({'ok': False, 'message': 'Indiquez un nom de sous-catégorie.'}), 400
        existante = SuiviSousCategorie.query.filter(
            SuiviSousCategorie.user_id == current_user.id,
            db.func.lower(SuiviSousCategorie.nom) == nom.lower(),
        ).first()
        if existante is None:
            existante = SuiviSousCategorie(user_id=current_user.id, nom=nom)
            db.session.add(existante)
            db.session.commit()
        return jsonify({
            'ok': True,
            'sous_categorie': {'id': existante.id, 'nom': existante.nom},
            'sous_categories': _sous_categories_utilisateur(current_user.id),
        })
    return jsonify({'ok': True, 'sous_categories': _sous_categories_utilisateur(current_user.id)})


@app.route('/api/suivi-temps/sous-categories/<int:sc_id>', methods=['DELETE'])
@login_required
def api_suivi_temps_sous_categorie_supprimer(sc_id):
    sc = SuiviSousCategorie.query.get_or_404(sc_id)
    if sc.user_id != current_user.id:
        return jsonify({'ok': False, 'message': 'Suppression non autorisée.'}), 403
    db.session.delete(sc)
    db.session.commit()
    return jsonify({
        'ok': True,
        'sous_categories': _sous_categories_utilisateur(current_user.id),
        'message': 'Sous-catégorie supprimée.',
    })


@app.route('/api/suivi-temps/taches')
@login_required
def api_suivi_temps_taches():
    """Tâches ouvertes liées à un dossier (sélecteur « Tâche liée » du chrono)."""
    dossier_id = request.args.get('dossier_id', type=int)
    recherche = (request.args.get('q') or '').strip()
    if not dossier_id and not recherche:
        return jsonify({'ok': True, 'taches': []})
    requete = Tache.query.filter(Tache.statut != 'terminee')
    if dossier_id:
        dossier = Dossier.query.get(dossier_id)
        if dossier is None or not _peut_voir_dossier(dossier, current_user):
            return jsonify({'ok': False, 'message': 'Dossier non autorisé.'}), 403
        requete = requete.filter(Tache.dossier_id == dossier_id)
    if current_user.role != 'admin':
        requete = requete.filter(
            db.or_(Tache.assigne_a == current_user.id, Tache.cree_par == current_user.id)
        )
    if recherche:
        requete = requete.filter(Tache.titre.ilike(f'%{recherche}%'))
    taches = requete.order_by(Tache.date_echeance.asc()).limit(50).all()
    return jsonify({'ok': True, 'taches': [
        {'id': t.id, 'titre': t.titre, 'dossier_id': t.dossier_id} for t in taches
    ]})


# ---------------------------------------------------------------------------
# API liste / calendrier
# ---------------------------------------------------------------------------
def _membres_autorises(user, filtre_membre=None):
    """Ids de membres visibles (None = tous les membres)."""
    if user.role == 'admin':
        ids = None
    elif user.role == 'manager':
        ids = [u.id for u in membres_visibles_query(user).all()]
    else:
        ids = [user.id]
    if filtre_membre:
        try:
            cible = int(filtre_membre)
        except (TypeError, ValueError):
            cible = None
        if cible is not None:
            if ids is not None and cible not in ids:
                return []
            ids = [cible]
    return ids


@app.route('/api/suivi-temps/entrees')
@login_required
def api_suivi_temps_entrees():
    aujourd = date.today()
    debut = _parse_date(request.args.get('debut'), aujourd.replace(day=1))
    fin = _parse_date(request.args.get('fin'), debut)
    if fin < debut:
        debut, fin = fin, debut
    if (fin - debut).days > 366:
        fin = debut + timedelta(days=366)

    borne_debut = borne_utc(debut, fin=False)
    borne_fin = borne_utc(fin, fin=True)

    ids = _membres_autorises(current_user, request.args.get('membre'))
    requete = SuiviTemps.query.filter(
        SuiviTemps.debut >= borne_debut,
        SuiviTemps.debut <= borne_fin,
    )
    if ids is not None:
        if not ids:
            requete = requete.filter(SuiviTemps.user_id == -1)
        else:
            requete = requete.filter(SuiviTemps.user_id.in_(ids))
    sans_dossier = request.args.get('sans_dossier') in ('1', 'true', 'oui')
    sous_categorie = (request.args.get('sous_categorie') or '').strip()
    if sans_dossier:
        requete = requete.filter(SuiviTemps.dossier_id.is_(None))
    elif request.args.get('dossier'):
        try:
            requete = requete.filter(SuiviTemps.dossier_id == int(request.args.get('dossier')))
        except (TypeError, ValueError):
            pass
    if sous_categorie:
        requete = requete.filter(db.func.lower(SuiviTemps.sous_categorie) == sous_categorie.lower())

    lignes = requete.order_by(SuiviTemps.debut.asc()).all()
    entrees = [_serialiser(s) for s in lignes]
    total_actif = sum(e['duree_secondes'] for e in entrees)
    total_inactif = sum(e['duree_inactivite_secondes'] for e in entrees)

    # Total du jour (indépendant de la période affichée) pour la carte « Aujourd'hui ».
    requete_jour = SuiviTemps.query.filter(
        SuiviTemps.debut >= borne_utc(aujourd, fin=False),
        SuiviTemps.debut <= borne_utc(aujourd, fin=True),
    )
    if ids is not None:
        requete_jour = requete_jour.filter(SuiviTemps.user_id.in_(ids)) if ids else requete_jour.filter(SuiviTemps.user_id == -1)
    if sans_dossier:
        requete_jour = requete_jour.filter(SuiviTemps.dossier_id.is_(None))
    elif request.args.get('dossier'):
        try:
            requete_jour = requete_jour.filter(SuiviTemps.dossier_id == int(request.args.get('dossier')))
        except (TypeError, ValueError):
            pass
    if sous_categorie:
        requete_jour = requete_jour.filter(db.func.lower(SuiviTemps.sous_categorie) == sous_categorie.lower())
    aujourd_secondes = sum((x.duree_secondes or 0) for x in requete_jour.all())

    return jsonify({
        'ok': True,
        'debut': debut.isoformat(),
        'fin': fin.isoformat(),
        'entrees': entrees,
        'totaux': {
            'actif_secondes': total_actif,
            'inactif_secondes': total_inactif,
            'nb_sessions': len(entrees),
            'aujourdhui_secondes': aujourd_secondes,
        },
    })


@app.route('/api/suivi-temps/<int:suivi_id>', methods=['DELETE'])
@login_required
def api_suivi_temps_supprimer(suivi_id):
    session = SuiviTemps.query.get_or_404(suivi_id)
    if session.user_id != current_user.id and current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Suppression non autorisée.'}), 403
    db.session.delete(session)
    db.session.commit()
    return jsonify({'ok': True, 'message': 'Entrée supprimée.'})


# ---------------------------------------------------------------------------
# Hook fin de tâche : clôture automatique des chronos liés
# ---------------------------------------------------------------------------
def arreter_suivis_tache(tache_id, motif='tache_terminee'):
    """Clôture tous les chronos en cours rattachés à la tâche (appelé quand la
    tâche passe au statut « terminée »). Retourne le nombre de sessions closes."""
    maintenant = _maintenant()
    sessions = SuiviTemps.query.filter(
        SuiviTemps.tache_id == tache_id,
        SuiviTemps.statut.in_(('en_cours', 'en_pause')),
    ).all()
    for s in sessions:
        _cloturer(s, fin=maintenant, motif=motif)
    return len(sessions)
