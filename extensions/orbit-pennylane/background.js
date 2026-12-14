/*
 * Service worker Orbit : capture le jeton depuis l'URL de l'onglet avant tout
 * rechargement/redirection (survit au login Pennylane).
 */
var APPS = ['http://127.0.0.1:5000', 'http://localhost:5000'];

function capturer(url) {
    var m = /[#&]orbit-token=([^&]+)/.exec(url || '');
    if (!m) { return; }
    var token = decodeURIComponent(m[1]);
    chrome.storage.local.get(['orbitPending'], function (o) {
        var p = o.orbitPending || {};
        if (p.token === token) { return; }
        chrome.storage.local.set({
            orbitPending: { token: token, dossierId: p.dossierId || null, app: p.app || APPS[0], ts: Date.now() }
        });
    });
}

chrome.tabs.onUpdated.addListener(function (tabId, info, tab) {
    if (info && info.url) { capturer(info.url); }
    else if (tab && tab.url) { capturer(tab.url); }
});
