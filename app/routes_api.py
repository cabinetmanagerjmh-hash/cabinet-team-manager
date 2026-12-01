"""api — settings + API (mail, notifier, recherche globale) (extrait de app/routes.py)."""
from flask import render_template, request, redirect, url_for, jsonify, session
from flask_login import login_required, current_user
from . import app, db
from .models import User, Equipe, Dossier, Tache, Notification
from sqlalchemy import or_
import os
from datetime import datetime, timedelta
from .route_common import membres_visibles_query, dossiers_visibles_query

# Réglages dont la valeur n'est JAMAIS renvoyée au navigateur (ni dans le HTML, ni dans le JSON).
_CLES_SECRETES = ('MAIL_PASSWORD', 'BREVO_API_KEY', 'OPENROUTER_API_KEY', 'NVIDIA_API_KEY', 'GEMINI_API_KEY', 'GROQ_API_KEY', 'GOOGLE_DRIVE_SA_JSON')


@app.route('/settings')
@login_required
def settings():
    """Page réglages (admin) : SMTP, Brevo, OpenRouter, mailbox."""
    if current_user.role != 'admin':
        return redirect(url_for('profil'))
    from app.models import AppSetting
    lignes = {s.cle: (s.valeur or '') for s in AppSetting.query.filter(
        ~AppSetting.cle.like('PL_CACHE_V2_%')).all()}
    valeurs = {cle: val for cle, val in lignes.items() if cle not in _CLES_SECRETES}
    # Une clé est « enregistrée » si elle est en base OU en variable d'environnement (Render).
    secrets_enregistres = {
        cle: bool(lignes.get(cle) or os.environ.get(cle)) for cle in _CLES_SECRETES
    }
    # Suivi nouveaux dossiers : responsables standards + actions par étape
    membres_actifs = User.query.filter_by(actif=True).order_by(User.prenom, User.nom).all()
    from app.onboarding_steps import ONBOARDING_ETAPES
    from app.models import OnboardingActionMail
    actions = {a.etape_code: a for a in OnboardingActionMail.query.all()}
    return render_template('settings.html', values=valeurs,
                           secrets_enregistres=secrets_enregistres,
                           membres_actifs=membres_actifs,
                           onb_etapes=ONBOARDING_ETAPES, onb_actions=actions)


@app.route('/api/settings', methods=['GET', 'POST'])
@login_required
def api_settings():
    """GET : liste des réglages. POST : enregistre un réglage (admin)."""
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès refusé.'}), 403
    from app.models import AppSetting
    if request.method == 'GET':
        return jsonify({'ok': True, 'settings': [
            {'cle': s.cle, 'valeur': ('••••••••' if s.masque else (s.valeur or '')), 'masque': bool(s.masque)}
            for s in AppSetting.query.filter(~AppSetting.cle.like('PL_CACHE_V2_%')).all()
        ]})
    data = request.get_json(silent=True) or {}
    cle = (data.get('cle') or '').strip()
    if not cle:
        return jsonify({'ok': False, 'message': 'Clé manquante.'}), 400
    if cle == 'PENNYLANE_DIGEST_HEURES' and data.get('valeur') is not None:
        from app.integrations.pennylane import normaliser_heures_digest
        try:
            data['valeur'] = normaliser_heures_digest(data.get('valeur'))
        except ValueError as e:
            return jsonify({'ok': False, 'message': str(e)}), 400
    setting = AppSetting.query.filter_by(cle=cle).first()
    if setting is None:
        setting = AppSetting(cle=cle)
        db.session.add(setting)
    valeur = data.get('valeur')
    if valeur is not None:
        if not (cle in _CLES_SECRETES and str(valeur) == ''):
            # Champ secret laissé vide = on conserve la valeur déjà enregistrée
            setting.valeur = str(valeur)
    setting.service = data.get('service') or setting.service or 'general'
    setting.type_valeur = data.get('type_valeur') or setting.type_valeur or 'string'
    setting.masque = bool(data.get('masque', setting.masque)) or cle in _CLES_SECRETES
    db.session.commit()
    return jsonify({'ok': True, 'cle': cle})


@app.route('/api/llm/models', methods=['GET'])
@login_required
def api_llm_models():
    """Liste déroulante des modèles : interroge l'API du provider (cache 1 h).

    ?provider=nvidia|groq|openrouter|gemini — ?refresh=1 force le rechargement.
    La clé n'est jamais renvoyée, seulement utilisée côté serveur.
    """
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'error': 'Accès refusé.'}), 403
    provider = (request.args.get('provider') or '').strip().lower()
    from app.integrations.llm_provider import lister_modeles
    try:
        modeles, source = lister_modeles(provider, refresh=request.args.get('refresh') == '1')
    except RuntimeError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 502
    except Exception:
        app.logger.exception('api_llm_models: erreur inattendue provider=%s', provider)
        return jsonify({'ok': False, 'error': 'Liste des modèles indisponible.'}), 502
    return jsonify({'ok': True, 'models': modeles, 'source': source})


