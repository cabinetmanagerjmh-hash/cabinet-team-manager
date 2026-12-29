# Création d'un dossier Pennylane en fin d'onboarding — design

- Date : 2026-12-14
- Statut : validé par l'utilisateur (design), implémentation non commencée
- Portée : JMH Orbit (Flask) + extension Chrome

## 1. Contexte et objectif

Quand **toutes les étapes applicables** d'un dossier d'onboarding sont terminées
(100 %), l'application doit déclencher la **création du dossier correspondant
dans Pennylane**, avec tous les champs remplis automatiquement.

Décisions produit actées avec l'utilisateur :

- **Déclencheur** : à la fin de **toutes** les étapes (100 %), pas à une étape
  intermédiaire.
- **UX** : une **sous-fenêtre dans l'app** s'ouvre sur la page de création de
  dossier Pennylane, « liée automatiquement » à l'app.
- **Comportement si non connecté** : l'utilisateur fait le login Pennylane dans
  la sous-fenêtre, puis il est ramené à l'écran de création avec **tous les
  champs pré-remplis**.
- **Architecture retenue** : **hybride en 2 étapes** (pont par extension
  Chrome d'abord, création serveur-side ensuite).

## 2. Contraintes techniques (constatées)

- **API officielle Pennylane = lecture seule** pour les companies
  (`app/integrations/pennylane.py` : `list_companies`, `resolve_company_for_dossier`).
  Aucun endpoint public de création → impossible de créer via l'API v2.
- **Iframe impossible** : `X-Frame-Options: SAMEORIGIN` sur app.pennylane.com
  (vérifié). On ne peut donc pas embarquer la page dans un `<iframe>`.
- **Anti-bot** : HTTP 418, cookies `cf_clearance` / `__cf_bm` + session
  `_jeancaisse_session` / `remember_user_token` (cf.
  `app/integrations/pl_cookies.py`).
- **Aucune factory Flask** : `from app import app` (module-level `app`).
- **Endpoints web internes** Pennylane non documentés : le motif déjà retenu
  pour le portefeuille est la capture « Copy as cURL »
  (`app/integrations/pl_portefeuille.py`, `extraire_requete`).
- Le modèle courant ne peut pas lire les images → vérifications par DOM /
  styles calculés / Playwright.

## 3. Architecture : hybride en 2 étapes

### Livraison 1 — Pont « pré-remplissage » (extension Chrome + sous-fenêtre)

Objectif : satisfaire l'UX demandée sans dépendre d'un endpoint de création
serveur. L'app ouvre une **popup** vers Pennylane ; une extension Chrome lit un
**payload** généré par l'app et remplit le formulaire de création.

Séquence :

1. À 100 %, le serveur **prépare un payload** (mapping des champs de
   `OnboardingDossier` → champs du formulaire Pennylane) et le stocke côté app,
   indexé par un **jeton à usage unique** (TTL 10 min, lié à l'id dossier +
   id utilisateur), dans `AppSetting`.
2. Le frontend de `onboarding_detail` ouvre une **sous-fenêtre**
   (`window.open`) vers l'URL Pennylane de création de dossier, en passant le
   jeton (fragment `#orbit-token=…`).
3. L'**extension Chrome (Manifest V3)** :
   - content script sur `app.pennylane.com` : lit le jeton dans le fragment ;
   - si la **page de login** est détectée : attend la fin du login, puis le
     retour vers l'écran de création ;
   - récupère le payload via `GET /api/orbit/pennylane/prefill?token=…`
     (autorisé CORS pour `app.pennylane.com`) ;
   - **remplit les champs** du formulaire ;
   - après création, lit l'**id société** créé (URL
     `/portfolio/crm/companies/<id>`) et le renvoie à l'app
     (`POST /api/onboarding/<id>/pennylane/confirmer`), qui **marque l'étape
     `dossier_pennylane` faite** et stocke l'id ;
   - si l'utilisateur **quitte sans créer** : annulation propre, l'app reste
     au 100 % et peut reproposer plus tard.

