"""pennylane — integration Pennylane + error handlers (extrait de app/routes.py)."""
from flask import render_template, request, redirect, url_for, flash, jsonify, session
from flask_login import login_required, current_user
from . import app, db
from .models import Equipe, Dossier, PennylaneItem
import json
from datetime import date, datetime

def _rapport_cookies(info: dict) -> dict:
    """Vue « affichable » du nettoyage de cookies : des noms, jamais des valeurs."""
    return {
        'n': info.get('n', 0),
        'source': info.get('source', ''),
        'cles': info.get('cles', []),
        'critiques_manquants': info.get('critiques_manquants', []),
        'antibot_manquants': info.get('antibot_manquants', []),
        'avertissements': info.get('avertissements', []),
    }


@app.route('/pennylane/tva_session', methods=['POST'])
@login_required
def pennylane_tva_session():
    """Nettoie puis enregistre les cookies de session web Pennylane (persistés en BDD).

    Le texte collé peut être n'importe quoi de raisonnable : commande cURL
    complète, option -b, ligne Cookie:, ou liste brute.
    """
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès réservé aux administrateurs.'}), 403
    payload = request.get_json(silent=True) or request.form
    cookies = payload.get('cookies') or ''
    firm_id = payload.get('firm_id') or 76917
    from app.integrations.pennylane_web import set_web_session, test_web_session
    info = set_web_session(cookies, firm_id)
    if not info.get('ok'):
        return jsonify({'ok': False, 'message': info.get('message') or 'Collage illisible.',
                        'nettoyage': _rapport_cookies(info)})
    res = test_web_session()
    res['message'] = ' '.join(x for x in [(info.get('message') or ''), (res.get('message') or '')] if x)
    res['avertissements'] = info.get('avertissements') or []
    res['nettoyage'] = _rapport_cookies(info)
    return jsonify(res)


@app.route('/pennylane/tva_session_status')
@login_required
def pennylane_tva_session_status():
    """Statut de la session web (pour l'UI)."""
    from app.integrations.pennylane_web import has_web_session, test_web_session
    if not has_web_session():
        return jsonify({'ok': False, 'configured': False, 'message': 'Session non configurée.'})
    if current_user.role != 'admin':
        return jsonify({'ok': True, 'configured': True, 'message': 'Session active.'})
    res = test_web_session()
    res['configured'] = True
    return jsonify(res)


@app.route('/pennylane/tva_sync', methods=['POST'])
@login_required
def pennylane_tva_sync():
    """Démarre la synchro TVA en arrière-plan (admin).

    La synchro dure plusieurs minutes sur 53 dossiers : la garder dans la
    requête faisait couper la connexion par le proxy (corps vide côté JS).
    """
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès réservé aux administrateurs.'}), 403
    from app.integrations.pennylane_web import has_web_session
    if not has_web_session():
        return jsonify({'ok': False, 'message': 'Session web Pennylane non configurée (page Intégration).'}), 400
    from app.integrations.pl_sync_job import start
    return jsonify(start()), 202


@app.route('/checklist/pl_sync_dossier/<int:dossier_id>', methods=['POST'])
@login_required
def checklist_pl_sync_dossier(dossier_id):
    """Re-synchronise UN dossier depuis l'espace web Pennylane (bouton ⟳ de la grille).
    Accessible aux managers et admins (hamza peut relancer sans attendre l'heure :10)."""
    if current_user.role not in ('admin', 'manager'):
        return jsonify({'ok': False, 'message': 'Accès réservé aux managers.'}), 403
    from app.models import Dossier
    d = Dossier.query.get_or_404(dossier_id)
    if not (d.pennylane_customer_id or '').strip():
        # Auto-association via l'API Company (token du dossier puis global) :
        # le dossier a un token API dédié -> on retrouve le company ID tout seul.
        from app.integrations.pennylane import resolve_company_for_dossier
        res_auto = resolve_company_for_dossier(d)
        if res_auto.get('ok'):
            d.pennylane_customer_id = res_auto['company_id']
            db.session.commit()
            app.logger.info(f"Pennylane: dossier {d.numero_dossier} relié AUTO à company "
                            f"{res_auto['company_id']} via {res_auto.get('via')} (sync ⟳)")
        else:
            return jsonify({'ok': False,
                            'message': f"Dossier non relié et auto-association impossible : "
                                       f"{res_auto.get('message')}. Vérifiez le token API du dossier "
                                       f"ou faites l'association manuelle (admin)."}), 400
    from app.integrations.pennylane_web import has_web_session
    if not has_web_session():
        return jsonify({'ok': False, 'message': 'Session web Pennylane non configurée (page Intégration).'}), 400

    from app.integrations.pennylane_web import (fetch_vat_forms, _vat_taxe_for,
                                                _extract_period, _save_last_sync,
                                                FILED_STATUSES, ACCEPTED_STATUSES)
    from app.models import ChecklistEntry, TvaStatutPennylane
    from datetime import date as _date, datetime as _dt

    res = fetch_vat_forms(d.pennylane_customer_id)
    if not res['ok']:
        _save_last_sync(ok=False, message=f"{d.numero_dossier}: {res['message']}")
        return jsonify(res)
    if not (res['vat_returns'] or res['future_vat_returns']):
        _msg = (f"{d.numero_dossier} : Pennylane a répondu OK mais n'a retourné AUCUNE période "
                f"TVA — session à revérifier (page Intégration).")
        _save_last_sync(ok=False, message=_msg)
        return jsonify({'ok': False, 'message': _msg})

    taxe = _vat_taxe_for(d)
    statuts = 0
    forces_annules = 0
    synced = 0

    # Miroir + neutralisation des forçages manuels sur périodes connues de PL
    for vr in (res['vat_returns'] + res['future_vat_returns']):
        per = _extract_period(vr)
        if not per:
            continue
        y, mo = per
        if taxe == 'tva_trimestriel':
            mo = ((mo - 1) // 3) * 3 + 1
        st = (vr.get('status') or '').lower()
        st_row = TvaStatutPennylane.query.filter_by(dossier_id=d.id, annee=y, mois=mo).first()
        if not st_row:
            st_row = TvaStatutPennylane(dossier_id=d.id, annee=y, mois=mo)
            db.session.add(st_row)
        st_row.statut = st or 'unknown'
        st_row.deadline = vr.get('deadline') or None
        payable = vr.get('payable') or vr.get('amount_due') or vr.get('total_amount')
        try:
            st_row.montant = float(payable) if payable is not None else None
        except (TypeError, ValueError):
            st_row.montant = None
        st_row.date_sync = _dt.utcnow()
        statuts += 1
        old = ChecklistEntry.query.filter_by(dossier_id=d.id, taxe=taxe,
                                             annee=y, mois=mo, kind='depot').first()
        if old and old.pl_mode and not (old.declare or old.paye):
            db.session.delete(old)
            forces_annules += 1

    # Cases cochées : déclarations réellement faites dans PL
    for vr in res['vat_returns']:
        st = (vr.get('status') or '').lower()
        if st not in FILED_STATUSES:
            continue
        per = _extract_period(vr)
        if not per:
            continue
        y, mo = per
        if taxe == 'tva_trimestriel':
            mo = ((mo - 1) // 3) * 3 + 1
        e = ChecklistEntry.query.filter_by(dossier_id=d.id, taxe=taxe,
                                           annee=y, mois=mo, kind='depot').first()
        if not e:
            e = ChecklistEntry(dossier_id=d.id, taxe=taxe, annee=y, mois=mo, kind='depot')
            db.session.add(e)
        e.declare = True
        e.paye = (st == 'paid')
        e.pl_mode = True
        e.source = 'pennylane'
        synced += 1

    db.session.commit()
    msg = (f"{d.numero_dossier} : {statuts} statut(s) Pennylane enregistré(s), "
           f"{synced} case(s) cochée(s), {forces_annules} forçage(s) manuel(s) annulé(s).")
    # LIAISON Pennylane -> taches : déclaration en cours = tâche en cours,
    # déclaration acceptée = tâche terminée.
    try:
        from .checklist_link import appliquer_case_a_taches as _lk
        n_lk = 0
        for vr in res['vat_returns']:
            st = (vr.get('status') or '').lower()
            if st not in FILED_STATUSES:
                continue
            per = _extract_period(vr)
            if not per:
                continue
            y, mo = per
            if taxe == 'tva_trimestriel':
                mo = ((mo - 1) // 3) * 3 + 1
            n_lk += _lk(d.id, taxe, y, mo, 'depot', True,
                        source='auto_pennylane', email=False,
                        accepte=(st in ACCEPTED_STATUSES))
        if n_lk:
            db.session.commit()
            msg += f" {n_lk} tâche(s) deadline mise(s) à jour."
    except Exception as _lk_e:
        db.session.rollback()
        app.logger.warning(f"Liaison sync->taches {d.numero_dossier}: {_lk_e}")
    _save_last_sync(ok=True, message=msg)
    return jsonify({'ok': True, 'message': msg, 'statuts': statuts,
                    'synced': synced, 'forces_annules': forces_annules})


@app.route('/checklist/pl_sync_all', methods=['POST'])
@login_required
def checklist_pl_sync_all():
    """Resynchronise TOUS les dossiers reliés (bouton « Vérifier maintenant » de la grille).
    Accessible managers + admins — même logique que le passage automatique horaire."""
    if current_user.role not in ('admin', 'manager'):
        return jsonify({'ok': False, 'message': 'Accès réservé aux managers.'}), 403
    from app.integrations.pennylane_web import has_web_session
    if not has_web_session():
        return jsonify({'ok': False, 'message': 'Session web Pennylane non configurée (page Intégration).'}), 400
    # 53 dossiers = plusieurs minutes : on répond tout de suite et l'UI suit
    # l'avancement via /checklist/pl_sync_status (sinon le proxy coupe la
    # requête et le navigateur reçoit un JSON vide).
    from app.integrations.pl_sync_job import start
    return jsonify(start()), 202


@app.route('/checklist/pl_sync_status')
@login_required
def checklist_pl_sync_status():
    """Suivi de la synchro TVA lancée en arrière-plan (polling de l'UI)."""
    if current_user.role not in ('admin', 'manager'):
        return jsonify({'ok': False, 'message': 'Accès refusé.'}), 403
    from app.integrations.pl_sync_job import status
    etat = status()
    return jsonify({'ok': True,
                    'running': bool(etat.get('running')),
                    'perime': bool(etat.get('perime')),
                    'quand': etat.get('quand'),
                    'message': etat.get('message'),
                    'resultat': etat.get('resultat')})


@app.route('/pennylane/associer_dossier', methods=['POST'])
@login_required
def pennylane_associer_dossier():
    """Relie manuellement un dossier à une company Pennylane (admin).
    Nécessaire quand le matching automatique par nom/SIRET échoue
    (ex. Pro Store : nom client PL différent de l'intitulé du dossier)."""
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès réservé aux administrateurs.'}), 403
    from app.models import Dossier
    try:
        dossier_id = int(request.form.get('dossier_id') or 0)
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'message': 'Dossier invalide.'}), 400
    company_id = (request.form.get('company_id') or '').strip()
    if not dossier_id or not company_id:
        return jsonify({'ok': False, 'message': 'Dossier et company ID requis.'}), 400
    d = Dossier.query.get(dossier_id)
    if not d:
        return jsonify({'ok': False, 'message': 'Dossier introuvable.'}), 404
    d.pennylane_customer_id = company_id
    db.session.commit()
    app.logger.info(f"Pennylane: dossier {d.numero_dossier} (id {d.id}) relié manuellement à company {company_id}")
    return jsonify({'ok': True,
                    'message': f"Dossier {d.numero_dossier} relié à la company Pennylane {company_id}. "
                               f"Lance une synchro TVA pour récupérer les périodes."})


@app.route('/pennylane/auto_associer_dossier', methods=['POST'])
@login_required
def pennylane_auto_associer_dossier():
    """Retrouve AUTOMATIQUEMENT le company ID d'un dossier via l'API Company
    Pennylane (token du dossier en priorité, sinon token global du cabinet,
    match par nom normalisé + fallback /me) puis relie le dossier.
    Admin uniquement, comme l'association manuelle."""
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès réservé aux administrateurs.'}), 403
    from app.models import Dossier
    try:
        dossier_id = int(request.form.get('dossier_id') or 0)
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'message': 'Dossier invalide.'}), 400
    if not dossier_id:
        return jsonify({'ok': False, 'message': 'Dossier requis.'}), 400
    d = Dossier.query.get(dossier_id)
    if not d:
        return jsonify({'ok': False, 'message': 'Dossier introuvable.'}), 404
    from app.integrations.pennylane import resolve_company_for_dossier
    from app.integrations.pennylane_web import _save_last_sync
    res = resolve_company_for_dossier(d)
    if not res.get('ok'):
        msg = res.get('message') or 'Company introuvable.'
        _save_last_sync(ok=False, message=f"{d.numero_dossier}: auto-association échouée — {msg}")
        return jsonify({'ok': False, 'message': f"{d.numero_dossier} : {msg}"}), 400
    cid = res['company_id']
    if (d.pennylane_customer_id or '').strip() == cid:
        return jsonify({'ok': True,
                        'message': f"Dossier {d.numero_dossier} déjà relié à la company {cid}"
                                   f" ({res.get('company_name') or '?'})."})
    d.pennylane_customer_id = cid
    db.session.commit()
    app.logger.info(f"Pennylane: dossier {d.numero_dossier} (id {d.id}) relié AUTO à company {cid} via {res.get('via')}")
    _save_last_sync(ok=True,
                    message=f"{d.numero_dossier}: auto-association réussie → company {cid} "
                            f"({res.get('company_name') or '?'}, via {res.get('via')})")
    return jsonify({'ok': True,
                    'message': f"Dossier {d.numero_dossier} relié automatiquement à la company {cid}"
                               f" ({res.get('company_name') or '?'}). Lance une synchro TVA pour récupérer les périodes."})



