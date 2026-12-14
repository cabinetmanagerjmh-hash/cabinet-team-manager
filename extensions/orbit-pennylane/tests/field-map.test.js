const assert = require('assert');
const fm = require('../field-map.js');

// Reconnaissance des libellés Pennylane
assert.strictEqual(fm.matchField('Raison sociale'), 'raison_sociale');
assert.strictEqual(fm.matchField('Nom'), 'nom');
assert.strictEqual(fm.matchField('Prénom'), null);
assert.strictEqual(fm.matchField('Prénom du contact'), null);
assert.strictEqual(fm.matchField('email'), 'email');
assert.strictEqual(fm.matchField('Téléphone'), 'telephone');
assert.strictEqual(fm.matchField('Type de dossier'), 'type_dossier');
assert.strictEqual(fm.matchField('Forme juridique'), null);
assert.strictEqual(fm.matchField('Expert-comptable'), 'expert_comptable');
assert.strictEqual(fm.matchField('Comptable'), 'collaborateurs.comptable');
assert.strictEqual(fm.matchField('Social'), 'collaborateurs.social');
assert.strictEqual(fm.matchField('Juridique'), 'collaborateurs.juridique');
assert.strictEqual(fm.matchField('Champ inconnu'), null);

// Couverture des clés du payload serveur (construire_payload)
['nom', 'raison_sociale', 'email', 'telephone', 'etablissement',
 'expert_comptable', 'type_dossier', 'honoraires_an',
 'collaborateurs.comptable', 'collaborateurs.social', 'collaborateurs.juridique'
].forEach(function (k) {
    assert.ok(Object.prototype.hasOwnProperty.call(fm.MATCHERS, k), 'matcher manquant: ' + k);
});

// Extraction de la valeur depuis le payload
const p = { nom: 'ACME', honoraires_an: 5400,
            collaborateurs: { comptable: 'A', social: null } };
assert.strictEqual(fm.valeurPour(p, 'nom'), 'ACME');
assert.strictEqual(fm.valeurPour(p, 'honoraires_an'), '5400');
assert.strictEqual(fm.valeurPour(p, 'collaborateurs.comptable'), 'A');
assert.strictEqual(fm.valeurPour(p, 'collaborateurs.social'), null);
assert.strictEqual(fm.valeurPour(p, 'email'), null);
assert.strictEqual(fm.valeurPour({ collaborateurs: { comptable: 0 } }, 'collaborateurs.comptable'), '0');

console.log('field-map: OK');
