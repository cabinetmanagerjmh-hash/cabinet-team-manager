const assert = require('assert');
const fm = require('../field-map.js');

// Reconnaissance des libellés Pennylane
assert.strictEqual(fm.matchField('Raison sociale'), 'raison_sociale');
assert.strictEqual(fm.matchField('email'), 'email');
assert.strictEqual(fm.matchField('Téléphone'), 'telephone');
assert.strictEqual(fm.matchField('Forme juridique'), 'type_dossier');
assert.strictEqual(fm.matchField('Expert-comptable'), 'expert_comptable');
assert.strictEqual(fm.matchField('Champ inconnu'), null);

// Extraction de la valeur depuis le payload
const p = { nom: 'ACME', honoraires_an: 5400,
            collaborateurs: { comptable: 'A', social: null } };
assert.strictEqual(fm.valeurPour(p, 'nom'), 'ACME');
assert.strictEqual(fm.valeurPour(p, 'honoraires_an'), '5400');
assert.strictEqual(fm.valeurPour(p, 'collaborateurs.comptable'), 'A');
assert.strictEqual(fm.valeurPour(p, 'collaborateurs.social'), null);
assert.strictEqual(fm.valeurPour(p, 'email'), null);

console.log('field-map: OK');