@app.route('/pennylane/delier_dossier', methods=['POST'])
@login_required
def pennylane_delier_dossier():
    """Délie un dossier de sa company Pennylane (admin) et nettoie les traces
    de synchro : statuts TvaStatutPennylane + cases ChecklistEntry posées par la
    synchro (pl_mode=True). Les saisies 100% manuelles sont conservées.
    Utilisé pour tester l'affichage PL sur un autre dossier puis restaurer l'état."""
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès réservé aux administrateurs.'}), 403
    from app.models import Dossier, TvaStatutPennylane, ChecklistEntry
    try:
        dossier_id = int(request.form.get('dossier_id') or 0)
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'message': 'Dossier invalide.'}), 400
    d = Dossier.query.get(dossier_id)
    if not d:
        return jsonify({'ok': False, 'message': 'Dossier introuvable.'}), 404
    if not (d.pennylane_customer_id or '').strip():
        return jsonify({'ok': False, 'message': f'{d.numero_dossier} n\'est relié à aucune company.'}), 400
    n_st = TvaStatutPennylane.query.filter_by(dossier_id=d.id).delete()
    n_ce = ChecklistEntry.query.filter_by(dossier_id=d.id, pl_mode=True).delete()
    d.pennylane_customer_id = None
    db.session.commit()
    app.logger.info(f"Pennylane: dossier {d.numero_dossier} (id {d.id}) délié — {n_st} statut(s), {n_ce} case(s) synchro supprimée(s)")
    return jsonify({'ok': True,
                    'message': f"Dossier {d.numero_dossier} délié ({n_st} statut(s) PL, {n_ce} case(s) synchro supprimée(s))."})


def _pennylane_stats(dossiers_pl):
    """Stats réelles du dashboard Pennylane.

    Returns:
        (stats, nb_a_traiter, retard_ids)
        - stats : {'connectes', 'total', 'a_traiter', 'en_retard', 'sync_ok'}
        - nb_a_traiter : {dossier_id: nb items Pennylane à traiter}
        - retard_ids : set(dossier_id) en retard TVA (déclaration échue non faite)
    """
    from app.models import PennylaneItem, TvaStatutPennylane
    ids = [d.id for d in dossiers_pl]
    nb_a_traiter = {}
    retard_ids = set()
    if ids:
        # Items Pennylane "à traiter" par dossier
        rows = (db.session.query(PennylaneItem.dossier_id, db.func.count())
                .filter(PennylaneItem.dossier_id.in_(ids),
                        PennylaneItem.statut == 'a_traiter')
                .group_by(PennylaneItem.dossier_id).all())
        nb_a_traiter = {r[0]: r[1] for r in rows}
        # Dossiers en retard TVA : statut Pennylane "En retard" (to_do + deadline dépassée)
        for st in (TvaStatutPennylane.query
                   .filter(TvaStatutPennylane.dossier_id.in_(ids)).all()):
            try:
                if st.statut_affiche == 'En retard':
                    retard_ids.add(st.dossier_id)
            except Exception:
                pass
    connectes = sum(1 for d in dossiers_pl if d.pennylane_customer_id or d.pennylane_api_token)
    # Dossiers dont la synchro TVA Pennylane a déjà écrit au moins un statut
    sync_ok = 0
    if ids:
        sync_ok = (db.session.query(db.func.count(db.distinct(TvaStatutPennylane.dossier_id)))
                   .filter(TvaStatutPennylane.dossier_id.in_(ids)).scalar() or 0)
    stats = {
        'connectes': connectes,
        'total': len(dossiers_pl),
        'a_traiter': sum(nb_a_traiter.values()),
        'en_retard': len(retard_ids),
        'sync_ok': sync_ok,
    }
    return stats, nb_a_traiter, retard_ids


_PL_TEST_CACHE = {'token': None, 'ts': 0.0, 'res': None}


def _pl_test_connexion_cached(token, firm=False):
    """Test de connexion Pennylane mis en cache 10 min : evite un appel HTTP externe a chaque ouverture de la page."""
    import time
    from app.integrations.pennylane import test_connexion, test_connexion_firm
    fn = test_connexion_firm if firm else test_connexion
    if (_PL_TEST_CACHE['res'] is None or _PL_TEST_CACHE['token'] != token
            or _PL_TEST_CACHE.get('firm') != firm
            or time.time() - _PL_TEST_CACHE['ts'] > 600):
        _PL_TEST_CACHE.update(token=token, ts=time.time(), res=fn(token), firm=firm)
    return _PL_TEST_CACHE['res']


