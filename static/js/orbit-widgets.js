/* JMH Orbit — fenêtres ancrables (chrono, tâches du jour).
   Pages autonomes chargées dans une mini-fenêtre Electron sans cadre
   (toujours au-dessus). En navigateur, la page reste utilisable seule. */
(function () {
    'use strict';

    var body = document.body;
    var widgetId = body.dataset.widget || '';
    var desktop = window.orbitDesktop || null;
    var isDesktop = !!(desktop && typeof desktop.openWidget === 'function');
    var csrfMeta = document.querySelector('meta[name="csrf-token"]');
    var csrfToken = csrfMeta ? csrfMeta.content : '';

    if (isDesktop) { body.classList.add('is-desktop'); }

    function openMain(url) {
        if (isDesktop && typeof desktop.openMain === 'function') {
            try { desktop.openMain(url || '/'); } catch (e) {}
        } else if (url) {
            window.location.href = url;
        }
    }

    function notifyMain(payload) {
        if (isDesktop && typeof desktop.notifyMain === 'function') {
            try {
                var res = desktop.notifyMain(payload || {});
                if (res && typeof res.catch === 'function') { res.catch(function () {}); }
            } catch (e) {}
        }
    }

    function postJSON(url, payload) {
        return fetch(url, {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': csrfToken,
                'X-Requested-With': 'fetch'
            },
            body: JSON.stringify(payload || {})
        }).then(function (r) {
            return r.json().catch(function () {
                return { ok: false, message: 'Réponse invalide du serveur.' };
            }).then(function (data) {
                data._status = r.status;
                return data;
            });
        });
    }

    function fmtHMS(total) {
        total = Math.max(0, Math.floor(total || 0));
        var h = Math.floor(total / 3600);
        var m = Math.floor((total % 3600) / 60);
        var s = total % 60;
        return (h < 10 ? '0' : '') + h + ':' + (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s;
    }

    function formatHeure(iso) {
        if (!iso) { return ''; }
        try {
            var d = new Date(iso);
            if (isNaN(d.getTime())) { return ''; }
            var h = String(d.getHours()).padStart(2, '0');
            var m = String(d.getMinutes()).padStart(2, '0');
            return h + ':' + m;
        } catch (e) {
            return '';
        }
    }

    function wireOpenMain() {
        document.querySelectorAll('[data-open-main]').forEach(function (el) {
            el.addEventListener('click', function (e) {
                e.preventDefault();
                openMain(el.dataset.openMain || '/');
            });
        });
    }

    function wireChrome(refreshFn) {
        var refreshBtn = document.getElementById('owRefresh');
        if (refreshBtn && typeof refreshFn === 'function') {
            refreshBtn.addEventListener('click', refreshFn);
        }
        var pinBtn = document.getElementById('owPin');
        var closeBtn = document.getElementById('owClose');
        if (!isDesktop) {
            if (pinBtn) { pinBtn.hidden = true; }
            if (closeBtn) { closeBtn.hidden = true; }
            return;
        }
        function setPinState(pinned) {
            if (!pinBtn) { return; }
            pinBtn.classList.toggle('is-active', !!pinned);
            pinBtn.setAttribute('aria-pressed', pinned ? 'true' : 'false');
            pinBtn.title = pinned ? 'Ancrée : toujours au-dessus' : 'Ancrer : toujours au-dessus';
            pinBtn.setAttribute('aria-label', pinBtn.title);
            var icon = pinBtn.querySelector('i');
            if (icon) { icon.className = 'bi ' + (pinned ? 'bi-pin-angle-fill' : 'bi-pin-angle'); }
        }
        if (widgetId && typeof desktop.getWidgetState === 'function') {
            try {
                var statePromise = desktop.getWidgetState(widgetId);
                if (statePromise && typeof statePromise.then === 'function') {
                    statePromise.then(function (state) { setPinState(!!(state && state.pinned)); }).catch(function () {});
                }
            } catch (e) {}
        }
        if (pinBtn) {
            pinBtn.addEventListener('click', function () {
                try {
                    var p = desktop.toggleWidgetPin(widgetId);
                    if (p && typeof p.then === 'function') {
                        p.then(function (pinned) { if (typeof pinned === 'boolean') { setPinState(pinned); } }).catch(function () {});
                    }
                } catch (e) {}
            });
        }
        if (closeBtn) {
            closeBtn.addEventListener('click', function () {
                try { desktop.closeWidget(widgetId); } catch (e) {}
            });
        }
    }

    /* ---------------------------------------------------------------------
       Widget chrono
       --------------------------------------------------------------------- */
    function initChrono() {
        var cfg = {
            actifUrl: body.dataset.actifUrl || '/api/suivi-temps/actif',
            pauseUrl: body.dataset.pauseUrl || '/api/suivi-temps/pause',
            terminerUrl: body.dataset.terminerUrl || '/api/suivi-temps/terminer'
        };
        var emptyEl = document.getElementById('chronoEmpty');
        var activeEl = document.getElementById('chronoActive');
        var errorEl = document.getElementById('chronoError');
        var statusEl = document.getElementById('chronoStatus');
        var statusText = document.getElementById('chronoStatusText');
        var heureEl = document.getElementById('chronoHeure');
        var libelleEl = document.getElementById('chronoLibelle');
        var subEl = document.getElementById('chronoSub');
        var timerEl = document.getElementById('chronoTimer');
        var metaEl = document.getElementById('chronoMeta');
        var pauseBtn = document.getElementById('chronoPauseBtn');
        var stopBtn = document.getElementById('chronoStopBtn');

        var active = null;
        var baseSecondes = 0;
        var basePerf = performance.now();
        var busy = false;
        var refreshTimer = null;

        function showError(msg) {
            if (!errorEl) { return; }
            errorEl.textContent = msg || '';
            errorEl.hidden = !msg;
        }

        function syncBase(session) {
            active = session || null;
            baseSecondes = active ? (active.duree_secondes || 0) : 0;
            basePerf = performance.now();
        }

        function elapsedNow() {
            if (!active) { return 0; }
            var sec = baseSecondes;
            if (active.statut === 'en_cours') {
                sec += (performance.now() - basePerf) / 1000;
            }
            return sec;
        }

        function setBusy(val) {
            busy = !!val;
            if (pauseBtn) { pauseBtn.disabled = busy; }
            if (stopBtn) { stopBtn.disabled = busy; }
        }

        function render() {
            var has = !!active;
            if (emptyEl) { emptyEl.hidden = has; }
            if (activeEl) { activeEl.hidden = !has; }
            document.title = has ? ((active.libelle || 'Chrono') + ' · JMH Orbit') : 'Chrono · JMH Orbit';
            if (!has) {
                if (timerEl) { timerEl.textContent = '00:00:00'; }
                return;
            }
            var running = active.statut === 'en_cours';
            var paused = active.statut === 'en_pause';
            if (statusEl) { statusEl.classList.toggle('is-paused', paused); }
            if (statusText) {
                statusText.textContent = running ? 'En cours' : (active.dernier_motif_pause === 'inactivite' ? 'En pause · inactivité' : 'En pause');
            }
            if (heureEl) {
                var debut = formatHeure(active.debut);
                heureEl.textContent = debut ? ('Depuis ' + debut) : '';
            }
            if (libelleEl) { libelleEl.textContent = active.libelle || 'Sans libellé'; }
            if (subEl) {
                var dossierTxt = active.dossier_numero
                    ? (active.dossier_numero + (active.dossier_intitule ? ' — ' + active.dossier_intitule : ''))
                    : ('Pas spécifique' + (active.sous_categorie ? ' · ' + active.sous_categorie : ''));
                if (active.tache_titre) { dossierTxt += ' · ' + active.tache_titre; }
                subEl.textContent = dossierTxt;
            }
            if (timerEl) { timerEl.textContent = fmtHMS(elapsedNow()); }
            if (metaEl) {
                var seuil = active.seuil_minutes || 5;
                metaEl.textContent = running
                    ? ('Pause auto après ' + seuil + ' min sans activité PC')
                    : (active.dernier_motif_pause === 'inactivite'
                        ? 'Reprise automatique au premier mouvement sur le PC'
                        : 'Chrono en pause');
            }
            if (pauseBtn) {
                pauseBtn.innerHTML = running
                    ? '<i class="bi bi-pause-fill"></i><span>Pause</span>'
                    : '<i class="bi bi-play-fill"></i><span>Reprendre</span>';
            }
            if (activeEl) { activeEl.classList.toggle('is-paused', paused); }
        }

        function chargerActif() {
            if (refreshTimer) {
                var btn = document.getElementById('owRefresh');
                if (btn) { btn.classList.add('is-spinning'); }
            }
            return fetch(cfg.actifUrl, { credentials: 'same-origin', cache: 'no-store' })
                .then(function (r) {
                    if (!r.ok) { throw new Error('http'); }
                    return r.json();
                })
                .then(function (data) {
                    if (!data || !data.ok) { return; }
                    syncBase(data.active);
                    showError('');
                    render();
                })
                .catch(function () {
                    if (!active) { showError('Impossible de charger le chrono. Vérifiez la connexion.'); }
                });
        }

        function basculerPause() {
            if (!active || busy) { return; }
            var cible = active.statut !== 'en_cours';
            setBusy(true);
            showError('');
            postJSON(cfg.pauseUrl, { actif: cible })
                .then(function (res) {
                    setBusy(false);
                    if (res && res.ok && res.active) {
                        syncBase(res.active);
                        render();
                        notifyMain({ widget: 'chrono', action: cible ? 'resume' : 'pause' });
                    } else {
                        showError((res && res.message) || 'Action impossible.');
                    }
                })
                .catch(function () {
                    setBusy(false);
                    showError('Erreur réseau, réessayez.');
                });
        }

        function arreter() {
            if (!active || busy) { return; }
            setBusy(true);
            showError('');
            postJSON(cfg.terminerUrl, {})
                .then(function (res) {
                    setBusy(false);
                    if (res && res.ok) {
                        syncBase(null);
                        render();
                        notifyMain({ widget: 'chrono', action: 'stop' });
                    } else {
                        showError((res && res.message) || 'Action impossible.');
                    }
                })
                .catch(function () {
                    setBusy(false);
                    showError('Erreur réseau, réessayez.');
                });
        }

        if (pauseBtn) { pauseBtn.addEventListener('click', basculerPause); }
        if (stopBtn) { stopBtn.addEventListener('click', arreter); }

        wireChrome(chargerActif);
        wireOpenMain();

        setInterval(function () {
            if (!active) { return; }
            if (timerEl) { timerEl.textContent = fmtHMS(elapsedNow()); }
        }, 500);
        setInterval(chargerActif, 4000);
        window.addEventListener('focus', chargerActif);
        document.addEventListener('visibilitychange', function () {
            if (!document.hidden) { chargerActif(); }
        });

        chargerActif();
    }

    /* ---------------------------------------------------------------------
       Widget tâches du jour
       --------------------------------------------------------------------- */
    function initTaches() {
        var cfg = {
            tachesUrl: body.dataset.tachesUrl || '/api/widgets/taches-jour',
            statutBase: body.dataset.statutUrl || '/changer_statut_tache/0'
        };
        var showAssigne = body.dataset.showAssigne === '1';
        var listEl = document.getElementById('tachesList');
        var emptyEl = document.getElementById('tachesEmpty');
        var errorEl = document.getElementById('tachesError');
        var progressEl = document.getElementById('tachesProgress');
        var progressText = document.getElementById('tachesProgressText');
        var progressFill = document.getElementById('tachesProgressFill');
        var badgeEl = document.getElementById('owBadge');
        var refreshInline = document.getElementById('tachesRefresh');

        var state = { total: 0, faites: 0, taches: [] };

        function showError(msg) {
            if (!errorEl) { return; }
            errorEl.textContent = msg || '';
            errorEl.hidden = !msg;
        }

        function statutUrl(id) {
            return cfg.statutBase.replace(/\/0$/, '/') + encodeURIComponent(id);
        }

        function creerLigne(t) {
            var row = document.createElement('div');
            row.className = 'ow-task';
            row.dataset.id = String(t.id);

            var check = document.createElement('button');
            check.type = 'button';
            check.className = 'ow-check';
            check.title = 'Marquer comme terminée';
            check.setAttribute('aria-label', 'Marquer « ' + (t.titre || 'tâche') + ' » comme terminée');
            check.innerHTML = '<i class="bi bi-circle"></i>';
            check.addEventListener('click', function () { terminerTache(t, row, check); });

            var content = document.createElement('button');
            content.type = 'button';
            content.className = 'ow-task-body';
            content.title = 'Ouvrir dans JMH Orbit';
            content.addEventListener('click', function () {
                openMain(body.dataset.openUrl || '/taches/aujourdhui');
            });

            var titre = document.createElement('div');
            titre.className = 'ow-task-title';
            titre.textContent = t.titre || 'Sans titre';
            content.appendChild(titre);

            var meta = document.createElement('div');
            meta.className = 'ow-task-meta';
            var prio = document.createElement('span');
            var prioVal = (t.priorite || 'moyenne').toLowerCase();
            prio.className = 'ow-prio is-' + (prioVal === 'haute' || prioVal === 'basse' ? prioVal : 'moyenne');
            prio.textContent = prioVal === 'haute' ? 'Haute' : (prioVal === 'basse' ? 'Basse' : 'Moyenne');
            meta.appendChild(prio);
            if (t.statut === 'en_cours') {
                var ec = document.createElement('span');
                ec.className = 'ow-en-cours';
                ec.textContent = 'En cours';
                meta.appendChild(ec);
            }
            if (t.dossier) {
                var d = document.createElement('span');
                d.textContent = t.dossier;
                meta.appendChild(d);
            }
            if (showAssigne && t.assigne) {
                var a = document.createElement('span');
                a.textContent = t.assigne;
                meta.appendChild(a);
            }
            content.appendChild(meta);

            row.appendChild(check);
            row.appendChild(content);
            return row;
        }

        function render() {
            var total = state.total || 0;
            var faites = state.faites || 0;
            var actives = state.taches || [];
            if (badgeEl) {
                if (actives.length > 0) {
                    badgeEl.textContent = String(actives.length);
                    badgeEl.hidden = false;
                } else {
                    badgeEl.hidden = true;
                }
            }
            if (progressEl) {
                progressEl.hidden = total === 0;
                if (total > 0) {
                    if (progressText) {
                        progressText.textContent = faites + ' sur ' + total + ' terminée' + (faites > 1 ? 's' : '');
                    }
                    if (progressFill) {
                        progressFill.style.width = Math.round((faites / total) * 100) + '%';
                    }
                }
            }
            if (listEl) {
                listEl.innerHTML = '';
                actives.forEach(function (t) { listEl.appendChild(creerLigne(t)); });
            }
            if (emptyEl) {
                emptyEl.hidden = actives.length > 0;
                if (actives.length === 0) {
                    var title = emptyEl.querySelector('.ow-empty-title');
                    var sub = emptyEl.querySelector('.ow-empty-sub');
                    if (total > 0 && faites >= total) {
                        if (title) { title.textContent = 'Tout est terminé pour aujourd\'hui'; }
                        if (sub) { sub.textContent = faites + ' tâche' + (faites > 1 ? 's' : '') + ' terminée' + (faites > 1 ? 's' : '') + '.'; }
                    } else {
                        if (title) { title.textContent = 'Aucune tâche pour aujourd\'hui'; }
                        if (sub) { sub.textContent = 'Tout est à jour.'; }
                    }
                }
            }
            document.title = 'Tâches du jour · JMH Orbit';
        }

        function chargerTaches() {
            if (refreshInline) { refreshInline.disabled = true; }
            return fetch(cfg.tachesUrl, { credentials: 'same-origin', cache: 'no-store' })
                .then(function (r) {
                    if (!r.ok) { throw new Error('http'); }
                    return r.json();
                })
                .then(function (data) {
                    if (!data || !data.ok) { throw new Error('payload'); }
                    state.total = data.total || 0;
                    state.faites = data.faites || 0;
                    state.taches = data.taches || [];
                    showError('');
                    render();
                })
                .catch(function () {
                    showError('Impossible de charger les tâches. Vérifiez la connexion.');
                })
                .then(function () {
                    if (refreshInline) { refreshInline.disabled = false; }
                });
        }

        function terminerTache(t, row, check) {
            if (!row || row.classList.contains('is-busy')) { return; }
            row.classList.add('is-busy');
            showError('');
            postJSON(statutUrl(t.id), { statut: 'terminee' })
                .then(function (res) {
                    if (res && res.ok) {
                        notifyMain({ widget: 'taches', action: 'statut', tache_id: t.id });
                        return chargerTaches();
                    }
                    row.classList.remove('is-busy');
                    showError((res && res.message) || 'Impossible de terminer cette tâche.');
                })
                .catch(function () {
                    row.classList.remove('is-busy');
                    showError('Erreur réseau, réessayez.');
                });
        }

        if (refreshInline) {
            refreshInline.addEventListener('click', chargerTaches);
        }
        wireChrome(chargerTaches);
        wireOpenMain();

        setInterval(chargerTaches, 60000);
        window.addEventListener('focus', chargerTaches);
        document.addEventListener('visibilitychange', function () {
            if (!document.hidden) { chargerTaches(); }
        });

        chargerTaches();
    }

    if (widgetId === 'chrono') {
        initChrono();
    } else if (widgetId === 'taches') {
        initTaches();
    } else {
        wireChrome(null);
        wireOpenMain();
    }
})();
