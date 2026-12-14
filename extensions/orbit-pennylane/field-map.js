/*
 * Orbit — matcher de champs Pennylane.
 * Clés identiques à construire_payload() (app/integrations/pl_onboarding.py).
 * Les regex sont testées contre « label + nom + placeholder + id » d'un champ.
 * Exécutable en navigateur (window.OrbitFieldMap) et en Node (module.exports).
 */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) { module.exports = factory(); }
    else { root.OrbitFieldMap = factory(); }
})(typeof self !== 'undefined' ? self : this, function () {
    var MATCHERS = {
        raison_sociale: [/raison\s*sociale/i, /d[eé]nomination/i, /nom\s*(de\s*la\s*)?soci[eé]t[eé]/i],
        nom: [/(?<![eé])\bnom\b/i, /nom\s*commercial/i, /nom\s*du\s*client/i],
        email: [/e-?mail/i, /courriel/i],
        telephone: [/t[eé]l[eé]phone/i, /\bt[eé]l\b/i],
        etablissement: [/[eé]tablissement/i],
        expert_comptable: [/expert[-\s]*comptable/i, /chef\s*de\s*mission/i],
        type_dossier: [/type\s*(de\s*)?dossier/i],
        honoraires_an: [/honoraires/i],
        "collaborateurs.comptable": [/comptable/i],
        "collaborateurs.social": [/\bsocial\b/i],
        "collaborateurs.juridique": [/^(?![\s\S]*forme\s+juridique)[\s\S]*juridique/i]
    };

    function matchField(haystack) {
        var text = String(haystack == null ? '' : haystack);
        for (var cle in MATCHERS) {
            if (!Object.prototype.hasOwnProperty.call(MATCHERS, cle)) { continue; }
            var regs = MATCHERS[cle];
            for (var i = 0; i < regs.length; i++) {
                if (regs[i].test(text)) { return cle; }
            }
        }
        return null;
    }

    function valeurPour(payload, cle) {
        if (!payload || !cle) { return null; }
        if (cle.indexOf('collaborateurs.') === 0) {
            var sub = cle.slice('collaborateurs.'.length);
            if (!payload.collaborateurs) { return null; }
            var cv = payload.collaborateurs[sub];
            if (cv === undefined || cv === null || cv === '') { return null; }
            return typeof cv === 'number' ? String(cv) : cv;
        }
        var v = payload[cle];
        if (v === undefined || v === null || v === '') { return null; }
        return typeof v === 'number' ? String(v) : v;
    }

    return { MATCHERS: MATCHERS, matchField: matchField, valeurPour: valeurPour };
});