@app.route('/pennylane')
@login_required
def pennylane_page():
    """Page de configuration et statut de l'intégration Pennylane.
       Admin : configuration complète + vue globale.
       Manager : vue limitée aux dossiers de SES équipes (lecture seule)."""
    from app.integrations.pennylane import (get_pennylane_token, get_pennylane_firm_token,
                                           get_pennylane_effective_token)
    is_admin = current_user.role == 'admin'
    # Membre : lecture seule sur SES dossiers (collaborateur = lui-même)
    read_only = current_user.role == 'membre'
    if not is_admin and current_user.role not in ('manager', 'membre'):
        flash('Accès réservé aux administrateurs, managers et membres.', 'danger')
        return redirect(url_for('dashboard'))

    # Scoping des dossiers : admin voit tout, manager voit les dossiers de ses équipes,
    # membre voit uniquement les dossiers dont il est le collaborateur
    if is_admin:
        dossiers_pl = Dossier.query.order_by(Dossier.numero_dossier).all()
        equipes_list = Equipe.query.order_by(Equipe.nom).all()
    elif read_only:
        dossiers_pl = (Dossier.query.filter_by(collaborateur_id=current_user.id)
                       .order_by(Dossier.numero_dossier).all())
        equipes_list = []
    else:
        mes_equipes = Equipe.query.filter_by(manager_id=current_user.id).all()
        equipe_ids = [eq.id for eq in mes_equipes]
        dossiers_pl = Dossier.query.filter(Dossier.equipe_id.in_(equipe_ids)).order_by(Dossier.numero_dossier).all()
        equipes_list = mes_equipes

    # Grouper les dossiers associés par équipe
    # Un dossier est "connecté" s'il a un customer_id OU un token API dédié
    dossiers_associes = [d for d in dossiers_pl if d.pennylane_customer_id or d.pennylane_api_token]
    dossiers_non_associes = [d for d in dossiers_pl if not (d.pennylane_customer_id or d.pennylane_api_token)]
    par_equipe = {}
    for d in dossiers_associes:
        nom_eq = d.equipe.nom if d.equipe else 'Sans équipe'
        par_equipe.setdefault(nom_eq, []).append(d)

    # Stats dashboard (données réelles) + infos par dossier pour la grille
    stats, nb_a_traiter, retard_ids = _pennylane_stats(dossiers_pl)
    collaborateurs = {}
    for d in dossiers_pl:
        if d.collaborateur_id and d.collaborateur:
            collaborateurs[d.collaborateur_id] = f"{d.collaborateur.prenom} {d.collaborateur.nom}"
    regimes = sorted({(d.regime_tva or '').strip() for d in dossiers_pl if (d.regime_tva or '').strip()})

    token = get_pennylane_token()
    firm_token = get_pennylane_firm_token()
    effective_token = get_pennylane_effective_token()
    configured = bool(effective_token)
    test_result = None
    if configured and is_admin:
        try:
            test_result = _pl_test_connexion_cached(firm_token or token, firm=bool(firm_token))
        except Exception:
            test_result = {'ok': False, 'message': 'Erreur lors du test de connexion.'}
    # Dernier passage de la synchro TVA (auto ou manuel) — carte admin
    pl_last_sync = None
    if is_admin:
        try:
            import json as _json
            from app.models import AppSetting as _AppSetting
            _ls = _AppSetting.query.filter_by(cle='PENNYLANE_WEB_LAST_SYNC').first()
            if _ls and _ls.valeur:
                pl_last_sync = _json.loads(_ls.valeur)
        except Exception:
            pl_last_sync = None

    # --- Auto-vérification des NOUVEAUX documents à l'ouverture de la page ---
    # Render free met l'app en veille après ~15 min : le cron APScheduler
    # ne tourne presque jamais. On relance donc la détection (notifications +
    # emails) à chaque ouverture de /pennylane, au plus 1 fois par heure
    # (quota réseau Neon : la vérification relit tous les dossiers connectés).
    pl_auto_check = None
    # Auto-vérification globale réservée aux admins/managers (un membre n'y a pas accès)
    if not app.config.get('TESTING') and not read_only:
        try:
            import time as _time
            from app.integrations.pennylane import (allchk_status, allchk_running,
                                                   check_all_dossiers_async)
            _st = allchk_status()
            _last = 0.0
            if _st.get('quand'):
                from datetime import datetime as _dt
                try:
                    _last = _dt.fromisoformat(str(_st['quand']).replace('Z', '+00:00')).timestamp()
                except Exception:
                    _last = 0.0
            # Un « running » laissé par un process tué ne doit pas geler la
            # détection : allchk_running() écarte les verrous périmés.
            if not allchk_running(etat=_st) and (_time.time() - _last) > 3600:
                _res = check_all_dossiers_async()
                if _res.get('launched'):
                    pl_auto_check = 'Vérification automatique des nouveaux documents lancée.'
        except Exception as _e:
            app.logger.warning(f'pennylane auto-check: {_e}')

    # État du maintien automatique de session (cron externe toutes les 20 min)
    pl_keepalive = None
    if is_admin:
        try:
            from app.integrations.pennylane_web import etat_keepalive
            pl_keepalive = etat_keepalive() or None
        except Exception:
            pl_keepalive = None

    return render_template('pennylane.html', configured=configured, test_result=test_result,
                           pl_last_sync=pl_last_sync, pl_auto_check=pl_auto_check,
                           pl_keepalive=pl_keepalive,
                           is_admin=is_admin, read_only=read_only,
                           dossiers_associes=dossiers_associes, dossiers_non_associes=dossiers_non_associes,
                           par_equipe=par_equipe, equipes_list=equipes_list,
                           total_dossiers=len(dossiers_pl),
                           stats=stats, nb_a_traiter=nb_a_traiter, retard_ids=retard_ids,
                           collaborateurs=collaborateurs, regimes=regimes,
                           firm_configured=bool(firm_token),
                           firm_token_masque=('••••' + firm_token[-4:]) if firm_token and len(firm_token) > 4 else ('••••' if firm_token else ''),
                           token_masque=('••••' + token[-4:]) if token and len(token) > 4 else ('••••' if token else ''))


@app.route('/pennylane/data')
@login_required
def pennylane_data():
    """JSON temps réel du dashboard (stats + compteurs par dossier) — rafraîchi sans reload."""
    if current_user.role not in ('admin', 'manager', 'membre'):
        return jsonify({'ok': False, 'message': 'Accès refusé.'}), 403
    if current_user.role == 'admin':
        dossiers_pl = Dossier.query.order_by(Dossier.numero_dossier).all()
    elif current_user.role == 'membre':
        dossiers_pl = (Dossier.query.filter_by(collaborateur_id=current_user.id)
                       .order_by(Dossier.numero_dossier).all())
    else:
        equipe_ids = [eq.id for eq in Equipe.query.filter_by(manager_id=current_user.id).all()]
        dossiers_pl = (Dossier.query.filter(Dossier.equipe_id.in_(equipe_ids))
                       .order_by(Dossier.numero_dossier).all())
    stats, nb_a_traiter, retard_ids = _pennylane_stats(dossiers_pl)
    return jsonify({'ok': True, 'stats': stats,
                    'dossiers': [{'id': d.id,
                                  'a_traiter': nb_a_traiter.get(d.id, 0),
                                  'en_retard': d.id in retard_ids}
                                 for d in dossiers_pl]})


@app.route('/pennylane/dossier/<int:dossier_id>/marquer_traite', methods=['POST'])
@login_required
def pennylane_marquer_traite(dossier_id):
    """Marque TOUS les items 'à traiter' d'un dossier comme traités (action rapide de la grille)."""
    from app.models import PennylaneItem
    d = Dossier.query.get_or_404(dossier_id)
    # Un membre est en lecture seule sur Pennylane : il ne marque rien comme traité.
    if current_user.role == 'membre':
        return jsonify({'ok': False, 'message': 'Accès refusé : lecture seule.'}), 403
    if current_user.role != 'admin':
        if current_user.role == 'manager':
            equipe_ids = [eq.id for eq in Equipe.query.filter_by(manager_id=current_user.id).all()]
            if d.equipe_id not in equipe_ids:
                return jsonify({'ok': False, 'message': 'Accès refusé.'}), 403
        elif d.collaborateur_id != current_user.id:
            return jsonify({'ok': False, 'message': 'Accès refusé.'}), 403
    items = PennylaneItem.query.filter_by(dossier_id=d.id, statut='a_traiter').all()
    for it in items:
        it.statut = 'traite'
        it.statut_par_id = current_user.id
        it.statut_date = datetime.utcnow()
    db.session.commit()
    if items:
        try:
            from app.integrations.pennylane import invalidate_dossier_cache
            invalidate_dossier_cache(d.id)
        except Exception:
            pass
    return jsonify({'ok': True,
                    'message': f'{len(items)} élément(s) marqué(s) traité(s) pour {d.numero_dossier}.'})


