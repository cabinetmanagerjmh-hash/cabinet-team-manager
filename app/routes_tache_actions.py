"""tache_actions — changer/terminer statut + photos profil (extrait de app/routes.py)."""
from flask import request, redirect, url_for, flash, jsonify, session
from flask_login import login_required, current_user
from . import app, db
from .models import User, Tache, Notification
import os
from datetime import datetime
from .route_common import _tache_accessible, fmt_paris

@app.route('/changer_statut_tache/<int:tache_id>', methods=['POST'])
@login_required
def changer_statut_tache(tache_id):
    """Changer librement le statut d'une tâche."""
    tache = Tache.query.get_or_404(tache_id)
    is_api = bool(request.is_json)
    payload = (request.get_json(silent=True) or {}) if is_api else request.form

    def _echec(message, categorie='warning', code=400):
        if is_api:
            return jsonify({'ok': False, 'message': message}), code
        flash(message, categorie)
        return redirect(url_for('taches'))

    # Isolation par équipe : périmètre requis
    if not _tache_accessible(tache, current_user):
        return _echec('Accès refusé : cette tâche ne fait pas partie de votre périmètre.', 'danger', 403)

    nouveau_statut = (payload.get('statut') or '').strip()
    if nouveau_statut not in ('a_faire', 'en_cours', 'terminee'):
        return _echec('Statut invalide.', 'warning', 400)
    
    tache.statut = nouveau_statut
    tache.statut_source = 'manuel'
    if nouveau_statut == 'terminee':
        tache.date_completion = datetime.utcnow()
        if not tache.date_prise_en_charge:
            tache.date_prise_en_charge = datetime.utcnow()
        try:
            from .routes_suivi_temps import arreter_suivis_tache
            arreter_suivis_tache(tache.id)
        except Exception as _st_e:
            app.logger.warning(f"Arrêt suivi temps (statut): {_st_e}")
    elif nouveau_statut == 'en_cours':
        if not tache.date_prise_en_charge:
            tache.date_prise_en_charge = datetime.utcnow()
        # Reprise en cours : la date de fin ne doit plus etre affichee.
        tache.date_completion = None
    elif nouveau_statut == 'a_faire':
        tache.date_prise_en_charge = None
        tache.date_completion = None

    db.session.commit()
    # LIAISON tache -> checklist : une echeance fiscale terminee coche la case
    # correspondante, remise a « a faire » la decoche (cf. checklist_link).
    try:
        from .checklist_link import appliquer_tache_a_case
        if appliquer_tache_a_case(tache, acteur=current_user):
            db.session.commit()
    except Exception as _lk_e:
        db.session.rollback()
        app.logger.warning(f"Liaison tache->case: {_lk_e}")
    
    # Notifier le créateur (manager) du changement + email
    collab_nom = f"{current_user.prenom} {current_user.nom}"
    cree_par_id = tache.cree_par
    team_manager = None
    if not cree_par_id and tache.dossier and tache.dossier.equipe and tache.dossier.equipe.manager:
        team_manager = tache.dossier.equipe.manager
        cree_par_id = team_manager.id
    if cree_par_id and cree_par_id != current_user.id:
        if nouveau_statut == 'terminee':
            msg = f"{collab_nom} a terminé « {tache.titre} » le {fmt_paris(tache.date_completion)}"
        else:
            msg = f"{collab_nom} a changé le statut de \"{tache.titre}\" à \"{nouveau_statut.replace('_', ' ')}\""
        notif = Notification(
            user_id=cree_par_id,
            tache_id=tache.id,
            message=msg,
            type_notification='systeme'
        )
        db.session.add(notif)
        db.session.commit()
        # Email au créateur : TOUJOURS (quelle que soit la priorité).
        # Un changement de statut est rare et important pour le manager.
        # (La condition priorite=='haute' ne s'applique qu'aux emails d'assignation.)
        dest_user = User.query.get(cree_par_id)
        if dest_user and dest_user.email:
            try:
                from app.integrations.brevo import send_email_via_brevo_api
                sujet = f"Changement de statut : {tache.titre}"
                corps = f"Bonjour {dest_user.prenom},\n\n{collab_nom} a changé le statut de la tâche \"{tache.titre}\" à \"{nouveau_statut.replace('_', ' ')}\".\n\nCabinet JMH"
                envoye = send_email_via_brevo_api(to_email=dest_user.email, subject=sujet, body=corps)
                app.logger.info(f"Email statut change to {dest_user.email}: {'OK' if envoye else 'ECHEC'}")
            except Exception as e:
                app.logger.warning(f"Email statut change error: {e}")
    
    if is_api:
        return jsonify({
            'ok': True,
            'statut': nouveau_statut,
            'message': f'Statut changé à "{nouveau_statut.replace("_", " ")}".',
            'tache': {'id': tache.id, 'titre': tache.titre, 'statut': tache.statut},
        })
    flash(f'Statut changé à "{nouveau_statut.replace("_", " ")}".', 'success')
    return redirect(url_for('taches'))

