/*
 * Content script Orbit (app.pennylane.com).
 * 1) Lit le jeton dans l'URL (#orbit-token=…) et le mémorise (survit au login).
 * 2) Récupère le payload via l'app, remplit les champs.
 * 3) Sur la page société créée, renvoie l'id à l'app (confirmer).
 */
(function () {
    var APPS = ['http://127.0.0.1:5000', 'http://localhost:5000'];  // ajouter l'URL de prod ici
    var STORAGE_KEY = 'orbitPending';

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
            var lab = document.querySelector('label[for="' + champ.id + '"]');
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
        var d = document.createElement('div');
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
        }).then(function () { storeClear(); }).catch(function () {});
    }

    function demarrer() {
        if (estPageSociete()) {
            storeGet(function (pending) {
                if (pending && pending.token && pending.dossierId) { confirmerCreation(pending); }
            });
            return;
        }

        var hashToken = tokenDepuisHash();
        if (hashToken) {
            storeSet({ token: hashToken, dossierId: null, app: APPS[0] }, function () {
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
                    storeSet({ token: pending.token, dossierId: res.dossier_onb_id, app: base });
                    var n = remplir(res.payload || {});
                    banniere('Orbit : ' + n + ' champ(s) pré-rempli(s). Créez le dossier.');
                }).catch(function () {});
        });
    }

    demarrer();
})();