@app.route('/pennylane/config', methods=['POST'])
@login_required
def pennylane_config():
    """Sauvegarde le token Pennylane (Company API) et teste la connexion."""
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès réservé aux administrateurs.'}), 403
    token = (request.form.get('api_token') or '').strip()
    from app.integrations.pennylane import save_pennylane_token, test_connexion
    save_pennylane_token(token)
    result = test_connexion(token) if token else {'ok': False, 'message': 'Token effacé.'}
    return jsonify(result)


@app.route('/pennylane/config/firm', methods=['POST'])
@login_required
def pennylane_config_firm():
    """Sauvegarde le token API Firm (cabinet) et teste la connexion."""
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès réservé aux administrateurs.'}), 403
    token = (request.form.get('firm_token') or '').strip()
    from app.integrations.pennylane import save_pennylane_firm_token, test_connexion_firm
    save_pennylane_firm_token(token)
    result = test_connexion_firm(token) if token else {'ok': False, 'message': 'Token Firm effacé.'}
    return jsonify(result)


@app.route('/pennylane/sync', methods=['POST'])
@login_required
def pennylane_sync():
    """Lance la synchronisation des dossiers avec les clients Pennylane."""
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès réservé aux administrateurs.'}), 403
    try:
        from app.integrations.pennylane import sync_dossiers_pennylane
        result = sync_dossiers_pennylane()
        return jsonify(result)
    except Exception as e:
        return jsonify({'ok': False, 'message': f'Erreur synchro: {str(e)}'})


@app.route('/pennylane/check_new_docs', methods=['POST'])
@login_required
def pennylane_check_new_docs():
    """Bouton « Vérifier les nouveaux documents » : lance (en arrière-plan)
    la détection des nouveaux documents/transactions sur TOUS les dossiers
    connectés -> notifications in-app + emails Brevo pour manager/collab."""
    if current_user.role not in ('admin', 'manager'):
        return jsonify({'ok': False, 'message': 'Accès réservé aux admins/managers.'}), 403
    from app.integrations.pennylane import check_all_dossiers_async, allchk_status
    res = check_all_dossiers_async()
    if res.get('launched'):
        return jsonify({'ok': True, 'running': True,
                        'message': 'Vérification lancée — les notifications partent '
                                   'au fur et à mesure de la détection.'})
    return jsonify({'ok': True, 'running': True,
                    'message': 'Une vérification est déjà en cours…'})


@app.route('/pennylane/check_new_docs_status')
@login_required
def pennylane_check_new_docs_status():
    """État de la vérification globale (pour le polling du bouton)."""
    if current_user.role not in ('admin', 'manager'):
        return jsonify({'ok': False, 'message': 'Accès refusé.'}), 403
    from app.integrations.pennylane import allchk_status_public
    return jsonify({'ok': True, 'etat': allchk_status_public()})


@app.route('/pennylane/dossier/<int:dossier_id>')
@login_required
def pennylane_dossier(dossier_id):
    """Données Pennylane associées à un dossier (factures, écritures)."""
    dossier = Dossier.query.get_or_404(dossier_id)
    # Scoping par équipe/manager : chaque manager ne voit que les dossiers de SES équipes
    if current_user.role == 'admin':
        pass  # admin voit tout
    elif current_user.role == 'manager':
        mes_equipes_ids = [eq.id for eq in Equipe.query.filter_by(manager_id=current_user.id).all()]
        if dossier.equipe_id not in mes_equipes_ids:
            flash('Accès refusé : ce dossier ne fait pas partie de vos équipes.', 'danger')
            return redirect(url_for('dossiers'))
    elif current_user.role == 'membre':
        # Membre : lecture seule, uniquement sur ses propres dossiers
        if dossier.collaborateur_id != current_user.id:
            flash('Accès refusé : ce dossier ne vous est pas attribué.', 'danger')
            return redirect(url_for('dossiers'))
    else:
        flash('Accès refusé.', 'danger')
        return redirect(url_for('dossiers'))
    try:
        from app.integrations.pennylane import get_dossier_pennylane_data
        data = get_dossier_pennylane_data(dossier)
    except Exception as e:
        import traceback
        app.logger.error(f'pennylane_dossier {dossier_id}: {e}\n{traceback.format_exc()}')
        data = {'ok': False, 'message': str(e), 'factures': [], 'factures_fournisseurs': [],
                'ecritures': [], 'transactions': [], 'source_token': None}

    # Fusionner les 3 natures en une seule liste pour le tableau unifié
    lignes = []
    # Indexer les PennylaneItem (type, api_id) -> db_id
    pl_items_db = {(it.item_type, it.item_id): it.id
                   for it in PennylaneItem.query.filter_by(dossier_id=dossier.id).all()}
    for f in data.get('factures', []):
        lignes.append({
            'nature': 'vente',
            'nature_label': 'Vente',
            'numero': f.get('numero') or '—',
            'date': (f.get('date') or '')[:10],
            'libelle': f.get('numero') or '—',
            'montant': f.get('montant_ttc'),
            'statut_fr': f.get('statut_fr') or '',
            'statut_traitement': f.get('statut_traitement') or 'a_traiter',
            'item_id': f.get('id'),
            'db_id': pl_items_db.get(('facture_vente', str(f.get('id') or ''))),
            'ajout_date': str(f.get('ajout_date') or ''),
            'nouveau': f.get('nouveau', False),
        })
    for f in data.get('factures_fournisseurs', []):
        lignes.append({
            'nature': 'achat',
            'nature_label': 'Achat',
            'numero': f.get('numero') or '—',
            'date': (f.get('date') or '')[:10],
            'libelle': f.get('numero') or '—',
            'montant': f.get('montant_ttc'),
            'statut_fr': f.get('statut_fr') or '',
            'statut_traitement': f.get('statut_traitement') or 'a_traiter',
            'item_id': f.get('id'),
            'db_id': pl_items_db.get(('facture_achat', str(f.get('id') or ''))),
            'ajout_date': str(f.get('ajout_date') or ''),
            'nouveau': f.get('nouveau', False),
        })
    for t in data.get('transactions', []):
        lignes.append({
            'nature': 'banque',
            'nature_label': 'Flux bancaire',
            'numero': t.get('libelle') or '—',
            'date': (t.get('date') or '')[:10],
            'libelle': t.get('libelle') or '—',
            'montant': t.get('montant'),
            'statut_fr': t.get('statut_fr') or '',
            'statut_traitement': t.get('statut_traitement') or 'a_traiter',
            'item_id': t.get('id'),
            'db_id': pl_items_db.get(('transaction', str(t.get('id') or ''))),
            'ajout_date': str(t.get('ajout_date') or ''),
            'nouveau': t.get('nouveau', False),
        })
    # Extrait l'exercice (année) de la date d'émission
    for l in lignes:
        try:
            y = (l['date'] or '')[:4]
            l['exercice'] = int(y) if y.isdigit() and 2000 <= int(y) <= 2100 else None
        except (ValueError, IndexError):
            l['exercice'] = None

    # Filtre par exercice (défaut : année en cours, comme Pennylane)
    try:
        exercice_filtre = int(request.args.get('exercice') or str(date.today().year))
    except (ValueError, TypeError):
        exercice_filtre = date.today().year
    lignes_filtrees = [l for l in lignes if l['exercice'] == exercice_filtre]

    # Tri : les plus récents en premier
    lignes_filtrees.sort(key=lambda x: (x['date'] or ''), reverse=True)

    # Filtre par nature côté serveur ('', 'vente', 'achat', 'banque') — compteurs TOUJOURS justes
    nature_filtre = request.args.get('nature') or ''
    if nature_filtre not in ('', 'vente', 'achat', 'banque'):
        nature_filtre = ''
    lignes_affichees = [l for l in lignes_filtrees if not nature_filtre or l['nature'] == nature_filtre]

    def _ftab(sf):
        """Mapping statut Pennylane -> onglet (identique au data-ftab du template).
        3 statuts : À traiter (ex-Prétraité fusionné), Traité, Archivé."""
        if sf == 'Archivé':
            return 'archive'
        if sf in ('Traité', 'Avoir', 'Annulé'):
            return 'traite'
        # 'Prétraité' (anciennes chaînes en cache DB) fusionné dans À traiter
        return 'a_traiter'

    data['lignes'] = lignes_affichees
    data['exercice_actif'] = exercice_filtre
    data['nature_actif'] = nature_filtre
    data['nb_total'] = len(lignes_filtrees)
    data['nb_ventes'] = sum(1 for l in lignes_filtrees if l['nature'] == 'vente')
    data['nb_achats'] = sum(1 for l in lignes_filtrees if l['nature'] == 'achat')
    data['nb_banque'] = sum(1 for l in lignes_filtrees if l['nature'] == 'banque')
    # Compteurs d'onglets : dérivés du statut PENNYLANE (statut_fr), même mapping que data-ftab
    data['cnt_toutes'] = len(lignes_affichees)
    data['cnt_a_traiter'] = sum(1 for l in lignes_affichees if _ftab(l['statut_fr']) in ('a_traiter', 'pretraite'))
    data['cnt_traite'] = sum(1 for l in lignes_affichees if _ftab(l['statut_fr']) == 'traite')
    data['cnt_archive'] = sum(1 for l in lignes_affichees if _ftab(l['statut_fr']) == 'archive')

    data['nb_a_traiter'] = sum(1 for l in lignes_filtrees if _ftab(l['statut_fr']) in ('a_traiter', 'pretraite'))
    data['nb_traite'] = sum(1 for l in lignes_filtrees if _ftab(l['statut_fr']) == 'traite')
    data['nb_archive'] = sum(1 for l in lignes_filtrees if _ftab(l['statut_fr']) == 'archive')

    # JSON compact de toutes les lignes (rendu + filtres 100% client, zéro rechargement)
    data['lignes_json'] = json.dumps([{
        'n': l['nature'], 'f': _ftab(l['statut_fr']), 'sf': l['statut_fr'],
        'num': l['libelle'] or '—', 'd': (l['date'] or ''),
        'ad': (l['ajout_date'] or ''), 'm': l['montant'],
        'st': l['statut_traitement'] or 'a_traiter', 'id': l['db_id'],
        'nw': bool(l['nouveau']),
    } for l in lignes_filtrees], separators=(',', ':'), ensure_ascii=False)

    return render_template('pennylane_dossier.html', dossier=dossier, data=data,
                           read_only=(current_user.role == 'membre'))