@app.route('/terminer_tache/<int:tache_id>', methods=['POST'])
@login_required
def terminer_tache(tache_id):
    """Marquer une t\u00e2che comme termin\u00e9e."""
    tache = Tache.query.get_or_404(tache_id)
    
    # Isolation par \u00e9quipe : p\u00e9rim\u00e8tre requis
    if not _tache_accessible(tache, current_user):
        flash('Acc\u00e8s refus\u00e9 : cette t\u00e2che ne fait pas partie de votre p\u00e9rim\u00e8tre.', 'danger')
        return redirect(url_for('taches'))
    if tache.statut not in ('en_cours', 'a_faire'):
        flash('Cette t\u00e2che est d\u00e9j\u00e0 termin\u00e9e.', 'warning')
        return redirect(url_for('taches'))
    
    tache.statut = 'terminee'
    tache.statut_source = 'manuel'
    tache.date_completion = datetime.utcnow()
    if not tache.date_prise_en_charge:
        tache.date_prise_en_charge = datetime.utcnow()
    try:
        from .routes_suivi_temps import arreter_suivis_tache
        arreter_suivis_tache(tache.id)
    except Exception as _st_e:
        app.logger.warning(f"Arrêt suivi temps (terminer): {_st_e}")
    db.session.commit()
    # LIAISON tache -> checklist : terminer l'echeance coche la case correspondante
    try:
        from .checklist_link import appliquer_tache_a_case
        if appliquer_tache_a_case(tache, acteur=current_user):
            db.session.commit()
    except Exception as _lk_e:
        db.session.rollback()
        app.logger.warning(f"Liaison tache->case (terminer): {_lk_e}")
    
    # Notifier le créateur (manager) + in-app
    collab_nom = f"{current_user.prenom} {current_user.nom}"
    cree_par_id = tache.cree_par
    team_manager = None
    if not cree_par_id and tache.dossier and tache.dossier.equipe and tache.dossier.equipe.manager:
        team_manager = tache.dossier.equipe.manager
        cree_par_id = team_manager.id
    if cree_par_id and cree_par_id != current_user.id:
        notif = Notification(
            user_id=cree_par_id,
            tache_id=tache.id,
            message=f"{collab_nom} a terminé « {tache.titre} » le {fmt_paris(tache.date_completion)}",
            type_notification='completion'
        )
        db.session.add(notif)
        db.session.commit()
        # Email au créateur : TOUJOURS (quelle que soit la priorité).
        dest_user = User.query.get(cree_par_id)
        if dest_user and dest_user.email:
            try:
                if team_manager:
                    from app.integrations.brevo import send_email_via_brevo_api
                    send_email_via_brevo_api(
                        to_email=dest_user.email,
                        subject=f"Tâche terminée : {tache.titre}",
                        body=f"Bonjour {dest_user.prenom},\n\n{collab_nom} a terminé la tâche \"{tache.titre}\"."
                    )
                else:
                    from app.integrations.brevo import send_task_completed_email_brevo
                    send_task_completed_email_brevo(tache, collab_nom)
            except Exception as e:
                app.logger.warning(f"Send email failed: {e}")
    
    flash('Tâche marquée comme terminée.', 'success')
    return redirect(url_for('taches'))

@app.route('/planifier_tache/<int:tache_id>', methods=['POST'])
@login_required
def planifier_tache(tache_id):
    """L'assigné fixe la date à laquelle il prévoit de traiter la tâche.

    Différent de l'échéance : c'est un engagement de traitement. La personne qui
    a assigné la tâche reçoit une notification (et un email) l'informant de la
    date planifiée. Une date vide retire la planification.
    """
    tache = Tache.query.get_or_404(tache_id)
    if not _tache_accessible(tache, current_user):
        flash('Accès refusé : cette tâche ne fait pas partie de votre périmètre.', 'danger')
        return redirect(url_for('taches'))
    # Seul l'assigné (ou un manager/admin du périmètre) planifie le traitement.
    if current_user.id != tache.assigne_a and current_user.role not in ('admin', 'manager'):
        flash("Seul l'assigné peut planifier le traitement de cette tâche.", 'danger')
        return redirect(url_for('taches'))

    brut = (request.form.get('date_planifiee') or '').strip()
    nouvelle_date = None
    if brut:
        try:
            nouvelle_date = datetime.strptime(brut, '%Y-%m-%d').date()
        except ValueError:
            flash('Date de planification invalide.', 'warning')
            return redirect(url_for('taches'))
    tache.date_planifiee = nouvelle_date
    db.session.commit()

    vers_vue = request.form.get('redirect_to') == 'vue'
    cible = url_for('vue_tache', tache_id=tache.id) if vers_vue else url_for('taches')

    if not nouvelle_date:
        flash('Planification retirée.', 'info')
        return redirect(cible)

    date_fr = nouvelle_date.strftime('%d/%m/%Y')
    assigne_nom = f'{current_user.prenom} {current_user.nom}'
    # Destinataire : la personne qui a assigné la tâche (créateur), à défaut le
    # manager de l'équipe du dossier. Jamais soi-même.
    cree_par_id = tache.cree_par
    if not cree_par_id and tache.dossier and tache.dossier.equipe and tache.dossier.equipe.manager:
        cree_par_id = tache.dossier.equipe.manager.id
    if cree_par_id and cree_par_id != current_user.id:
        db.session.add(Notification(
            user_id=cree_par_id, tache_id=tache.id,
            message=f'{assigne_nom} a planifié de traiter "{tache.titre}" le {date_fr}',
            type_notification='planification'))
        db.session.commit()
        dest_user = User.query.get(cree_par_id)
        if dest_user and dest_user.email:
            try:
                from app.integrations.brevo import send_tache_planifiee_email_brevo
                send_tache_planifiee_email_brevo(tache, dest_user, assigne_nom, date_fr)
            except Exception as e:
                app.logger.warning(f"Email planification error: {e}")

    flash(f'Traitement planifié le {date_fr}.', 'success')
    return redirect(cible)

