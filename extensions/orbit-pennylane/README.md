# Orbit — extension de pré-remplissage Pennylane

Pré-remplit le formulaire de création de dossier Pennylane quand un dossier
d'onboarding atteint 100 % dans JMH Orbit.

## Installation (Chrome / Edge)

1. Ouvrir `chrome://extensions`.
2. Activer le **Mode développeur** (en haut à droite).
3. **Charger l'extension non empaquetée** → sélectionner ce dossier
   (`extensions/orbit-pennylane`).
4. Épingler l'extension à la barre d'outils (optionnel).

## Utilisation

- Dans JMH Orbit, terminer toutes les étapes d'un dossier : la sous-fenêtre
  « Créer le dossier dans Pennylane » s'ouvre.
- Cliquer **Ouvrir Pennylane** : la page de création s'ouvre dans une popup.
  - Si vous n'êtes pas connecté, connectez-vous : après le login, l'extension
    remplit automatiquement les champs.
- Créer le dossier : l'extension renvoie alors l'identifiant à JMH Orbit, qui
  relie automatiquement le dossier.

Un service worker (`background.js`) capture le jeton Orbit depuis l'URL de
l'onglet au fil des navigations, avant toute redirection de serveur : l'état
`orbitPending` survit donc à la redirection vers `/login`.

## Champs pris en charge

Correspondance libellé Pennylane → clé du payload (`construire_payload`) :

| Libellé Pennylane | Clé payload |
| --- | --- |
| Raison sociale | `raison_sociale` |
| Nom | `nom` |
| E-mail | `email` |
| Téléphone | `telephone` |
| Établissement | `etablissement` |
| Expert-comptable | `expert_comptable` |
| **Type de dossier** | `type_dossier` |
| Honoraires | `honoraires_an` |
| Comptable | `collaborateurs.comptable` |
| Social | `collaborateurs.social` |
| Juridique | `collaborateurs.juridique` |

`type_dossier` est associé à « Type de dossier » (et non à « Forme
juridique »). Les trois clés `collaborateurs.*` alimentent le sélecteur de
collaborateur correspondant.

## Production

Ajouter l'origine de l'app déployée (URL Render) dans `manifest.json`
(`host_permissions`) et dans `APPS` (`content.js`).