La livraison 1 est **autonome et testable seule** : elle ne suppose ni session
Pennylane côté serveur, ni endpoint de création connu.

### Livraison 2 — Création serveur-side (session web présente)

Objectif : quand une **session web Pennylane** est déjà active dans l'app
(mécanisme `app/integrations/pennylane_web.py` : `has_web_session`,
`_headers`, `set_web_session`), créer le dossier **sans** ouvrir Pennylane.

- Modèle de requête de création capturé par « Copy as cURL » (comme le
  portefeuille), stocké dans `AppSetting` (`ONBOARDING_PL_CURL_CREATE`).
- Exécution serveur (`POST /api/onboarding/<id>/pennylane/creer`) → parse de
  l'id créé → lien automatique + étape marquée.
- Marquée **expérimentale** : dépend d'endpoints internes non documentés,
  susceptible de casser à chaque refonte Pennylane ; dégradation en douceur
  vers la livraison 1.

## 4. Flux détaillé (nominal, livraison 1)

1. Utilisateur marque la dernière étape via `POST /onboarding/<id>/etape`
   (`app/routes_onboarding.py:568`).
2. Après `commit`, si `pourcentage() == 100` et qu'aucune proposition n'est déjà
   en attente : le serveur **génère le payload + jeton** et positionne un
   drapeau d'idempotence par dossier.
3. La réponse JSON (`X-Requested-With`) renvoie `pennylane_prefill_ready: true`
   → le frontend ouvre la sous-fenêtre.
4. Repli : si l'utilisateur recharge `onboarding_detail` (`GET`) et que la
   proposition est en attente, la sous-fenêtre est reproposée.
5. Extension : login éventuel → remplissage → création → `confirmer`.
6. App : lien `pennylane_customer_id`, étape `dossier_pennylane` marquée faite,
   notification/flash de succès, drapeau remis à « traité ».

## 5. Données et migrations

Colonnes à ajouter sur `onboarding_dossiers` (motif `ALTER TABLE` idempotent
déjà utilisé dans `app/__init__.py` pour `sans_date` / responsables) :

| Colonne | Type | Rôle |
|---|---|---|
| `pennylane_customer_id` | String | id société Pennylane lié |
| `pennylane_sync_statut` | String | `jamais` \| `propose` \| `cree` \| `annule` \| `erreur` |
| `pennylane_sync_le` | DateTime | horodatage dernier événement |
| `pennylane_payload` | Text (JSON) | dernier payload généré (diagnostic/reprise) |

Réglages (`AppSetting`) :

| Clé | Type | Rôle |
|---|---|---|
| `ONBOARDING_PL_AUTO` | bool | activer le déclenchement auto à 100 % |
| `ONBOARDING_PL_CURL_CREATE` | text | modèle de requête de création (livraison 2) |
| `ONBOARDING_PL_PREFILL_<jeton>` | json | payload à usage unique (TTL 10 min) |

## 6. Endpoints

| Route | Méthode | Rôle |
|---|---|---|
| `/api/onboarding/<id>/pennylane/proposer` | GET | construit payload + jeton, renvoie l'URL de création |
| `/api/orbit/pennylane/prefill` | GET | renvoie le payload pour l'extension (`?token=`) |
| `/api/onboarding/<id>/pennylane/confirmer` | POST | lie `pennylane_customer_id`, marque l'étape |
| `/api/onboarding/<id>/pennylane/creer` | POST | création serveur-side (livraison 2) |
| `/api/onboarding/<id>/pennylane/annuler` | POST | l'utilisateur refuse/abandonne la proposition |

## 7. Mapping des champs (à finaliser par capture)

Base de départ (à confirmer/renommer après capture du formulaire Pennylane) :

| OnboardingDossier | Cible Pennylane |
|---|---|
| `nom_dossier` / `nom_client` | nom de la société |
| `mail` | email de contact |
| `telephone` | téléphone |
| `etablissement` | établissement / adresse |
| `type_dossier` (`TYPES_DOSSIER`) | forme juridique / type |
| `ec_chef_mission` | expert-comptable / signataire |
| `honoraires_an` | honoraires annuels (si présent) |
| `collab_comptable/social/juridique` | collaborateurs |