@app.route('/api/mes-prefs-notifications', methods=['GET', 'POST'])
@login_required
def api_mes_prefs_notifications():
    """Réglages mail personnels du compte connecté (tous les rôles).

    GET : état effectif des deux catégories. POST : {categorie, actif}
    — la préférence est stockée par compte et prime sur le défaut du rôle.
    """
    from app.models import CATEGORIES_MAIL
    if request.method == 'GET':
        return jsonify({'ok': True, 'prefs': {c: current_user.mail_actif(c) for c in CATEGORIES_MAIL}})
    data = request.get_json(silent=True) or {}
    categorie = (data.get('categorie') or '').strip()
    if categorie not in CATEGORIES_MAIL:
        return jsonify({'ok': False, 'message': 'Catégorie inconnue.'}), 400
    if not isinstance(data.get('actif'), bool):
        return jsonify({'ok': False, 'message': 'Valeur « actif » attendue (true/false).'}), 400
    current_user.definir_pref_mail(categorie, data['actif'])
    db.session.commit()
    return jsonify({'ok': True, 'prefs': {c: current_user.mail_actif(c) for c in CATEGORIES_MAIL}})


@app.route('/api/test/mail', methods=['POST'])
@login_required
def api_test_mail():
    """Envoie un email de test à l'utilisateur connecté (Brevo, fallback SMTP)."""
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès refusé.'}), 403
    if not current_user.email:
        return jsonify({'ok': False, 'message': 'Aucun email sur votre compte.'})
    from app.integrations.brevo import (
        send_email_via_brevo_api, get_brevo_api_key, _email_layout, _esc, _salutation, _suite, APP_URL)
    has_key = bool(get_brevo_api_key())
    ok = send_email_via_brevo_api(
        to_email=current_user.email,
        subject='Test des notifications — JMH Orbit',
        body=(f"Bonjour {current_user.prenom}, la configuration mail de JMH Orbit fonctionne.\n\n"
              f"Destinataire : {current_user.email}\nMode : {'Brevo API' if has_key else 'SMTP de secours'}"),
        html_content=_email_layout(
            header_title='Test des notifications',
            intro_html=(
                _salutation(current_user)
                + _suite("La configuration mail de JMH Orbit fonctionne. Voici à quoi ressemblent "
                         "désormais les emails envoyés par l'application.")
            ),
            rows=[
                ('Destinataire', _esc(current_user.email)),
                ('Mode', 'Brevo API' if has_key else 'SMTP de secours'),
            ],
            cta_url=APP_URL,
            cta_text='Ouvrir JMH Orbit',
            footer_note="Email de test envoyé depuis les outils administrateur.",
        ),
    )
    return jsonify({
        'ok': ok,
        'brevo_key': has_key,
        'message': ('Email de test envoyé à ' + current_user.email) if ok
                   else ('Échec envoi — ' + ('vérifiez la clé Brevo (clé absente)' if not has_key else 'vérifiez la clé Brevo et les logs Render')),
    })

@app.route('/api/taches/<int:tache_id>/notifier', methods=['POST'])
@login_required
def notifier_tache(tache_id):
    """Bouton 🔔 de la carte tâche : notifie manuellement l'assigné.

    Envoie un email Brevo à l'assigné + crée une notification in-app.
    Réservé aux managers et admins. Idempotent : le spam de clics est ignoré
    (1 email max par 60 s et par tâche) pour économiser le quota Brevo.
    """
    if current_user.role not in ('admin', 'manager'):
        return jsonify({'ok': False, 'message': 'Accès refusé.'}), 403
    tache = Tache.query.get_or_404(tache_id)
    if not tache.assigne_a:
        return jsonify({'ok': False, 'message': 'Aucun assigné sur cette tâche.'})
    if tache.statut in ('terminee', 'terminée'):
        return jsonify({'ok': False, 'message': 'Tâche déjà terminée — notification inutile.'})

    from datetime import timedelta as _td
    from app.models import Notification as NotifCls
    recent = NotifCls.query.filter(
        NotifCls.tache_id == tache.id,
        NotifCls.type_notification == 'rappel_manuel',
        NotifCls.date_envoi >= datetime.utcnow() - _td(seconds=60),
    ).first()
    if recent:
        return jsonify({'ok': False, 'message': 'Notification déjà envoyée il y a moins d\'une minute.'})

    assigne = User.query.get(tache.assigne_a)
    notifieur_nom = f'{current_user.prenom} {current_user.nom}'
    notif = NotifCls(
        user_id=tache.assigne_a, tache_id=tache.id,
        message=f'🔔 {notifieur_nom} vous rappelle la tâche : {tache.titre}',
        type_notification='rappel_manuel',
    )
    db.session.add(notif)
    db.session.commit()

    email_ok = False
    email_err = None
    try:
        from app.integrations.brevo import send_task_assigned_email_brevo
        email_ok = send_task_assigned_email_brevo(tache, tache.assigne_a)
        if not email_ok:
            email_err = ('destinataire a désactivé les e-mails de tâches'
                         if not assigne.mail_actif('taches')
                         else 'envoi Brevo refusé (clé ou destinataire ?)')
    except Exception as e:
        email_err = str(e)

    return jsonify({
        'ok': True,
        'email_ok': email_ok,
        'message': (f'Email envoyé à {assigne.prenom} {assigne.nom}' + ('' if email_ok else f' (⚠ {email_err})')
                    + ' + notification in-app') if assigne else 'Notification in-app envoyée',
    })