def _reduire_photo(donnees, mimetype, max_px=256, qualite=82):
    """Réduit une photo de profil avant stockage en base (best effort).

    Objectif : limiter le poids des BYTEA stockés (quota de transfert réseau de
    l'hébergeur) et accélérer l'affichage. Renvoie (octets, mimetype) ; si Pillow
    n'est pas installé ou si l'image est illisible, renvoie l'original inchangé.
    """
    try:
        from PIL import Image
    except ImportError:
        return donnees, mimetype
    import io as _io
    try:
        img = Image.open(_io.BytesIO(donnees))
        img = img.convert('RGB')
        img.thumbnail((max_px, max_px))
        out = _io.BytesIO()
        img.save(out, format='JPEG', quality=qualite, optimize=True)
        reduit = out.getvalue()
        if len(reduit) < len(donnees):
            return reduit, 'image/jpeg'
    except Exception:
        pass
    return donnees, mimetype


@app.route('/upload_photo', methods=['POST'])
@app.route('/upload_photo/<int:user_id>', methods=['POST'])
@login_required
def upload_photo(user_id=None):
    """Upload photo de profil."""
    import os
    from werkzeug.utils import secure_filename
    
    target_user = current_user
    if user_id is not None:
        if current_user.role not in ('admin', 'manager'):
            return jsonify({'ok': False, 'message': 'Accès refusé.'}), 403
        target_user = User.query.get_or_404(user_id)
    
    if 'photo' not in request.files:
        return jsonify({'ok': False, 'message': 'Aucun fichier sélectionné.'}), 400
    
    file = request.files['photo']
    if file.filename == '':
        return jsonify({'ok': False, 'message': 'Aucun fichier sélectionné.'}), 400
    
    ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}
    ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else ''
    if ext not in ALLOWED_EXTENSIONS:
        return jsonify({'ok': False, 'message': 'Format non autorisé. Utilisez PNG, JPG, JPEG ou GIF.'}), 400
    
    file.seek(0, os.SEEK_END)
    size = file.tell()
    if size > 5 * 1024 * 1024:
        return jsonify({'ok': False, 'message': 'Fichier trop volumineux. Maximum 5MB.'}), 400
    file.seek(0)
    
    # Sauvegarder dans la base de données (permanent)
    # Réduction systématique (256 px max, JPEG) : un avatar de 5 Mo stocké en base
    # coûtait 5 Mo de transfert à CHAQUE lecture.
    mimetype_origine = 'image/jpeg' if ext in ('jpg', 'jpeg') else f'image/{ext}'
    donnees, mimetype = _reduire_photo(file.read(), mimetype_origine)
    target_user.photo_data = donnees
    target_user.photo_mimetype = mimetype
    target_user.photo_profil = None  # plus besoin du fichier disque
    db.session.commit()
    
    msg = f'Photo de profil mise à jour pour {target_user.prenom} {target_user.nom}.'
    return jsonify({'ok': True, 'message': msg})
    
    flash(msg, 'success')
    if user_id:
        return redirect(url_for('fiche_membre', user_id=user_id))
    return redirect(url_for('profil'))

@app.route('/user_photo/<int:user_id>')
@login_required
def user_photo(user_id):
    """Servir la photo de profil depuis la base de données.

    Cache HTTP agressif : pour un user_id donné l'image est immutable, et l'ETag
    change dès que la photo change. Sans ces en-têtes, chaque page relançait le
    téléchargement complet du blob (et chaque affichage relisait le BYTEA chez
    Neon) — c'est ce qui a saturé le quota de transfert réseau.
    """
    user = User.query.get_or_404(user_id)
    if not user.photo_data:
        return redirect(url_for('static', filename='img/default-avatar.png'))
    from flask import Response
    import hashlib
    blob = user.photo_data
    resp = Response(blob, mimetype=user.photo_mimetype or 'image/png')
    resp.set_etag(hashlib.md5(blob).hexdigest())
    resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    # Répond 304 Not Modified si le navigateur a déjà cette version.
    resp.make_conditional(request)
    return resp

# ==========================
# API Notifications
# ==========================