@app.route('/pennylane/item/<int:item_db_id>/statut', methods=['POST'])
@login_required
def pennylane_item_statut(item_db_id):
    """Change le statut de traitement d'un item Pennylane (a_traiter / traite / ignore)."""
    from app.models import PennylaneItem
    if current_user.role == 'membre':
        return jsonify({'ok': False, 'message': 'Accès refusé : lecture seule.'}), 403
    item = PennylaneItem.query.get_or_404(item_db_id)
    dossier = Dossier.query.get_or_404(item.dossier_id)

    # Scoping : admin, manager de l'équipe du dossier, ou collaborateur du dossier
    if current_user.role != 'admin':
        mes_equipes_ids = [eq.id for eq in Equipe.query.filter_by(manager_id=current_user.id).all()]
        if item.dossier_id not in [d.id for d in Dossier.query.filter(
                Dossier.equipe_id.in_(mes_equipes_ids)).all()] and dossier.collaborateur_id != current_user.id:
            return jsonify({'ok': False, 'message': 'Accès refusé'}), 403

    statut = (request.json or {}).get('statut') if request.is_json else request.form.get('statut')
    if statut not in ('a_traiter', 'traite', 'ignore'):
        return jsonify({'ok': False, 'message': 'Statut invalide'}), 400

    item.statut = statut
    item.statut_par_id = current_user.id
    item.statut_date = datetime.utcnow()
    db.session.commit()
    try:
        from app.integrations.pennylane import invalidate_dossier_cache
        invalidate_dossier_cache(item.dossier_id)
    except Exception:
        pass
    return jsonify({'ok': True, 'statut': statut})


@app.route('/pennylane/items/statut_bulk', methods=['POST'])
@login_required
def pennylane_items_statut_bulk():
    """Change le statut de plusieurs items Pennylane en une fois."""
    from app.models import PennylaneItem
    if current_user.role == 'membre':
        return jsonify({'ok': False, 'message': 'Accès refusé : lecture seule.'}), 403
    payload = request.get_json(silent=True) or {}
    ids = payload.get('ids') or []
    statut = payload.get('statut')
    if not ids or statut not in ('a_traiter', 'traite', 'ignore'):
        return jsonify({'ok': False, 'message': 'Paramètres invalides'}), 400

    items = PennylaneItem.query.filter(PennylaneItem.id.in_(ids)).all()
    updated = 0
    for item in items:
        dossier = Dossier.query.get_or_404(item.dossier_id)
        # Scoping : admin, manager de l'équipe du dossier, ou collaborateur du dossier
        if current_user.role != 'admin':
            mes_equipes_ids = [eq.id for eq in Equipe.query.filter_by(manager_id=current_user.id).all()]
            dossiers_autorises = [d.id for d in Dossier.query.filter(
                Dossier.equipe_id.in_(mes_equipes_ids)).all()]
            if item.dossier_id not in dossiers_autorises and dossier.collaborateur_id != current_user.id:
                continue  # skip les items non autorisés
        item.statut = statut
        item.statut_par_id = current_user.id
        item.statut_date = datetime.utcnow()
        updated += 1
    db.session.commit()
    if updated:
        dossier_ids = {it.dossier_id for it in items}
        try:
            from app.integrations.pennylane import invalidate_dossier_cache
            for did in dossier_ids:
                invalidate_dossier_cache(did)
        except Exception:
            pass
    return jsonify({'ok': True, 'updated': updated})