@app.route('/api/dossiers-membres')
@login_required
def api_dossiers_membres():
    """API pour alimenter les menus déroulants du modal de création de tâche.
       Si ?membre_id=X est fourni, ne retourne que les dossiers de ce membre."""
    membre_id = request.args.get('membre_id', type=int)
    
    query = dossiers_visibles_query(current_user).order_by(Dossier.numero_dossier)
    if membre_id:
        query = query.filter_by(collaborateur_id=membre_id)
    dossiers = query.all()
    
    membres = membres_visibles_query(current_user).order_by(User.prenom).all()
    if current_user.role == 'membre':
        # Affectation possible : soi-meme + le manager de son equipe.
        ids = {current_user.id}
        if current_user.equipe_id:
            eq = Equipe.query.get(current_user.equipe_id)
            if eq and eq.manager_id:
                ids.add(eq.manager_id)
        membres = User.query.filter(User.id.in_(ids), User.actif == True).order_by(User.prenom).all()
    
    return jsonify({
        'ok': True,
        'dossiers': [{'id': d.id, 'label': f"{d.numero_dossier} — {d.intitule}"} for d in dossiers],
        'membres': [{'id': m.id, 'label': f"{m.prenom} {m.nom}"} for m in membres]
    })


@app.route('/api/recherche-globale')
@login_required
def recherche_globale():
    """Recherche globale pour la palette Ctrl+K : dossiers, tâches, membres.
    Respecte le périmètre de l'utilisateur (membre : son périmètre ;
    manager : ses équipes ; admin : tout)."""
    q = (request.args.get('q') or '').strip()
    if len(q) < 2:
        return jsonify({'ok': True, 'resultats': []})
    like = f'%{q}%'
    role = getattr(current_user, 'role', 'membre')
    resultats = []

    dq = Dossier.query
    tq = Tache.query
    mq = User.query.filter(User.actif == True)

    if role == 'membre':
        dq = dq.filter(Dossier.collaborateur_id == current_user.id)
        tq = tq.filter(or_(Tache.assigne_a == current_user.id, Tache.cree_par == current_user.id))
        mq = mq.filter(User.id == current_user.id)
    elif role == 'manager':
        team_ids = {current_user.id}
        for eq in Equipe.query.filter_by(manager_id=current_user.id).all():
            team_ids.update(m.id for m in eq.membres.all())
        dq = dossiers_visibles_query(current_user)
        tq = tq.filter(or_(Tache.assigne_a.in_(list(team_ids)), Tache.cree_par.in_(list(team_ids))))
        mq = membres_visibles_query(current_user)

    for d in dq.filter(or_(Dossier.numero_dossier.ilike(like), Dossier.intitule.ilike(like))) \
               .order_by(Dossier.numero_dossier).limit(5).all():
        resultats.append({
            'groupe': 'Dossiers', 'icone': 'bi-folder2-open',
            'label': f'{d.numero_dossier} — {d.intitule}',
            'sous': 'Dossier',
            'lien': url_for('dossiers', q=d.numero_dossier),
        })

    for t in tq.filter(Tache.titre.ilike(like)).order_by(Tache.id.desc()).limit(5).all():
        resultats.append({
            'groupe': 'Tâches', 'icone': 'bi-clipboard-check',
            'label': t.titre,
            'sous': 'Tâche · ' + (t.statut or '').replace('_', ' '),
            'lien': url_for('vue_tache', tache_id=t.id),
        })

    if role != 'membre':
        for m in mq.filter(or_(User.prenom.ilike(like), User.nom.ilike(like),
                               User.email.ilike(like))).order_by(User.prenom).limit(5).all():
            resultats.append({
                'groupe': 'Équipe', 'icone': 'bi-person',
                'label': f'{m.prenom} {m.nom}',
                'sous': m.poste or 'Membre',
                'lien': url_for('fiche_membre', user_id=m.id),
            })

    return jsonify({'ok': True, 'resultats': resultats[:15]})
