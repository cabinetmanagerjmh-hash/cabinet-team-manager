"""widgets — fenêtres ancrables (mini-fenêtres bureau) : chrono et tâches du jour."""
from datetime import date

from flask import abort, jsonify, render_template, url_for
from flask_login import current_user, login_required
from sqlalchemy.orm import selectinload

from . import app, db
from .models import Equipe, Tache
from .social_service import est_tache_sociale

WIDGETS = {
    'chrono': {'title': 'Chrono', 'open_endpoint': 'suivi_temps'},
    'taches': {'title': 'Tâches du jour', 'open_endpoint': 'taches_aujourdhui'},
}

_PRIO_ORDRE = {'haute': 0, 'moyenne': 1, 'basse': 2}


def _taches_du_jour_scope():
    aujourd_hui = date.today()
    q = (
        Tache.query
        .options(selectinload(Tache.dossier), selectinload(Tache.assigne))
        .filter(Tache.date_echeance == aujourd_hui)
    )
    if current_user.role == 'membre':
        taches = [t for t in q.all() if t.assigne_a == current_user.id]
        if (current_user.pole or '') == 'social':
            taches = [t for t in taches if est_tache_sociale(t)]
    elif current_user.role == 'manager':
        equipes = Equipe.query.filter_by(manager_id=current_user.id).all()
        ids = {current_user.id}
        for eq in equipes:
            ids.update(m.id for m in eq.membres.all())
        taches = [t for t in q.all() if t.assigne_a in ids or t.cree_par == current_user.id]
    else:
        taches = q.all()
    return taches


def _tache_widget_json(t):
    return {
        'id': t.id,
        'titre': t.titre or '',
        'dossier': t.dossier.numero_dossier if t.dossier else '',
        'priorite': t.priorite or 'moyenne',
        'statut': t.statut or 'a_faire',
        'assigne': f"{t.assigne.prenom} {t.assigne.nom}" if t.assigne else '',
        'assigne_id': t.assigne_a,
    }


@app.route('/widget/<widget_id>')
@login_required
def widget_window(widget_id):
    meta = WIDGETS.get(widget_id)
    if not meta:
        abort(404)
    return render_template(
        'widgets/widget.html',
        widget=widget_id,
        widget_title=meta['title'],
        open_url=url_for(meta['open_endpoint']),
        actif_url=url_for('api_suivi_temps_actif'),
        pause_url=url_for('api_suivi_temps_pause'),
        terminer_url=url_for('api_suivi_temps_terminer'),
        taches_url=url_for('api_widget_taches_jour'),
        statut_base=url_for('changer_statut_tache', tache_id=0),
    )


@app.route('/api/widgets/taches-jour')
@login_required
def api_widget_taches_jour():
    taches = _taches_du_jour_scope()
    actives = [t for t in taches if t.statut in ('a_faire', 'en_cours')]
    actives.sort(key=lambda t: (_PRIO_ORDRE.get(t.priorite or 'moyenne', 1), (t.titre or '').lower()))
    faites = sum(1 for t in taches if t.statut == 'terminee')
    return jsonify({
        'ok': True,
        'date': date.today().isoformat(),
        'total': len(taches),
        'faites': faites,
        'taches': [_tache_widget_json(t) for t in actives],
    })
