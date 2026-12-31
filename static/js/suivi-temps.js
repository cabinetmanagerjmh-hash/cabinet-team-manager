/* JMH Orbit — suivi de temps : chrono flottant (Alt+T) + fenêtre de saisie.
   Présent sur toutes les pages authentifiées via includes/suivi_temps_widget.html.
   Le temps actif est cumulé côté serveur par heartbeat ; le client détecte
   l'inactivité (IdleDetector / application bureau, ou événements de la page
   quand la surveillance PC n'est pas disponible) et met le chrono en pause. */
(function () {
    'use strict';

    var root = document.getElementById('tmWidget');
    if (!root) { return; }

    var cfg = {
        seuilInitial: parseInt(root.dataset.seuil, 10) || 5,
        actifUrl: root.dataset.actifUrl,
        demarrerUrl: root.dataset.demarrerUrl,
        heartbeatUrl: root.dataset.heartbeatUrl,
        pauseUrl: root.dataset.pauseUrl,
        terminerUrl: root.dataset.terminerUrl,
        seuilUrl: root.dataset.seuilUrl,
        tachesUrl: root.dataset.tachesUrl,
        sousCategoriesUrl: root.dataset.sousCategoriesUrl
    };

    var fab = document.getElementById('tmFab');
    var fabTime = document.getElementById('tmFabTime');
    var panel = document.getElementById('tmPanel');
    var panelStatus = document.getElementById('tmPanelStatus');
    var panelStatusText = document.getElementById('tmPanelStatusText');
    var panelLibelle = document.getElementById('tmPanelLibelle');
    var panelDossier = document.getElementById('tmPanelDossier');
    var panelTimer = document.getElementById('tmPanelTimer');
    var panelMeta = document.getElementById('tmPanelMeta');
    var pauseBtn = document.getElementById('tmPauseBtn');
    var stopBtn = document.getElementById('tmStopBtn');
    var panelClose = document.getElementById('tmPanelClose');
    var watchRow = document.getElementById('tmPanelWatch');
    var watchIcon = document.getElementById('tmPanelWatchIcon');
    var watchText = document.getElementById('tmPanelWatchText');
    var watchBtn = document.getElementById('tmWatchBtn');

    var modalEl = document.getElementById('stStartModal');
    var form = document.getElementById('stStartForm');
    var libelleInput = document.getElementById('stLibelle');
    var libelleErr = document.getElementById('stLibelleErr');
    var dossierSelect = document.getElementById('stDossier');
    var dossierFiltre = document.getElementById('stDossierFiltre');
    var dossierErr = document.getElementById('stDossierErr');
    var tacheBlock = document.getElementById('stTacheBlock');
    var tacheSelect = document.getElementById('stTache');
    var nouvelleTacheWrap = document.getElementById('stNouvelleTacheWrap');
    var nouvelleTacheInput = document.getElementById('stNouvelleTache');
    var nouvelleTacheErr = document.getElementById('stNouvelleTacheErr');
    var sousCategorieWrap = document.getElementById('stSousCategorieWrap');
    var sousCategorieSelect = document.getElementById('stSousCategorie');
    var nouvelleSousCategorieWrap = document.getElementById('stNouvelleSousCategorieWrap');
    var nouvelleSousCategorieInput = document.getElementById('stNouvelleSousCategorie');
    var nouvelleSousCategorieErr = document.getElementById('stNouvelleSousCategorieErr');
    var sousCategorieChips = document.getElementById('stSousCategorieChips');
    var submitBtn = document.getElementById('stStartSubmit');
    var seuilLabel = document.getElementById('stSeuilLabel');

    var baseTitle = document.title;
    var active = null;
    var seuilMinutes = cfg.seuilInitial;
    var dossiersCache = [];
    var sousCategories = [];
    var baseSecondes = 0;
    var basePerf = performance.now();
    var lastActivityAt = Date.now();
    var busy = false;
    var idleSignalSent = false;
    var resumeTimer = null;
    var modalInstance = null;
    var autoTacheTitre = '';
    var watchMode = 'none'; // 'none' | 'idle-api' | 'desktop'
    var idleDetector = null;
    var idleDetectorAbort = null;
    var idleDetectorSeuil = 0;
    var osIdleState = null;
    var idleApiPermission = 'unknown';
    var desktopPollTimer = null;

    function modal() {
        if (!modalInstance && window.bootstrap && bootstrap.Modal) {
            modalInstance = bootstrap.Modal.getOrCreateInstance(modalEl);
        }
        return modalInstance;
    }

    function fmtHMS(total) {
        total = Math.max(0, Math.floor(total || 0));
        var h = Math.floor(total / 3600);
        var m = Math.floor((total % 3600) / 60);
        var s = total % 60;
        return (h < 10 ? '0' : '') + h + ':' + (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s;
    }

    function elapsedNow() {
        if (!active) { return 0; }
        var sec = baseSecondes;
        if (active.statut === 'en_cours') {
            sec += (performance.now() - basePerf) / 1000;
        }
        return sec;
    }

    function syncBase(session) {
        active = session || null;
        baseSecondes = active ? (active.duree_secondes || 0) : 0;
        basePerf = performance.now();
        if (active && active.seuil_minutes) {
            seuilMinutes = active.seuil_minutes;
            if (seuilLabel) { seuilLabel.textContent = String(seuilMinutes); }
        }
    }

    function emitChanged(extra) {
        try {
            document.dispatchEvent(new CustomEvent('tm:changed', { detail: Object.assign({ active: active }, extra || {}) }));
        } catch (e) {}
    }

    function toast(message, category) {
        if (typeof window.showToast === 'function') {
            window.showToast(message, category || 'info');
        }
    }

    function postJSON(url, payload) {
        return fetch(url, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload || {})
        }).then(function (r) {
            return r.json().catch(function () { return { ok: false, message: 'Réponse invalide.' }; })
                .then(function (data) { data._status = r.status; return data; });
        });
    }

    /* ---------------------------------------------------------------------
       Surveillance de l'activité du PC (hors de la page)
       - Application bureau (Electron) : window.orbitDesktop.getIdleSeconds()
       - Chrome / Edge : IdleDetector (permission « idle-detection »)
       - Sinon : repli sur les événements de la page, uniquement quand la
         fenêtre est active, pour ne plus mettre en pause en arrière-plan.
       --------------------------------------------------------------------- */
    function surveillanceOsActive() {
        return watchMode === 'idle-api' || watchMode === 'desktop';
    }

    function idleDetectorSupport() {
        return !!(window.IdleDetector && typeof window.IdleDetector === 'function' && window.isSecureContext);
    }

    function pageEstActive() {
        if (document.visibilityState !== 'visible') { return false; }
        if (typeof document.hasFocus === 'function') { return document.hasFocus(); }
        return true;
    }

    function verifierPermissionIdle() {
        if (!navigator.permissions || typeof navigator.permissions.query !== 'function') {
            return Promise.resolve('unknown');
        }
        try {
            return navigator.permissions.query({ name: 'idle-detection' })
                .then(function (statut) { return statut.state; })
                .catch(function () { return 'unknown'; });
        } catch (e) {
            return Promise.resolve('unknown');
        }
    }

    function majWatchUI() {
        if (!watchRow) { return; }
        if (!active) {
            watchRow.hidden = true;
            return;
        }
        watchRow.hidden = false;
        var osActif = surveillanceOsActive();
        watchRow.classList.toggle('is-active', osActif);
        watchRow.classList.toggle('is-idle', osActif && osIdleState === true);
        if (watchIcon) { watchIcon.className = 'bi bi-pc-display'; }
        if (watchMode === 'desktop') {
            watchText.textContent = 'Surveillance activité PC active (application bureau)';
            watchBtn.hidden = true;
        } else if (watchMode === 'idle-api') {
            watchText.textContent = osIdleState === true
                ? 'Surveillance PC active · inactivité détectée'
                : 'Surveillance activité PC active';
            watchBtn.hidden = true;
        } else if (idleDetectorSupport()) {
            watchText.textContent = idleApiPermission === 'denied'
                ? 'Surveillance PC refusée (autorisez-la dans le navigateur)'
                : 'Surveillance PC inactive : le chrono peut s\'arrêter hors application';
            watchBtn.hidden = false;
            watchBtn.textContent = idleApiPermission === 'denied' ? 'Réessayer' : 'Activer';
        } else {
            watchText.textContent = 'Surveillance PC indisponible (Chrome ou Edge requis)';
            watchBtn.hidden = true;
        }
    }

    function majEtatOsIdle(estInactif) {
        estInactif = !!estInactif;
        var avant = osIdleState;
        if (avant === estInactif) { return; }
        osIdleState = estInactif;
        if (!estInactif) {
            lastActivityAt = Date.now();
            if (avant === true && active && active.statut === 'en_pause' && active.dernier_motif_pause === 'inactivite') {
                signalReprise();
            }
        } else if (active && active.statut === 'en_cours') {
            signalInactivite();
        }
        majWatchUI();
    }

    function demarrerSurveillanceDesktop() {
        if (desktopPollTimer) { return; }
        var verifier = function () {
            if (!window.orbitDesktop || typeof window.orbitDesktop.getIdleSeconds !== 'function') { return; }
            try {
                var res = window.orbitDesktop.getIdleSeconds();
                if (res && typeof res.then === 'function') {
                    res.then(function (sec) { majEtatOsIdle(Number(sec) >= seuilMinutes * 60); }).catch(function () {});
                } else if (typeof res === 'number') {
                    majEtatOsIdle(res >= seuilMinutes * 60);
                }
            } catch (e) {}
        };
        verifier();
        desktopPollTimer = setInterval(verifier, 2000);
    }

    function demarrerIdleDetector() {
        if (idleDetector) { return Promise.resolve(true); }
        if (!idleDetectorSupport()) { return Promise.resolve(false); }
        var seuilMs = Math.max(60000, Math.round(seuilMinutes * 60000));
        try {
            var det = new window.IdleDetector();
            idleDetector = det;
            idleDetectorSeuil = seuilMs;
            idleDetectorAbort = new AbortController();
            det.addEventListener('change', function () {
                if (idleDetector !== det) { return; }
                majEtatOsIdle(det.userState === 'idle' || det.screenState === 'locked');
            });
            return det.start({ threshold: seuilMs, signal: idleDetectorAbort.signal })
                .then(function () {
                    watchMode = 'idle-api';
                    majEtatOsIdle(det.userState === 'idle' || det.screenState === 'locked');
                    majWatchUI();
                    return true;
                })
                .catch(function () {
                    if (idleDetector === det) {
                        idleDetector = null;
                        idleDetectorAbort = null;
                        watchMode = 'none';
                    }
                    majWatchUI();
                    return false;
                });
        } catch (e) {
            idleDetector = null;
            idleDetectorAbort = null;
            watchMode = 'none';
            majWatchUI();
            return Promise.resolve(false);
        }
    }

    function redemarrerIdleDetectorSiBesoin() {
        if (watchMode !== 'idle-api' || !idleDetector) { return; }
        var seuilMs = Math.max(60000, Math.round(seuilMinutes * 60000));
        if (seuilMs === idleDetectorSeuil) { return; }
        if (idleDetectorAbort) {
            try { idleDetectorAbort.abort(); } catch (e) {}
        }
        idleDetector = null;
        idleDetectorAbort = null;
        idleDetectorSeuil = 0;
        watchMode = 'none';
        demarrerIdleDetector();
    }

    function activerSurveillancePc(silencieux) {
        if (surveillanceOsActive()) { return Promise.resolve(true); }
        if (watchMode === 'desktop') { return Promise.resolve(true); }
        if (!idleDetectorSupport()) {
            if (!silencieux) {
                toast('Surveillance PC indisponible sur ce navigateur (Chrome ou Edge requis).', 'warning');
            }
            return Promise.resolve(false);
        }
        if (typeof window.IdleDetector.requestPermission !== 'function') {
            if (!silencieux) {
                toast('Surveillance PC indisponible sur cette version du navigateur.', 'warning');
            }
            return Promise.resolve(false);
        }
        try { localStorage.setItem('tm_idle_prompted', '1'); } catch (e) {}
        return window.IdleDetector.requestPermission()
            .then(function (etat) {
                idleApiPermission = etat;
                if (etat === 'granted') {
                    return demarrerIdleDetector();
                }
                watchMode = 'none';
                majWatchUI();
                if (!silencieux) {
                    toast('Autorisation refusée : la surveillance du PC reste inactive.', 'warning');
                }
                return false;
            })
            .catch(function () {
                watchMode = 'none';
                majWatchUI();
                if (!silencieux) {
                    toast('Autorisation indisponible. Cliquez à nouveau sur « Activer ».', 'warning');
                }
                return false;
            });
    }

    function initialiserSurveillance() {
        if (window.orbitDesktop && typeof window.orbitDesktop.getIdleSeconds === 'function') {
            watchMode = 'desktop';
            demarrerSurveillanceDesktop();
            majWatchUI();
            return;
        }
        if (!idleDetectorSupport()) {
            watchMode = 'none';
            majWatchUI();
            return;
        }
        verifierPermissionIdle().then(function (etat) {
            idleApiPermission = etat;
            if (etat === 'granted' || etat === 'unknown') {
                demarrerIdleDetector();
            } else {
                majWatchUI();
            }
        });
    }

    /* ---------------------------------------------------------------------
       Rendu du chrono
       --------------------------------------------------------------------- */
    function render() {
        var running = !!(active && active.statut === 'en_cours');
        var paused = !!(active && active.statut === 'en_pause');

        fab.classList.toggle('is-running', running);
        fab.classList.toggle('is-paused', paused);
        fab.setAttribute('aria-expanded', panel && !panel.hidden ? 'true' : 'false');

        if (!active) {
            panel.hidden = true;
            fabTime.textContent = '00:00:00';
            fab.title = 'Saisie du temps (Alt+T)';
            document.title = baseTitle;
            majWatchUI();
            return;
        }
        fab.title = 'Chrono en cours (Alt+T) · Pause / Reprise (Alt+P)';

        var sec = elapsedNow();
        var hms = fmtHMS(sec);
        fabTime.textContent = hms;
        panelTimer.textContent = hms;
        panelLibelle.textContent = active.libelle || 'Sans libellé';
        var dossierTxt = active.dossier_numero
            ? (active.dossier_numero + (active.dossier_intitule ? ' — ' + active.dossier_intitule : ''))
            : ('Pas spécifique' + (active.sous_categorie ? ' · ' + active.sous_categorie : ''));
        if (active.tache_titre) { dossierTxt += ' · ' + active.tache_titre; }
        panelDossier.textContent = dossierTxt;

        panel.classList.toggle('is-paused', paused);
        panelStatus.classList.toggle('is-paused', paused);
        if (running) {
            panelStatusText.textContent = 'En cours';
        } else {
            panelStatusText.textContent = active.dernier_motif_pause === 'inactivite' ? 'En pause · inactivité' : 'En pause';
        }

        if (running) {
            panelMeta.textContent = surveillanceOsActive()
                ? 'Pause auto après ' + seuilMinutes + ' min sans activité PC · Alt+P pour mettre en pause'
                : 'Pause auto après ' + seuilMinutes + ' min sans activité (fenêtre active) · Alt+P pour mettre en pause';
            pauseBtn.innerHTML = '<i class="bi bi-pause-fill"></i><span>Pause</span>';
            pauseBtn.title = 'Mettre en pause (Alt+P)';
        } else {
            panelMeta.textContent = active.dernier_motif_pause === 'inactivite'
                ? 'Reprise automatique au premier mouvement sur le PC · Alt+P pour reprendre'
                : 'Chrono en pause · Alt+P pour reprendre';
            pauseBtn.innerHTML = '<i class="bi bi-play-fill"></i><span>Reprendre</span>';
            pauseBtn.title = 'Reprendre (Alt+P)';
        }

        majWatchUI();
        document.title = '\u23F1 ' + hms + ' · ' + (active.libelle || 'Suivi') + ' — ' + baseTitle;
    }

    function showPanel(show) {
        if (!active) { panel.hidden = true; return; }
        panel.hidden = !show;
        fab.setAttribute('aria-expanded', show ? 'true' : 'false');
    }

    /* ---------------------------------------------------------------------
       Synchronisation serveur
       --------------------------------------------------------------------- */
    function chargerActif() {
        return fetch(cfg.actifUrl, { credentials: 'same-origin' })
            .then(function (r) { return r.json(); })
            .then(function (data) {
                if (!data || !data.ok) { return; }
                if (typeof data.seuil_minutes === 'number') {
                    seuilMinutes = data.seuil_minutes;
                    if (seuilLabel) { seuilLabel.textContent = String(seuilMinutes); }
                }
                if (Array.isArray(data.dossiers)) { dossiersCache = data.dossiers; }
                if (Array.isArray(data.sous_categories)) { sousCategories = data.sous_categories; }
                syncBase(data.active);
                lastActivityAt = Date.now();
                idleSignalSent = !!(active && active.statut === 'en_pause');
                render();
            })
            .catch(function () {});
    }

    function heartbeat(forceInactif) {
        if (busy || !active) { return Promise.resolve(); }
        busy = true;
        var inactif;
        if (active.statut === 'en_pause') {
            inactif = true;
        } else if (forceInactif === true) {
            inactif = true;
        } else if (surveillanceOsActive()) {
            inactif = osIdleState === true;
        } else {
            inactif = pageEstActive() && (Date.now() - lastActivityAt >= seuilMinutes * 60000);
        }
        return postJSON(cfg.heartbeatUrl, { inactif: inactif })
            .then(function (res) {
                busy = false;
                if (!res || !res.ok) { return; }
                if (res.active) {
                    syncBase(res.active);
                    if (res.active.statut === 'en_cours') { idleSignalSent = false; }
                    render();
                } else {
                    var had = active;
                    syncBase(null);
                    render();
                    if (had) {
                        toast('Chrono arrêté automatiquement.', 'warning');
                        emitChanged({ stopped: true });
                    }
                }
            })
            .catch(function () { busy = false; });
    }

    function signalInactivite() {
        if (!active || active.statut !== 'en_cours' || busy || idleSignalSent) { return; }
        idleSignalSent = true;
        busy = true;
        postJSON(cfg.heartbeatUrl, { inactif: true })
            .then(function (res) {
                busy = false;
                if (res && res.ok && res.active) {
                    syncBase(res.active);
                    render();
                    emitChanged();
                } else if (res && res.ok && res.active === null) {
                    syncBase(null);
                    render();
                    emitChanged({ stopped: true });
                }
            })
            .catch(function () { busy = false; idleSignalSent = false; });
    }

    function signalReprise() {
        if (!active || active.statut !== 'en_pause' || active.dernier_motif_pause !== 'inactivite' || busy) { return; }
        busy = true;
        postJSON(cfg.heartbeatUrl, { inactif: false })
            .then(function (res) {
                busy = false;
                if (res && res.ok && res.active) {
                    syncBase(res.active);
                    idleSignalSent = false;
                    render();
                    emitChanged();
                } else if (res && res.ok && res.active === null) {
                    syncBase(null);
                    render();
                    emitChanged({ stopped: true });
                }
            })
            .catch(function () { busy = false; });
    }

    function basculerPause() {
        if (!active || busy) { return; }
        var cible = active.statut !== 'en_cours';
        busy = true;
        postJSON(cfg.pauseUrl, { actif: cible })
            .then(function (res) {
                busy = false;
                if (res && res.ok && res.active) {
                    syncBase(res.active);
                    idleSignalSent = res.active.statut === 'en_pause';
                    lastActivityAt = Date.now();
                    render();
                    emitChanged();
                } else if (res && res.message) {
                    toast(res.message, 'warning');
                }
            })
            .catch(function () { busy = false; });
    }

    function arreter() {
        if (!active || busy) { return; }
        busy = true;
        postJSON(cfg.terminerUrl, {})
            .then(function (res) {
                busy = false;
                if (res && res.ok) {
                    var entry = res.entry || {};
                    syncBase(null);
                    render();
                    toast('Suivi enregistré : ' + fmtHMS(entry.duree_secondes || 0) + ' — ' + (entry.libelle || ''), 'success');
                    emitChanged({ entry: entry, stopped: true });
                } else if (res && res.message) {
                    toast(res.message, 'warning');
                }
            })
            .catch(function () { busy = false; });
    }

    /* ---------------------------------------------------------------------
       Fenêtre de saisie
       --------------------------------------------------------------------- */
    function norm(s) {
        return String(s || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '');
    }

    function remplirDossiers(filtre) {
        if (!dossierSelect) { return; }
        var courant = dossierSelect.value;
        var f = norm(filtre || '');
        dossierSelect.innerHTML = '';
        var opt0 = document.createElement('option');
        opt0.value = '';
        opt0.textContent = dossiersCache.length ? 'Choisir un dossier…' : 'Chargement des dossiers…';
        dossierSelect.appendChild(opt0);
        var optNone = document.createElement('option');
        optNone.value = '__none__';
        optNone.textContent = 'Pas spécifique';
        dossierSelect.appendChild(optNone);
        var matchCourant = false;
        dossiersCache.forEach(function (d) {
            var texte = d.numero + ' — ' + d.intitule;
            if (f && norm(texte).indexOf(f) === -1) { return; }
            var o = document.createElement('option');
            o.value = String(d.id);
            o.textContent = texte;
            dossierSelect.appendChild(o);
            if (String(d.id) === courant) { matchCourant = true; }
        });
        if (courant === '__none__') {
            dossierSelect.value = '__none__';
        } else if (courant && matchCourant) {
            dossierSelect.value = courant;
        }
    }

    function estPasSpecifique() {
        return !!(dossierSelect && dossierSelect.value === '__none__');
    }

    function majNouvelleSousCategorie() {
        if (!sousCategorieSelect) { return; }
        var neuf = sousCategorieSelect.value === '__new__';
        if (nouvelleSousCategorieWrap) { nouvelleSousCategorieWrap.hidden = !neuf; }
        if (neuf && nouvelleSousCategorieInput) {
            setTimeout(function () { nouvelleSousCategorieInput.focus(); }, 30);
        }
        if (!neuf && nouvelleSousCategorieErr) { nouvelleSousCategorieErr.textContent = ''; }
    }

    function renderChips() {
        if (!sousCategorieChips) { return; }
        sousCategorieChips.innerHTML = '';
        sousCategories.forEach(function (sc) {
            var chip = document.createElement('span');
            chip.className = 'tm-subcat-chip';
            var label = document.createElement('span');
            label.textContent = sc.nom;
            var btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'tm-subcat-del';
            btn.dataset.scId = String(sc.id);
            btn.title = 'Supprimer la sous-catégorie';
            btn.setAttribute('aria-label', 'Supprimer ' + sc.nom);
            btn.innerHTML = '<i class="bi bi-x-lg"></i>';
            chip.appendChild(label);
            chip.appendChild(btn);
            sousCategorieChips.appendChild(chip);
        });
    }

    function remplirSousCategories() {
        if (!sousCategorieSelect) { return; }
        var courant = sousCategorieSelect.value;
        sousCategorieSelect.innerHTML = '<option value="">Aucune sous-catégorie</option>';
        sousCategories.forEach(function (sc) {
            var o = document.createElement('option');
            o.value = sc.nom;
            o.textContent = sc.nom;
            sousCategorieSelect.appendChild(o);
        });
        var optNew = document.createElement('option');
        optNew.value = '__new__';
        optNew.textContent = '＋ Nouvelle sous-catégorie…';
        sousCategorieSelect.appendChild(optNew);
        var existe = false;
        for (var i = 0; i < sousCategorieSelect.options.length; i++) {
            if (sousCategorieSelect.options[i].value === courant) { existe = true; break; }
        }
        if (courant && existe) { sousCategorieSelect.value = courant; }
        renderChips();
        majNouvelleSousCategorie();
    }

    function chargerSousCategories() {
        if (!cfg.sousCategoriesUrl) { return Promise.resolve(); }
        return fetch(cfg.sousCategoriesUrl, { credentials: 'same-origin' })
            .then(function (r) { return r.json(); })
            .then(function (data) {
                if (data && data.ok && Array.isArray(data.sous_categories)) {
                    sousCategories = data.sous_categories;
                    remplirSousCategories();
                }
            })
            .catch(function () {});
    }

    function majModeDossier() {
        var sansDossier = estPasSpecifique();
        if (sousCategorieWrap) { sousCategorieWrap.hidden = !sansDossier; }
        if (tacheBlock) { tacheBlock.hidden = sansDossier; }
        if (dossierFiltre) { dossierFiltre.hidden = sansDossier; }
        if (dossierErr) { dossierErr.textContent = ''; }
        if (sansDossier) {
            chargerSousCategories();
        } else {
            if (sousCategorieSelect) { sousCategorieSelect.value = ''; }
            if (nouvelleSousCategorieWrap) { nouvelleSousCategorieWrap.hidden = true; }
            if (nouvelleSousCategorieInput) { nouvelleSousCategorieInput.value = ''; }
            if (nouvelleSousCategorieErr) { nouvelleSousCategorieErr.textContent = ''; }
        }
    }

    function supprimerSousCategorie(id) {
        if (!id) { return; }
        fetch(cfg.sousCategoriesUrl + '/' + encodeURIComponent(id), {
            method: 'DELETE',
            credentials: 'same-origin'
        })
            .then(function (r) { return r.json(); })
            .then(function (res) {
                if (res && res.ok) {
                    sousCategories = res.sous_categories || [];
                    remplirSousCategories();
                    toast('Sous-catégorie supprimée.', 'success');
                } else if (res && res.message) {
                    toast(res.message, 'warning');
                }
            })
            .catch(function () { toast('Erreur réseau.', 'danger'); });
    }

    function resetErreurs() {
        if (libelleErr) { libelleErr.textContent = ''; }
        if (dossierErr) { dossierErr.textContent = ''; }
        if (nouvelleTacheErr) { nouvelleTacheErr.textContent = ''; }
        if (nouvelleSousCategorieErr) { nouvelleSousCategorieErr.textContent = ''; }
    }

    function majNouvelleTache() {
        if (!tacheSelect) { return; }
        var neuf = tacheSelect.value === '__new__';
        if (nouvelleTacheWrap) { nouvelleTacheWrap.hidden = !neuf; }
        if (neuf && nouvelleTacheInput) {
            var courant = (libelleInput && libelleInput.value || '').trim();
            if (!nouvelleTacheInput.value.trim() && courant) { nouvelleTacheInput.value = courant; }
            setTimeout(function () { nouvelleTacheInput.focus(); }, 30);
        }
        if (!neuf && nouvelleTacheErr) { nouvelleTacheErr.textContent = ''; }
    }

    function chargerTaches(dossierId) {
        if (!tacheSelect) { return; }
        tacheSelect.innerHTML = '<option value="">Aucune tâche liée</option>';
        tacheSelect.disabled = true;
        autoTacheTitre = '';
        if (nouvelleTacheWrap) { nouvelleTacheWrap.hidden = true; }
        if (nouvelleTacheInput) { nouvelleTacheInput.value = ''; }
        if (nouvelleTacheErr) { nouvelleTacheErr.textContent = ''; }
        if (!dossierId) { return; }
        tacheSelect.innerHTML = '<option value="">Chargement…</option>';
        fetch(cfg.tachesUrl + '?dossier_id=' + encodeURIComponent(dossierId), { credentials: 'same-origin' })
            .then(function (r) { return r.json(); })
            .then(function (data) {
                tacheSelect.innerHTML = '<option value="">Aucune tâche liée</option>';
                var taches = (data && data.taches) || [];
                taches.forEach(function (t) {
                    var o = document.createElement('option');
                    o.value = String(t.id);
                    o.textContent = t.titre;
                    o.dataset.titre = t.titre;
                    tacheSelect.appendChild(o);
                });
                var optNew = document.createElement('option');
                optNew.value = '__new__';
                optNew.textContent = '＋ Nouvelle tâche…';
                tacheSelect.appendChild(optNew);
                tacheSelect.disabled = false;
            })
            .catch(function () {
                tacheSelect.innerHTML = '<option value="">Aucune tâche liée</option>';
                var optNew2 = document.createElement('option');
                optNew2.value = '__new__';
                optNew2.textContent = '＋ Nouvelle tâche…';
                tacheSelect.appendChild(optNew2);
                tacheSelect.disabled = false;
            });
    }

    function openStartModal() {
        if (!modalEl) { return; }
        resetErreurs();
        if (libelleInput) { libelleInput.value = ''; }
        if (dossierFiltre) { dossierFiltre.value = ''; }
        if (dossierSelect) { dossierSelect.value = ''; }
        if (tacheSelect) {
            tacheSelect.innerHTML = '<option value="">Aucune tâche liée</option>';
            tacheSelect.disabled = true;
        }
        autoTacheTitre = '';
        if (nouvelleTacheWrap) { nouvelleTacheWrap.hidden = true; }
        if (nouvelleTacheInput) { nouvelleTacheInput.value = ''; }
        if (sousCategorieSelect) { sousCategorieSelect.value = ''; }
        if (nouvelleSousCategorieWrap) { nouvelleSousCategorieWrap.hidden = true; }
        if (nouvelleSousCategorieInput) { nouvelleSousCategorieInput.value = ''; }
        if (sousCategorieWrap) { sousCategorieWrap.hidden = true; }
        if (tacheBlock) { tacheBlock.hidden = false; }
        if (dossierFiltre) { dossierFiltre.hidden = false; }
        if (seuilLabel) { seuilLabel.textContent = String(seuilMinutes); }
        remplirDossiers('');
        majModeDossier();
        var m = modal();
        if (m) { m.show(); }
        if (libelleInput) {
            setTimeout(function () { libelleInput.focus(); }, 250);
        }
        if (!dossiersCache.length) {
            fetch(cfg.actifUrl, { credentials: 'same-origin' })
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    if (data && Array.isArray(data.dossiers)) {
                        dossiersCache = data.dossiers;
                        remplirDossiers(dossierFiltre ? dossierFiltre.value : '');
                    }
                })
                .catch(function () {});
        }
    }

    function submitStart(e) {
        if (e) { e.preventDefault(); }
        resetErreurs();
        var libelle = (libelleInput.value || '').trim();
        var sansDossier = estPasSpecifique();
        var dossierId = sansDossier ? '' : (dossierSelect ? dossierSelect.value : '');
        var choixTache = sansDossier ? '' : (tacheSelect ? tacheSelect.value : '');
        var nouvelleTitre = (nouvelleTacheInput ? nouvelleTacheInput.value : '').trim();
        if (!libelle && choixTache === '__new__' && nouvelleTitre) {
            libelle = nouvelleTitre;
            if (libelleInput) { libelleInput.value = nouvelleTitre; }
        }
        var choixSousCat = sansDossier && sousCategorieSelect ? sousCategorieSelect.value : '';
        var nouvelleSousCat = (nouvelleSousCategorieInput ? nouvelleSousCategorieInput.value : '').trim();
        var sousCategorie = '';
        var ok = true;
        if (!libelle) {
            libelleErr.textContent = 'Indiquez le nom de la tâche.';
            libelleInput.focus();
            ok = false;
        }
        if (!sansDossier && !dossierId) {
            dossierErr.textContent = 'Choisissez le dossier associé.';
            if (ok && dossierSelect) { dossierSelect.focus(); }
            ok = false;
        }
        if (!sansDossier && choixTache === '__new__' && !nouvelleTitre) {
            if (nouvelleTacheErr) { nouvelleTacheErr.textContent = 'Indiquez le titre de la nouvelle tâche.'; }
            if (nouvelleTacheInput) { nouvelleTacheInput.focus(); }
            ok = false;
        }
        if (sansDossier) {
            if (choixSousCat === '__new__') {
                if (!nouvelleSousCat) {
                    if (nouvelleSousCategorieErr) { nouvelleSousCategorieErr.textContent = 'Indiquez le nom de la sous-catégorie.'; }
                    if (nouvelleSousCategorieInput) { nouvelleSousCategorieInput.focus(); }
                    ok = false;
                } else {
                    sousCategorie = nouvelleSousCat;
                }
            } else if (choixSousCat) {
                sousCategorie = choixSousCat;
            }
        }
        if (!ok) { return; }

        var dejaDemande = false;
        try { dejaDemande = localStorage.getItem('tm_idle_prompted') === '1'; } catch (err) {}
        if (!dejaDemande && !surveillanceOsActive()) {
            activerSurveillancePc(true);
        }
        submitBtn.disabled = true;
        var tacheId = !sansDossier && choixTache && choixTache !== '__new__' ? choixTache : null;
        var payload;
        if (sansDossier) {
            payload = { libelle: libelle, sans_dossier: true, sous_categorie: sousCategorie };
        } else {
            payload = { libelle: libelle, dossier_id: dossierId, tache_id: tacheId };
            if (choixTache === '__new__') { payload.nouvelle_tache = nouvelleTitre; }
        }
        postJSON(cfg.demarrerUrl, payload)
            .then(function (res) {
                submitBtn.disabled = false;
                if (res && res.ok && res.active) {
                    syncBase(res.active);
                    lastActivityAt = Date.now();
                    idleSignalSent = false;
                    if (osIdleState === true) { majEtatOsIdle(false); }
                    var m = modal();
                    if (m) { m.hide(); }
                    render();
                    showPanel(true);
                    toast('Chrono démarré — ' + res.active.libelle, 'success');
                    emitChanged({ started: true });
                    if (sansDossier) { chargerSousCategories(); }
                } else if (res && res._status === 409 && res.active) {
                    // Déjà un suivi en cours : on l'affiche sans en créer un second.
                    syncBase(res.active);
                    lastActivityAt = Date.now();
                    var m2 = modal();
                    if (m2) { m2.hide(); }
                    render();
                    showPanel(true);
                    toast('Un suivi est déjà en cours.', 'info');
                } else {
                    var msg = (res && res.message) || 'Impossible de démarrer le chrono.';
                    if (res && res._status === 403) {
                        dossierErr.textContent = msg;
                    } else {
                        libelleErr.textContent = msg;
                    }
                    toast(msg, 'danger');
                }
            })
            .catch(function () {
                submitBtn.disabled = false;
                toast('Erreur réseau : chrono non démarré.', 'danger');
            });
    }

    /* ---------------------------------------------------------------------
       Activité souris / clavier
       --------------------------------------------------------------------- */
    var ACTIVITY_EVENTS = ['mousemove', 'mousedown', 'wheel', 'scroll', 'keydown', 'touchstart', 'pointerdown'];
    var activityThrottle = 0;
    function onActivity() {
        var now = Date.now();
        lastActivityAt = now;
        if (surveillanceOsActive()) {
            if (osIdleState === true) { majEtatOsIdle(false); }
            return;
        }
        if (now - activityThrottle < 400) { return; }
        activityThrottle = now;
        if (active && active.statut === 'en_pause' && active.dernier_motif_pause === 'inactivite') {
            if (resumeTimer) { clearTimeout(resumeTimer); }
            resumeTimer = setTimeout(function () {
                resumeTimer = null;
                signalReprise();
            }, 250);
        }
    }
    ACTIVITY_EVENTS.forEach(function (evt) {
        document.addEventListener(evt, onActivity, { passive: true, capture: true });
    });

    function isEditable(target) {
        if (!target || !target.tagName) { return false; }
        var tag = target.tagName.toUpperCase();
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') { return true; }
        if (target.isContentEditable) { return true; }
        return false;
    }

    document.addEventListener('keydown', function (e) {
        if (!e.altKey || e.ctrlKey || e.metaKey) { return; }
        var code = e.code || '';
        var key = (e.key || '').toLowerCase();
        var estT = (code === 'KeyT' || key === 't');
        var estP = (code === 'KeyP' || key === 'p');
        if (!estT && !estP) { return; }
        if (estT && isEditable(e.target)) { return; }
        e.preventDefault();
        if (modalEl && modalEl.classList.contains('show')) { return; }
        if (estP) {
            if (active && !busy) { basculerPause(); }
            return;
        }
        if (active) {
            showPanel(panel.hidden);
        } else {
            openStartModal();
        }
    }, true);

    /* ---------------------------------------------------------------------
       Événements UI
       --------------------------------------------------------------------- */
    fab.addEventListener('click', function () {
        if (active) {
            showPanel(panel.hidden);
        } else {
            openStartModal();
        }
    });
    panelClose.addEventListener('click', function () { showPanel(false); });
    pauseBtn.addEventListener('click', basculerPause);
    stopBtn.addEventListener('click', arreter);
    if (watchBtn) {
        watchBtn.addEventListener('click', function (e) {
            e.preventDefault();
            e.stopPropagation();
            activerSurveillancePc(false);
        });
    }

    if (form) { form.addEventListener('submit', submitStart); }
    if (dossierFiltre) {
        dossierFiltre.addEventListener('input', function () { remplirDossiers(dossierFiltre.value); });
    }
    if (dossierSelect) {
        dossierSelect.addEventListener('change', function () {
            if (dossierErr) { dossierErr.textContent = ''; }
            majModeDossier();
            chargerTaches(estPasSpecifique() ? '' : dossierSelect.value);
        });
    }
    if (sousCategorieSelect) {
        sousCategorieSelect.addEventListener('change', function () {
            if (nouvelleSousCategorieErr) { nouvelleSousCategorieErr.textContent = ''; }
            majNouvelleSousCategorie();
        });
    }
    if (sousCategorieChips) {
        sousCategorieChips.addEventListener('click', function (e) {
            var btn = e.target.closest('[data-sc-id]');
            if (btn) { supprimerSousCategorie(btn.dataset.scId); }
        });
    }
    if (tacheSelect) {
        tacheSelect.addEventListener('change', function () {
            majNouvelleTache();
            if (!libelleInput) { return; }
            var opt = tacheSelect.options[tacheSelect.selectedIndex];
            var titre = opt && opt.dataset ? (opt.dataset.titre || '') : '';
            var courant = libelleInput.value.trim();
            if (titre && (!courant || courant === autoTacheTitre)) {
                libelleInput.value = titre;
                autoTacheTitre = titre;
                if (libelleErr) { libelleErr.textContent = ''; }
            }
        });
    }

    /* ---------------------------------------------------------------------
       Boucles : affichage 500 ms, heartbeat 20 s, veille inactivité 1 s
       --------------------------------------------------------------------- */
    setInterval(function () {
        if (!active) { return; }
        var hms = fmtHMS(elapsedNow());
        fabTime.textContent = hms;
        panelTimer.textContent = hms;
        document.title = '\u23F1 ' + hms + ' · ' + (active.libelle || 'Suivi') + ' — ' + baseTitle;
    }, 500);

    setInterval(function () {
        heartbeat();
    }, 20000);

    setInterval(function () {
        if (!active) { return; }
        redemarrerIdleDetectorSiBesoin();
        if (surveillanceOsActive()) {
            if (active.statut === 'en_cours' && osIdleState === true && !busy && !idleSignalSent) {
                signalInactivite();
            } else if (active.statut === 'en_pause' && active.dernier_motif_pause === 'inactivite' && osIdleState === false && !busy) {
                signalReprise();
            }
            return;
        }
        if (active.statut === 'en_cours' && !busy && !idleSignalSent &&
            pageEstActive() && (Date.now() - lastActivityAt) >= seuilMinutes * 60000) {
            signalInactivite();
        }
    }, 1000);

    document.addEventListener('visibilitychange', function () {
        if (document.hidden || !active) { return; }
        if (surveillanceOsActive()) {
            if (osIdleState !== false) { return; }
            lastActivityAt = Date.now();
            if (active.statut === 'en_pause' && active.dernier_motif_pause === 'inactivite') { signalReprise(); }
            heartbeat();
            return;
        }
        lastActivityAt = Date.now();
        if (active.statut === 'en_pause' && active.dernier_motif_pause === 'inactivite') { signalReprise(); }
        heartbeat();
    });

    window.addEventListener('focus', function () {
        if (!active) { return; }
        if (surveillanceOsActive()) {
            if (osIdleState !== false) { return; }
            lastActivityAt = Date.now();
            if (active.statut === 'en_pause' && active.dernier_motif_pause === 'inactivite') { signalReprise(); }
            return;
        }
        lastActivityAt = Date.now();
        if (active.statut === 'en_pause' && active.dernier_motif_pause === 'inactivite') { signalReprise(); }
    });

    if (seuilLabel) { seuilLabel.textContent = String(seuilMinutes); }
    document.addEventListener('tm:refresh', function () { chargerActif(); });
    initialiserSurveillance();
    chargerActif();
})();