Les noms exacts des champs DOM Pennylane sont arbitrés lors de
l'implémentation, via une capture réelle (jamais devinés).

## 8. Sécurité

- Jeton **à usage unique**, **TTL 10 min**, lié à `(dossier_onb_id, user_id)` ;
  consommé à la première lecture réussie.
- `prefill` : CORS restreint à `https://app.pennylane.com` ; **aucun** renvoi de
  secrets (ni `pennylane_api_token`, ni cookies).
- Le payload ne contient **que** les champs du dossier concerné, masquant tout
  champ libre sensible éventuel.
- L'endpoint `confirmer` re-vérifie que l'utilisateur a le droit d'éditer le
  dossier (`_peut_editer` / `_refuse_edition`, motif existant).
- Pas de nouvelle surface d'écriture Pennylane hors session/capture déjà en place.

## 9. Gestion des erreurs

- **100 % puis abandon** : drapeau `annule`, la proposition peut être relancée
  depuis la fiche.
- **Login échoué / Pennylane indisponible** : message dans la sous-fenêtre,
  l'app conserve l'état « propose ».
- **Doublon** : avant création, `resolve_company_for_dossier` est consulté pour
  proposer de **lier** une société existante plutôt que d'en créer une.
- **Livraison 2 en échec (418 / 404 interne)** : repli automatique sur la
  livraison 1 + log diagnostic.

## 10. Tests

- **Unitaires** : constructeur de payload (mapping champs) ; idempotence du
  drapeau ; consommation du jeton (unicité + expiration) ; marquage de l'étape
  `dossier_pennylane` au `confirmer`.
- **Routes** (cookie de session signé comme les tests existants) :
  `proposer`, `prefill` (CORS + token invalide/expiré), `confirmer`, `annuler`.
- **Isolation** : aucun test ne doit frapper le vrai Pennylane (mock de
  `pennylane_web` / cURL).
- **Manuel Playwright** : ouverture de la sous-fenêtre, remplissage, retour du
  login, liaison finale.
- Suite complète attendue : **378 tests** restent verts + nouveaux cas.

## 11. Fichiers impactés (prévu)

- `app/routes_onboarding.py` : déclencheur à 100 % (`onboarding_etape`,
  `onboarding_detail`), nouveaux endpoints, marquage d'étape.
- `app/integrations/pennylane_web.py` / `pl_portefeuille.py` : réutilisation du
  motif de session/capture pour la livraison 2.
- `app/models.py` : nouvelles colonnes `OnboardingDossier`.
- `app/__init__.py` : `ALTER TABLE` idempotents.
- `templates/onboarding_detail.html` : sous-fenêtre (popup) + statut Pennylane.
- `static/js/*` : ouverture popup + écoute de la réponse `prefill_ready`.
- **Nouveau** : extension Chrome MV3 (`manifest.json`, service worker, content
  script) — livrée séparément, installée par l'utilisateur.

## 12. Hors périmètre

- Synchronisation bidirectionnelle continue (mises à jour post-création).
- Création sans confirmation explicite de l'utilisateur.
- Gestion multi-sociétés / multi-établissements avancée.

## 13. Risques

| Risque | Impact | Mitigation |
|---|---|---|
| Endpoints internes Pennylane instables | Livraison 2 cassée | marquée expérimentale, repli livraison 1 |
| Anti-bot (418) | Blocage ponctuel | cookies critiques déjà gérés, nouvelle tentative manuelle |
| Changement de l'écran de création Pennylane | Sélecteurs extension à mettre à jour | sélecteurs par label/sémantique, centralisés |
| Double création | Doublons | pré-check `resolve_company_for_dossier` |
| Fuite de données via `prefill` | Sécurité | jeton one-shot + CORS strict + payload minimal |

## 14. Séquencement

1. **Livraison 1** (pont extension) — livrable et testable seule.
2. **Livraison 2** (création serveur-side) — après validation de la 1.
