/*
 * Content script Orbit (app.pennylane.com).
 * 1) Lit le jeton dans l'URL (#orbit-token=…) et le mémorise (survit au login).
 * 2) Récupère le payload via l'app, remplit les champs.
 * 3) Sur la page société créée, renvoie l'id à l'app (confirmer).
 */
(function () {
    var APPS = ['http://127.0.0.1:5000', 'http://localhost:5000'];  // ajouter l'URL de prod ici
    var STORAGE_KEY = 'orbitPending';
    var TTL_MS = 600000;  // 10 min, aligné sur JETON_TTL_SECONDS

    function storeGet(cb) { chrome.storage.local.get([STORAGE_KEY], function (o) { cb(o[STORAGE_KEY] || null); }); }
    function storeSet(v, cb) { var o = {}; o[STORAGE_KEY] = v; chrome.storage.local.set(o, cb || function () {}); }
    function storeClear(cb) { chrome.storage.local.remove([STORAGE_KEY], cb || function () {}); }
    function appBase(pending) { return (pending && pending.app) || APPS[0]; }

    function tokenDepuisHash() {
        var m = /[#&]orbit-token=([^&]+)/.exec(location.hash);
        return m ? decodeURIComponent(m[1]) : null;
    }
    function estPageLogin() {
        return !!document.querySelector('input[type="password"]') || /\/login/i.test(location.pathname);
    }
    function estPageSociete() { return /\/portfolio\/crm\/companies\/(\d+)/.test(location.pathname); }
    function idSociete() {
        var m = /\/portfolio\/crm\/companies\/(\d+)/.exec(location.pathname);
        return m ? m[1] : null;
    }

    function libelleDe(champ) {
        var parts = [];
        if (champ.id) {
            var sel = (window.CSS && window.CSS.escape) ? window.CSS.escape(champ.id) : champ.id;
            var lab = document.querySelector('label[for="' + sel + '"]');
            if (lab) { parts.push(lab.textContent); }
        }
        var parent = champ.closest('label');
        if (parent) { parts.push(parent.textContent); }
        parts.push(champ.getAttribute('name') || '');
        parts.push(champ.getAttribute('placeholder') || '');
        parts.push(champ.id || '');
        return parts.join(' ');
    }

    function remplir(payload) {
        var remplis = 0;
        document.querySelectorAll('input, textarea, select').forEach(function (champ) {
            if (champ.type === 'hidden' || champ.disabled) { return; }
            var cle = window.OrbitFieldMap.matchField(libelleDe(champ));
            if (!cle) { return; }
            var val = window.OrbitFieldMap.valeurPour(payload, cle);
            if (val === null) { return; }
            if (champ.tagName === 'SELECT') {
                var opt = Array.prototype.find.call(champ.options, function (o) {
                    return o.textContent.trim().toLowerCase() === String(val).toLowerCase();
                });
                if (!opt) { return; }
                champ.value = opt.value;
            } else {
                champ.value = val;
            }
            champ.dispatchEvent(new Event('input', { bubbles: true }));
            champ.dispatchEvent(new Event('change', { bubbles: true }));
            remplis += 1;
        });
        return remplis;
    }

    function banniere(msg) {
        var ancienne = document.getElementById('orbit-banner');
        if (ancienne) { ancienne.remove(); }
        var d = document.createElement('div');
        d.id = 'orbit-banner';
        d.textContent = msg;
        d.style.cssText = 'position:fixed;top:12px;right:12px;z-index:2147483647;' +
            'background:#1F6A88;color:#fff;padding:10px 14px;border-radius:8px;' +
            'font:13px/1.4 system-ui;box-shadow:0 6px 20px rgba(0,0,0,.3)';
        document.body.appendChild(d);
    }

    function confirmerCreation(pending) {
        var id = idSociete();
        if (!id) { return; }
        fetch(appBase(pending) + '/api/onboarding/' + pending.dossierId + '/pennylane/confirmer', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token: pending.token, customer_id: id })
        }).then(function (r) {
            if (r && r.ok) { storeClear(); }
            else { banniere('Orbit : liaison échouée (' + (r ? r.status : 'réseau') + '). Réessayez.'); }
        }).catch(function () { banniere('Orbit : liaison impossible (réseau).'); });
    }

    function demarrer() {
        if (estPageSociete()) {
            storeGet(function (pending) {
                if (!pending || !pending.token || !pending.dossierId) { return; }
                if (pending.ts && (Date.now() - pending.ts) > TTL_MS) { storeClear(); return; }
                confirmerCreation(pending);
            });
            return;
        }

        var hashToken = tokenDepuisHash();
        if (hashToken) {
            storeSet({ token: hashToken, dossierId: null, app: APPS[0], ts: Date.now() }, function () {
                history.replaceState(null, '', location.pathname + location.search);
            });
        }
        if (estPageLogin()) { return; }

        storeGet(function (pending) {
            if (!pending || !pending.token) { return; }
            var base = appBase(pending);
            fetch(base + '/api/orbit/pennylane/prefill?token=' + encodeURIComponent(pending.token))
                .then(function (r) { return r.ok ? r.json() : null; })
                .then(function (res) {
                    if (!res || !res.ok) { return; }
                    storeSet({ token: pending.token, dossierId: res.dossier_onb_id, app: base, ts: pending.ts || Date.now() });
                    var essais = 0;
                    (function tenter() {
                        var n = remplir(res.payload || {});
                        if (n === 0 && essais < 10) { essais += 1; setTimeout(tenter, 500); return; }
                        banniere('Orbit : ' + n + ' champ(s) pré-rempli(s). Créez le dossier.');
                    })();
                }).catch(function () {});
        });
    }

    function hookNavigation() {
        var last = location.href;
        function onChange() {
            if (location.href !== last) { last = location.href; demarrer(); }
        }
        window.addEventListener('popstate', onChange);
        window.addEventListener('hashchange', onChange);
        ['pushState', 'replaceState'].forEach(function (m) {
            var orig = history[m];
            history[m] = function () { var r = orig.apply(this, arguments); onChange(); return r; };
        });
        setInterval(onChange, 800);
    }

    demarrer();
    hookNavigation();
})();