@app.route('/pennylane/check/<int:dossier_id>', methods=['POST'])
@login_required
def pennylane_check(dossier_id):
    """Vérifie les nouveaux documents/transactions Pennylane d'un dossier (à la demande).
    Lance aussi la synchro TVA pour ce dossier (checklist + notifications)."""
    dossier = Dossier.query.get_or_404(dossier_id)

    # Même scoping que pennylane_dossier
    if current_user.role != 'admin':
        mes_equipes_ids = [eq.id for eq in Equipe.query.filter_by(manager_id=current_user.id).all()]
        if dossier.equipe_id not in mes_equipes_ids and dossier.collaborateur_id != current_user.id:
            return jsonify({'ok': False, 'message': 'Accès refusé'}), 403

    from app.integrations.pennylane import get_dossier_pennylane_data
    data = get_dossier_pennylane_data(dossier, force_refresh=True)

    # --- SYNC TVA du dossier : déclenche checklist + notifications ---
    tva_info = None
    try:
        from .integrations.pennylane_web import (fetch_vat_forms, _vat_taxe_for, _extract_period,
                                                  FILED_STATUSES, ACCEPTED_STATUSES)
        from app.models import ChecklistEntry, TvaStatutPennylane
        from datetime import date as _date, datetime as _dt

        if dossier.pennylane_customer_id:
            res_vat = fetch_vat_forms(dossier.pennylane_customer_id)
            if res_vat.get('ok') and (res_vat.get('vat_returns') or res_vat.get('future_vat_returns')):
                taxe = _vat_taxe_for(dossier)
                statuts = 0
                synced = 0
                forces_annules = 0
                for vr in (res_vat['vat_returns'] + res_vat['future_vat_returns']):
                    per = _extract_period(vr)
                    if not per:
                        continue
                    y, mo = per
                    if taxe == 'tva_trimestriel':
                        mo = ((mo - 1) // 3) * 3 + 1
                    st = (vr.get('status') or '').lower()
                    st_row = TvaStatutPennylane.query.filter_by(dossier_id=dossier.id, annee=y, mois=mo).first()
                    if not st_row:
                        st_row = TvaStatutPennylane(dossier_id=dossier.id, annee=y, mois=mo)
                        db.session.add(st_row)
                    st_row.statut = st or 'unknown'
                    st_row.deadline = vr.get('deadline') or None
                    payable = vr.get('payable') or vr.get('amount_due') or vr.get('total_amount')
                    try:
                        st_row.montant = float(payable) if payable is not None else None
                    except (TypeError, ValueError):
                        st_row.montant = None
                    st_row.date_sync = _dt.utcnow()
                    statuts += 1
                    old = ChecklistEntry.query.filter_by(dossier_id=dossier.id, taxe=taxe,
                                                          annee=y, mois=mo, kind='depot').first()
                    if old and old.pl_mode and not (old.declare or old.paye):
                        db.session.delete(old)
                        forces_annules += 1
                for vr in res_vat['vat_returns']:
                    st = (vr.get('status') or '').lower()
                    if st not in FILED_STATUSES:
                        continue
                    per = _extract_period(vr)
                    if not per:
                        continue
                    y, mo = per
                    if taxe == 'tva_trimestriel':
                        mo = ((mo - 1) // 3) * 3 + 1
                    e = ChecklistEntry.query.filter_by(dossier_id=dossier.id, taxe=taxe,
                                                        annee=y, mois=mo, kind='depot').first()
                    if not e:
                        e = ChecklistEntry(dossier_id=dossier.id, taxe=taxe, annee=y, mois=mo, kind='depot')
                        db.session.add(e)
                    e.declare = True
                    e.paye = (st == 'paid')
                    e.pl_mode = True
                    e.source = 'pennylane'
                    synced += 1
                    try:
                        from .checklist_link import appliquer_case_a_taches as _lk
                        _lk(dossier.id, taxe, y, mo, 'depot', True,
                            source='auto_pennylane', email=False,
                            accepte=(st in ACCEPTED_STATUSES))
                    except Exception:
                        pass
                db.session.commit()
                tva_info = {'ok': True, 'statuts': statuts, 'synced': synced,
                            'forces_annules': forces_annules}
            else:
                tva_info = {'ok': False, 'message': res_vat.get('message', 'Aucune période TVA')}
        else:
            tva_info = {'ok': False, 'message': 'Dossier non relié à Pennylane'}
    except Exception as _e:
        app.logger.warning(f"pennylane_check TVA sync error {dossier_id}: {_e}")
        tva_info = {'ok': False, 'message': str(_e)}

    resp = {'ok': data.get('ok'),
            'nouveaux': data.get('nouveaux', []),
            'resume': data.get('resume_nouveaux', ''),
            'message': data.get('message', ''),
            'tva_sync': tva_info}
    # SONDE TEMPORAIRE (diagnostic compteurs) — à retirer après diagnostic
    if data.get('debug_probe'):
        resp['debug_probe'] = data['debug_probe']
    return resp


@app.route('/pennylane/tva_sync_selected', methods=['POST'])
@login_required
def pennylane_tva_sync_selected():
    """Synchro TVA pour les dossiers sélectionnés (JSON list d'ids).
    Admin + managers."""
    if current_user.role not in ('admin', 'manager'):
        return jsonify({'ok': False, 'message': 'Accès réservé aux admins/managers.'}), 403
    from app.integrations.pennylane_web import (has_web_session, fetch_vat_forms,
                                                _vat_taxe_for, _extract_period,
                                                FILED_STATUSES, ACCEPTED_STATUSES)
    from app.models import ChecklistEntry, TvaStatutPennylane, Dossier
    if not has_web_session():
        return jsonify({'ok': False, 'message': 'Session web Pennylane non configurée.'}), 400

    payload = request.get_json(silent=True) or {}
    dossier_ids = payload.get('dossier_ids') or []
    if not dossier_ids:
        return jsonify({'ok': False, 'message': 'Aucun dossier sélectionné.'}), 400

    # Scoping manager : ne voir que ses dossiers
    if current_user.role == 'manager':
        mes_equipes = Equipe.query.filter_by(manager_id=current_user.id).all()
        equipe_ids = {eq.id for eq in mes_equipes}
        dossiers_dispo = {d.id for d in Dossier.query.filter(
            Dossier.equipe_id.in_(equipe_ids)).all()}
        dossier_ids = [did for did in dossier_ids if did in dossiers_dispo]

    total = len(dossier_ids)
    synced = 0
    statuts_total = 0
    forces_annules = 0
    erreurs = []
    auto_associes = 0

    for did in dossier_ids:
        d = Dossier.query.get(did)
        if not d:
            erreurs.append(f'Dossier {did} introuvable')
            continue
        if not (d.pennylane_customer_id or '').strip():
            # Auto-association
            from app.integrations.pennylane import resolve_company_for_dossier
            res_auto = resolve_company_for_dossier(d)
            if res_auto.get('ok'):
                d.pennylane_customer_id = res_auto['company_id']
                db.session.commit()
                auto_associes += 1
            else:
                erreurs.append(f'{d.numero_dossier}: pas de customer_id')
                continue
        res = fetch_vat_forms(d.pennylane_customer_id)
        if not res.get('ok'):
            erreurs.append(f'{d.numero_dossier}: {res.get("message", "erreur")}')
            continue
        if not (res.get('vat_returns') or res.get('future_vat_returns')):
            continue
        taxe = _vat_taxe_for(d)
        d_statuts = 0
        d_synced = 0
        d_forces = 0
        for vr in (res['vat_returns'] + res['future_vat_returns']):
            per = _extract_period(vr)
            if not per:
                continue
            y, mo = per
            if taxe == 'tva_trimestriel':
                mo = ((mo - 1) // 3) * 3 + 1
            st = (vr.get('status') or '').lower()
            st_row = TvaStatutPennylane.query.filter_by(dossier_id=d.id, annee=y, mois=mo).first()
            if not st_row:
                st_row = TvaStatutPennylane(dossier_id=d.id, annee=y, mois=mo)
                db.session.add(st_row)
            st_row.statut = st or 'unknown'
            st_row.deadline = vr.get('deadline') or None
            payable = vr.get('payable') or vr.get('amount_due') or vr.get('total_amount')
            try:
                st_row.montant = float(payable) if payable is not None else None
            except (TypeError, ValueError):
                st_row.montant = None
            st_row.date_sync = datetime.utcnow()
            d_statuts += 1
            old = ChecklistEntry.query.filter_by(dossier_id=d.id, taxe=taxe,
                                                         annee=y, mois=mo, kind='depot').first()
            if old and old.pl_mode and not (old.declare or old.paye):
                db.session.delete(old)
                d_forces += 1
        for vr in res['vat_returns']:
            st = (vr.get('status') or '').lower()
            if st not in FILED_STATUSES:
                continue
            per = _extract_period(vr)
            if not per:
                continue
            y, mo = per
            if taxe == 'tva_trimestriel':
                mo = ((mo - 1) // 3) * 3 + 1
            e = ChecklistEntry.query.filter_by(dossier_id=d.id, taxe=taxe,
                                                    annee=y, mois=mo, kind='depot').first()
            if not e:
                e = ChecklistEntry(dossier_id=d.id, taxe=taxe, annee=y, mois=mo, kind='depot')
                db.session.add(e)
            e.declare = True
            e.paye = (st == 'paid')
            e.pl_mode = True
            e.source = 'pennylane'
            d_synced += 1
            try:
                from .checklist_link import appliquer_case_a_taches as _lk
                _lk(d.id, taxe, y, mo, 'depot', True,
                    source='auto_pennylane', email=False,
                    accepte=(st in ACCEPTED_STATUSES))
            except Exception:
                pass
        db.session.commit()
        synced += d
        statuts_total += d_statuts
        forces_annules += d_forces

    msg = (f'{synced}/{total} dossier(s) synchro TVA — '
           f'{statuts_total} statut(s) écrit, {forces_annules} forçage(s) annulé(s).')
    if auto_associes:
        msg += f' {auto_associes} auto-associé(s).'
    if erreurs:
        msg += f' {len(erreurs)} erreur(s).'

    return jsonify({'ok': True, 'message': msg, 'synced': synced,
                     'statuts': statuts_total, 'forces_annules': forces_annules,
                     'erreurs': erreurs[:10], 'auto_associes': auto_associes})


@app.route('/pennylane/portefeuille/analyser', methods=['POST'])
@login_required
def pennylane_portefeuille_analyser():
    """Sonde « Portefeuille » : rejoue l'appel collé depuis le navigateur et
    décrit la structure renvoyée (clients, champs, pagination), sans jamais
    exposer les cookies de session."""
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès réservé aux administrateurs.'}), 403
    payload = request.get_json(silent=True) or request.form
    texte = (payload.get('requete') or '').strip()
    if not texte:
        return jsonify({'ok': False,
                        'message': 'Colle d\'abord l\'appel du Portefeuille (Copier comme cURL).'}), 400
    if len(texte) > 3_000_000:
        return jsonify({'ok': False,
                        'message': 'Collage trop volumineux — limite 3 Mo.'}), 413
    from app.integrations.pl_portefeuille import analyser
    return jsonify(analyser(texte))


_PORTEFEUILLE_CLE = 'PENNYLANE_PORTEFEUILLE'
_PORTEFEUILLE_CHAMPS = ('pl_id', 'nom', 'client_code', 'numero_propose', 'siren',
                        'regime_tva', 'frequence_tva', 'regime_fiscale',
                        'forme_juridique')


def _sauver_portefeuille(lignes, meta):
    """Enregistre le portefeuille récupéré : plus besoin de recoller le collage
    à la prochaine visite."""
    from app.models import AppSetting
    obj = {
        'quand': datetime.utcnow().isoformat(timespec='seconds') + 'Z',
        'total': len(lignes),
        'pages': meta.get('pages'),
        'origine': meta.get('origine'),
        'sources': meta.get('sources'),
        'session_origine': meta.get('session_origine'),
        'erreurs': (meta.get('erreurs') or [])[:20],
        'societes': [{**{k: l.get(k) for k in _PORTEFEUILLE_CHAMPS},
                      'collab_pl': l.get('collab_pl')} for l in lignes],
    }
    try:
        row = AppSetting.query.filter_by(cle=_PORTEFEUILLE_CLE).first()
        if row is None:
            row = AppSetting(cle=_PORTEFEUILLE_CLE)
            db.session.add(row)
        row.valeur = json.dumps(obj, ensure_ascii=False)
        row.type_valeur = 'json'
        row.service = 'pennylane'
        db.session.commit()
        return obj
    except Exception:
        db.session.rollback()
        return None


def _charger_portefeuille():
    from app.models import AppSetting
    row = AppSetting.query.filter_by(cle=_PORTEFEUILLE_CLE).first()
    if not row or not row.valeur:
        return None
    try:
        obj = json.loads(row.valeur)
    except ValueError:
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get('societes'), list):
        return None
    return obj


def _enrichir_portefeuille(lignes):
    """Rapproche chaque société des dossiers et des utilisateurs actuels."""
    from app.models import User
    users = User.query.order_by(User.nom.asc()).all()
    par_email = {(u.email or '').lower(): u for u in users}
    dossiers = Dossier.query.with_entities(
        Dossier.id, Dossier.numero_dossier, Dossier.pennylane_customer_id,
        Dossier.siren).all()
    par_pl = {d.pennylane_customer_id: d for d in dossiers if d.pennylane_customer_id}
    par_siren = {d.siren: d for d in dossiers if d.siren}
    numeros = {d.numero_dossier for d in dossiers}

    for ligne in lignes:
        cp = ligne.get('collab_pl') or {}
        u = par_email.get((cp.get('email') or '').lower())
        ligne['collab_id'] = u.id if u else None
        ligne['collab_jmh'] = u.nom_complet() if u else ''
        ex = par_pl.get(str(ligne.get('pl_id'))) or (
            par_siren.get(ligne.get('siren')) if ligne.get('siren') else None)
        ligne['existe_id'] = ex.id if ex else None
        ligne['existe_numero'] = ex.numero_dossier if ex else None
        ligne['numero_manquant'] = not ligne.get('numero_propose')
        ligne['numero_occupe'] = bool(ligne.get('numero_propose')
                                      and ligne['numero_propose'] in numeros)
    return users


@app.route('/pennylane/portefeuille/etat', methods=['GET'])
@login_required
def pennylane_portefeuille_etat():
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès réservé aux administrateurs.'}), 403
    obj = _charger_portefeuille()
    if not obj:
        return jsonify({'ok': True, 'enregistre': False})
    return jsonify({'ok': True, 'enregistre': True, 'quand': obj.get('quand'),
                    'total': obj.get('total'), 'pages': obj.get('pages'),
                    'sources': obj.get('sources'),
                    'erreurs': len(obj.get('erreurs') or [])})


def _slug_portefeuille(nom):
    import re as _re
    import unicodedata
    s = unicodedata.normalize('NFKD', nom or '')
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return _re.sub(r'[^A-Za-z0-9]+', ' ', s).strip().upper()[:50]


def _fusionner_portefeuille(lignes, source, meta_in):
    """Fusionne les lignes d'une source ('api_firm' ou 'web') avec le
    portefeuille enregistré puis sauvegarde la liste combinée."""
    from app.integrations.pl_portefeuille import fusionner_societes
    existant = _charger_portefeuille()
    base = existant.get('societes') if existant else []
    sources = dict((existant or {}).get('sources') or {})
    if not sources and existant and existant.get('origine'):
        sources[existant.get('origine')] = len(base)
    fusion, ajoutes = fusionner_societes(base, lignes, ecraser=(source == 'web'))
    for ligne in fusion:
        if not ligne.get('numero_propose') and ligne.get('nom'):
            ligne['numero_propose'] = _slug_portefeuille(ligne['nom'])
    fusion.sort(key=lambda l: (l.get('nom') or '').lower())
    sources[source] = len(lignes)
    sources = {k: v for k, v in sources.items() if v}
    pages = max(int(meta_in.get('pages') or 1),
                int((existant or {}).get('pages') or 1))
    erreurs = list((existant or {}).get('erreurs') or [])
    for e in meta_in.get('erreurs') or []:
        if e not in erreurs:
            erreurs.append(e)
    meta = {'pages': pages,
            'origine': '+'.join(sorted(sources)) or source,
            'sources': sources,
            'session_origine': meta_in.get('session_origine'),
            'erreurs': erreurs[:20]}
    obj = _sauver_portefeuille(fusion, meta)
    return fusion, (obj or {'quand': None, 'total': len(fusion), **meta}), ajoutes


@app.route('/pennylane/portefeuille/firm', methods=['POST'])
@login_required
def pennylane_portefeuille_firm():
    """Charge le portefeuille depuis l'API Firm (sans session web ni cURL)."""
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès réservé aux administrateurs.'}), 403
    from app.integrations.pennylane import (get_pennylane_firm_token,
                                            list_companies,
                                            test_connexion_firm)
    from app.integrations.pl_portefeuille import normaliser_societes
    firm_tok = (get_pennylane_firm_token() or '').strip()
    if not firm_tok:
        return jsonify({'ok': False,
                        'message': "Token API Firm non configuré — renseigne-le dans "
                                   "« Token API Firm » ci-dessus."})
    societes = list_companies(token=firm_tok)
    if not societes:
        test = test_connexion_firm(firm_tok)
        return jsonify({'ok': False,
                        'message': test.get('message')
                        if not test.get('ok') else "L'API Firm n'a renvoyé aucune société."})
    lignes = normaliser_societes(societes)
    if not lignes:
        return jsonify({'ok': False, 'message': 'Réponse API Firm illisible.'})
    pages = max(1, (len(societes) + 999) // 1000)
    meta_in = {'pages': pages, 'origine': 'api_firm', 'erreurs': []}
    lignes, meta, ajoutes = _fusionner_portefeuille(lignes, 'api_firm', meta_in)
    users = _enrichir_portefeuille(lignes)
    return jsonify({'ok': True, 'total': len(lignes), 'pages': meta.get('pages'),
                    'origine': meta.get('origine'), 'erreurs': meta.get('erreurs'),
                    'sources': meta.get('sources'), 'ajoutes': ajoutes,
                    'snapshot': {'quand': meta.get('quand'),
                                 'total': meta.get('total') or len(lignes),
                                 'pages': meta.get('pages')},
                    'societes': lignes,
                    'users': [{'id': u.id, 'label': u.nom_complet()} for u in users]})


@app.route('/pennylane/portefeuille/apercu', methods=['POST'])
@login_required
def pennylane_portefeuille_apercu():
    """Récupère tout le portefeuille Pennylane (ou recharge l'enregistrement)
    et prépare l'aperçu d'import : numéro proposé, régime TVA/fiscal déduit,
    collaborateur JMH rapproché par e-mail, dossiers déjà présents."""
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès réservé aux administrateurs.'}), 403
    payload = request.get_json(silent=True) or request.form
    texte = (payload.get('requete') or '').strip()

    if texte:
        if len(texte) > 3_000_000:
            return jsonify({'ok': False, 'message': 'Collage trop volumineux — limite 3 Mo.'}), 413
        from app.integrations.pl_portefeuille import (normaliser_societes,
                                                      recuperer_portefeuille)
        res = recuperer_portefeuille(texte)
        if not res.get('ok'):
            return jsonify(res)
        lignes = normaliser_societes(res['societes'])
        meta_in = {'pages': res.get('pages'), 'origine': 'web',
                   'erreurs': res.get('erreurs') or [],
                   'session_origine': res.get('origine')}
        lignes, meta, ajoutes = _fusionner_portefeuille(lignes, 'web', meta_in)
    else:
        obj = _charger_portefeuille()
        if not obj:
            return jsonify({'ok': False,
                            'message': "Aucun portefeuille enregistré pour "
                                       "l'instant — colle le collage et clique "
                                       "« Charger le portefeuille »."})
        lignes = obj['societes']
        meta = obj
        ajoutes = 0

    users = _enrichir_portefeuille(lignes)
    return jsonify({'ok': True, 'total': len(lignes), 'pages': meta.get('pages'),
                    'origine': meta.get('origine'), 'erreurs': meta.get('erreurs'),
                    'sources': meta.get('sources'),
                    'session_origine': meta.get('session_origine'),
                    'ajoutes': ajoutes,
                    'snapshot': {'quand': meta.get('quand'),
                                 'total': meta.get('total') or len(lignes),
                                 'pages': meta.get('pages')},
                    'societes': lignes,
                    'users': [{'id': u.id, 'label': u.nom_complet()} for u in users]})


@app.route('/pennylane/portefeuille/importer', methods=['POST'])
@login_required
def pennylane_portefeuille_importer():
    """Crée en lot les dossiers validés dans l'aperçu (admin)."""
    if current_user.role != 'admin':
        return jsonify({'ok': False, 'message': 'Accès réservé aux administrateurs.'}), 403
    import re as _re
    payload = request.get_json(silent=True) or {}
    lignes = payload.get('lignes') or []
    if not isinstance(lignes, list) or not lignes:
        return jsonify({'ok': False, 'message': 'Aucune ligne à importer.'}), 400
    if len(lignes) > 2000:
        return jsonify({'ok': False, 'message': 'Maximum 2000 dossiers par import.'}), 400

    from app.models import User
    existants_num = {n for (n,) in Dossier.query.with_entities(Dossier.numero_dossier).all()}
    existants_pl = {p for (p,) in Dossier.query.with_entities(
        Dossier.pennylane_customer_id).all() if p}
    users = {u.id: u for u in User.query.all()}
    tva_ok = {'mensuel': 'mensuelle', 'trimestriel': 'trimestrielle',
              'annuel': 'annuelle', 'exonere': None}
    try:
        collab_defaut = users.get(int(payload.get('collab_defaut_id') or 0))
    except (TypeError, ValueError):
        collab_defaut = None
    tva_defaut = payload.get('regime_tva_defaut')
    if tva_defaut not in tva_ok:
        tva_defaut = None

    crees, erreurs, numeros_vus, nouveaux = 0, [], set(), []
    for i, ligne in enumerate(lignes, 1):
        if not isinstance(ligne, dict):
            erreurs.append(f'ligne {i} : format invalide')
            continue
        numero = str(ligne.get('numero') or '').strip()
        intitule = str(ligne.get('intitule') or '').strip()
        pl_id = str(ligne.get('pl_id') or '').strip()
        if not numero or not intitule or not pl_id:
            erreurs.append(f'ligne {i} : numéro, intitulé ou id Pennylane manquant')
            continue
        if len(numero) > 50:
            erreurs.append(f'{numero} : numéro trop long (50 caractères max)')
            continue
        if numero in numeros_vus or numero in existants_num:
            erreurs.append(f'{numero} : numéro déjà utilisé')
            continue
        if pl_id in existants_pl:
            erreurs.append(f'{numero} : société déjà liée à un dossier')
            continue
        try:
            collab = users.get(int(ligne.get('collab_id') or 0)) or collab_defaut
        except (TypeError, ValueError):
            collab = collab_defaut
        regime_tva = ligne.get('regime_tva')
        if regime_tva not in tva_ok:
            regime_tva = tva_defaut
        regime_fiscale = ligne.get('regime_fiscale') if ligne.get('regime_fiscale') in ('IS', 'IRPP') else 'IS'
        dossier = Dossier(
            numero_dossier=numero,
            intitule=intitule[:200],
            collaborateur_id=collab.id if collab else None,
            equipe_id=collab.equipe_id if collab else None,
            regime_tva=regime_tva,
            frequence_tva=tva_ok.get(regime_tva),
            regime_fiscale=regime_fiscale,
            forme_juridique=(str(ligne.get('forme_juridique') or '').strip()[:20] or None),
            siren=(_re.sub(r'\D', '', str(ligne.get('siren') or '')) or None),
            pennylane_customer_id=pl_id,
        )
        db.session.add(dossier)
        nouveaux.append(dossier)
        numeros_vus.add(numero)
        crees += 1

    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'ok': False, 'message': f'Échec de l\'import : {e}'}), 500

    planifies = 0
    try:
        from app.tva_scheduler import planifier_impots_dossier
        for d in nouveaux:
            try:
                planifier_impots_dossier(d)
                planifies += 1
            except Exception as e:
                app.logger.warning('Planification import %s : %s', d.numero_dossier, e)
                db.session.rollback()
    except Exception as e:
        app.logger.warning('Planification import : %s', e)
    return jsonify({'ok': True, 'crees': crees, 'planifies': planifies,
                    'erreurs': erreurs})


@app.route('/pennylane/probe', methods=['GET', 'POST'])
@login_required
def pennylane_probe():
    """Check de santé / diagnostic Pennylane (permanent).

    Usage :
      /pennylane/probe?probe=health                     -> état cookies + ventes Pro Store (23281030)
      /pennylane/probe?probe=dossiers                   -> liste dossiers + company_id associés
      /pennylane/probe?probe=diag&dossier=2             -> diag complet d'un dossier app
      /pennylane/probe?probe=diag&company_id=XXXX       -> diag complet d'une société Pennylane

    diag = compteurs VENTES (statuts bruts + count_summary UI) et BANQUE
    (statuts bruts API interne + fallback externe) — pour comparer à l'UI.
    """
    import requests as _rq
    from app.models import Dossier as _Dossier

    customer_id = request.args.get('company_id', '', type=str)
    probe_name = request.args.get('probe', 'health', type=str)
    out = {'probe': probe_name, 'company_id': customer_id or None}

    # ---- probe=dossiers : liste des dossiers + leur company_id ----
    if probe_name == 'dossiers':
        out['dossiers'] = [
            {'id': d.id, 'intitule': d.intitule,
             'company_id': d.pennylane_customer_id,
             'has_token': bool((d.pennylane_api_token or '').strip())}
            for d in _Dossier.query.order_by(_Dossier.id).all()]
        return out

    # ---- résolution company_id (direct ou via dossier app) ----
    dossier_ref = request.args.get('dossier', '', type=str)
    if dossier_ref and not customer_id:
        d = _Dossier.query.get(int(dossier_ref))
        if d is None:
            return {'probe': probe_name, 'err': f'dossier {dossier_ref} introuvable'}, 404
        customer_id = (d.pennylane_customer_id or '').strip()
        out['dossier'] = {'id': d.id, 'intitule': d.intitule}
    if not customer_id:
        customer_id = '23281030'
    out['company_id'] = customer_id

    try:
        from app.integrations import pennylane_web as _plw
        from app.integrations.pennylane import (
            _fetch_accountant_customer_invoices as _faci,
            _fetch_internal_transactions as _fitx,
        )
        _plw._load_from_db()
        _ck = _plw._parse_cookie_header(_plw._pl_session_cookies or '')
        out['cookies'] = len(_ck)
        out['session_ok'] = any('session' in k.lower() or 'jeancaisse' in k.lower() for k in _ck)

        if probe_name == 'diag':
            from collections import Counter as _C
            _year = str(datetime.utcnow().year)

            # --- VENTES : statuts bruts + compteur UI + scopes UI ---
            _ai = _faci(customer_id)
            out['ventes'] = {
                'nb': len(_ai),
                'statuts': dict(_C([(x.get('status') or '') for x in _ai])),
            }
            # crosstab BRUT (le helper transforme les statuts ; on relit les
            # champs originaux conservés) : status x payment_status x not_duplicate
            try:
                from app.integrations import pennylane_web as _plw2
                _ck2 = _ck
                _fltr = __import__('json').dumps(
                    [{'field': 'date', 'operator': 'between',
                      'value': [f'{_year}-01-01', f'{_year}-12-31']}],
                    separators=(',', ':'))
                _raw = []
                _pg = 1
                while _pg <= 6:
                    rr = _rq.get(
                        f'https://app.pennylane.com/companies/{customer_id}/'
                        f'accountants/customer_invoices',
                        params={'page': _pg, 'per_page': 300, 'sort': '-date',
                                'filter': _fltr},
                        headers={'accept': 'application/json',
                                 'user-agent': 'Mozilla/5.0',
                                 'x-reseller': 'pennylane'},
                        cookies=_ck2, timeout=30)
                    if rr.status_code != 200:
                        break
                    _lst = rr.json().get('invoices') or []
                    _raw.extend(_lst)
                    if not (rr.json().get('pagination') or {}).get('hasNextPage', len(_lst) >= 300):
                        break
                    _pg += 1
                _ct = _C()
                for x in _raw:
                    _ct[(x.get('status') or '', x.get('payment_status') or '',
                         bool(x.get('not_duplicate')))] += 1
                out['ventes']['crosstab_brut'] = {
                    f'{s} | {p} | nd={int(nd)}': c
                    for (s, p, nd), c in sorted(_ct.items())}
            except Exception as e:
                out['ventes']['crosstab_brut'] = f'err {e}'
            try:
                rr = _rq.get(
                    f'https://app.pennylane.com/companies/{customer_id}/'
                    f'accountants/customer_invoices/count_summary',
                    params={'period_start': f'{_year}-01-01',
                            'period_end': f'{_year}-12-31'},
                    headers={'accept': 'application/json', 'user-agent': 'Mozilla/5.0',
                             'x-reseller': 'pennylane'}, cookies=_ck, timeout=30)
                out['ventes']['count_summary_ui'] = rr.json()
            except Exception as e:
                out['ventes']['count_summary_ui'] = f'err {e}'

            # --- BANQUE : API interne (statuts officiels UI) ---
            _tx = _fitx(customer_id)
            out['banque'] = {
                'nb_interne': len(_tx),
                'statuts': dict(_C([(x.get('status') or '') for x in _tx])),
            }
            # --- BANQUE : fallback externe (ce que verrait l'app si interne échoue) ---
            try:
                _tok = None
                from app.integrations.pennylane import get_pennylane_effective_token as _getok
                _tok = _getok()
                _ext = []
                _pg = 1
                while _pg <= 3:
                    rr = _rq.get('https://app.pennylane.com/api/v2/transactions',
                                 params={'limit': 100, 'page': _pg}, timeout=30,
                                 headers={'authorization': f'Bearer {_tok}'})
                    if rr.status_code != 200:
                        break
                    batch = (rr.json() or {}).get('transactions') or []
                    _ext.extend(batch)
                    if len(batch) < 100:
                        break
                    _pg += 1
                if customer_id:
                    _ext = [t for t in _ext
                            if str((t.get('company') or {}).get('id') or '') == customer_id]
                out['banque']['nb_externe'] = len(_ext)
                out['banque']['avec_categorie'] = sum(1 for t in _ext if t.get('categories'))
            except Exception as e:
                out['banque']['nb_externe'] = f'err {e}'
            return out

        # ---- probe=health (défaut) : check ventes simple ----
        _ai = _faci(customer_id)
        out['ventes_items'] = len(_ai)
        if _ai:
            from collections import Counter as _C
            out['ventes_status'] = dict(_C([(x.get('status') or '') for x in _ai]))
            out['has_fac1952'] = any((x.get('invoice_number') or '') == 'FAC202601952' for x in _ai)
        return out
    except Exception as e:
        return {'probe': probe_name, 'err': str(e)[:200]}, 500




# ==========================
# Error handlers
# ==========================
# Les handlers 404/500 sont déclarés UNE SEULE FOIS dans app/__init__.py
# (with_error_handlers). Ils étaient recopiés ici à l'identique : le dernier
# enregistré écrasait le premier, ce qui rendait toute correction future
# silencieusement inopérante.
