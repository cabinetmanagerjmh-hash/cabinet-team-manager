# Pont extension Pennylane (Livraison 1) — Plan d'implémentation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Quand un dossier d'onboarding atteint 100 %, ouvrir automatiquement une sous-fenêtre dans JMH Orbit vers la page de création de dossier Pennylane, pré-remplir tous les champs via une extension Chrome, puis relier automatiquement la société créée au dossier Orbit.

**Architecture:** L'app génère un *payload* (mapping des champs) et un *jeton à usage unique* à 100 %. Le frontend ouvre une popup Pennylane avec le jeton en fragment. L'extension Chrome (MV3, content script sur app.pennylane.com) lit le jeton, récupère le payload via un endpoint CORS de l'app, remplit le formulaire (le jeton survit à la redirection de login), puis renvoie l'id société créé à l'app. Aucune dépendance à un endpoint de création Pennylane (réservé à la livraison 2).

**Tech Stack:** Flask + SQLAlchemy + Alembic, Jinja2, Bootstrap (JS inline existant), extension Chrome MV3 (JS vanilla), pytest.

**Spec:** `docs/superpowers/specs/2026-12-14-onboarding-dossier-pennylane-design.md`

## Global Constraints

- **Aucun push** : travail et commits **locaux uniquement**. Le push = déploiement prod automatique ; attendre le feu vert explicite de l'utilisateur.
- **Commits ciblés** : toujours `git add <fichiers listés>` ; jamais `git add -A` ni `git add .`. Vérifier `git diff --cached` avant chaque commit.
- `app/__init__.py` porte des **modifications préexistantes non liées** (travail Pennylane/cron antérieur, non commité). Ce lot modifie ce fichier mais **ne doit pas le committer** : laisser la modification en worktree.
- **Commande de test** : `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest -q` (suite complète ≈ 378 tests verts avant ajout).
- **CORS** : autorisé uniquement pour l'origine `https://app.pennylane.com`, **sans** credentials (auth par jeton, jamais par cookie — le cookie de session Flask est SameSite=Lax et n'est pas envoyé en cross-site).
- **Aucun secret** dans le payload ni dans les réponses préfill/confirmer (jamais `pennylane_api_token`, jamais de cookies).
- **UI en français**, style Bootstrap existant (modales `bootstrap.Modal`).
- **Latence** : budget d'une popup ~2 min ; le polling du statut s'arrête après 40 tentatives (3 s).

## File Structure

| Fichier | Rôle | Action |
|---|---|---|
| `app/integrations/pl_onboarding.py` | Mapping payload + stockage/consommation des jetons (pur, sans HTTP) | Créer |
| `app/models.py` | 4 colonnes de suivi sur `OnboardingDossier` | Modifier |
| `migrations/versions/b8c9d0e1f2a3_onboarding_pennylane_sync.py` | Migration Alembic (schéma tests + prod) | Créer |
| `app/__init__.py` | `ALTER TABLE` idempotents runtime (DB prod déjà en place) | Modifier (non commité) |
| `app/routes_onboarding.py` | Déclencheur 100 % + 5 endpoints | Modifier |
| `templates/onboarding_detail.html` | Modale « sous-fenêtre » + JS (popup, polling, confirmation manuelle) | Modifier |
| `extensions/orbit-pennylane/manifest.json` | Manifeste MV3 | Créer |
| `extensions/orbit-pennylane/field-map.js` | Matcher de champs (pur, testable en Node) | Créer |
| `extensions/orbit-pennylane/content.js` | Lecture jeton, préfill, confirmation | Créer |
| `extensions/orbit-pennylane/README.md` | Installation (Load unpacked) | Créer |
| `extensions/orbit-pennylane/tests/field-map.test.js` | Test Node du matcher | Créer |
| `tests/test_pl_onboarding.py` | Tests payload + jetons | Créer |
| `tests/test_onboarding_pennylane.py` | Tests routes (déclencheur + endpoints) | Créer |

---

### Task 1 : Schéma — colonnes de suivi Pennylane

**Files:**
- Create: `migrations/versions/b8c9d0e1f2a3_onboarding_pennylane_sync.py`
- Modify: `app/models.py:623` (après `resp_social_id = db.Column(...)`)
- Modify: `app/__init__.py:335` (après le bloc `for _col in ('chef_mission_id', ...)`)
- Test: `tests/test_onboarding_pennylane.py`

**Interfaces:**
- Consumes: rien.
- Produces (colonnes sur `OnboardingDossier`) : `pennylane_customer_id: str|None`, `pennylane_sync_statut: str|None`, `pennylane_sync_le: datetime|None`, `pennylane_payload: str|None` (JSON).

- [ ] **Step 1: Écrire le test qui échoue**

Créer `tests/test_onboarding_pennylane.py` :

```python
"""Pont Pennylane : schéma, payload, jetons, endpoints (livraison 1)."""


def test_colonnes_pennylane_presentes(flask_app):
    from sqlalchemy import inspect
    from app import db
    with flask_app.app_context():
        cols = {c['name'] for c in inspect(db.engine).get_columns('onboarding_dossiers')}
    assert {'pennylane_customer_id', 'pennylane_sync_statut',
            'pennylane_sync_le', 'pennylane_payload'} <= cols
```

- [ ] **Step 2: Lancer le test, vérifier l'échec**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_onboarding_pennylane.py::test_colonnes_pennylane_presentes -v`
Expected: FAIL (assertion, colonnes absentes).

- [ ] **Step 3: Créer la migration Alembic**

Créer `migrations/versions/b8c9d0e1f2a3_onboarding_pennylane_sync.py` :

```python
"""onboarding_dossiers : suivi de la création Pennylane (pont extension).

Revision ID: b8c9d0e1f2a3
Revises: a7b8c9d0e1f2
Create Date: 2026-12-14 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'b8c9d0e1f2a3'
down_revision = 'a7b8c9d0e1f2'
branch_labels = None
depends_on = None


_COLS = (
    ('pennylane_customer_id', sa.String(64)),
    ('pennylane_sync_statut', sa.String(20)),
    ('pennylane_sync_le', sa.DateTime()),
    ('pennylane_payload', sa.Text()),
)


def upgrade():
    cols = [c['name'] for c in sa.inspect(op.get_bind()).get_columns('onboarding_dossiers')]
    for name, type_ in _COLS:
        if name not in cols:
            op.add_column('onboarding_dossiers', sa.Column(name, type_, nullable=True))


def downgrade():
    cols = [c['name'] for c in sa.inspect(op.get_bind()).get_columns('onboarding_dossiers')]
    for name, _t in _COLS:
        if name in cols:
            op.drop_column('onboarding_dossiers', name)
```

- [ ] **Step 4: Ajouter les colonnes au modèle**

Dans `app/models.py`, après la ligne 623 `resp_social_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)` :

```python
    # Création Pennylane (pont extension — livraison 1)
    pennylane_customer_id = db.Column(db.String(64), nullable=True)
    pennylane_sync_statut = db.Column(db.String(20), nullable=True)  # propose | cree | annule | erreur
    pennylane_sync_le = db.Column(db.DateTime, nullable=True)
    pennylane_payload = db.Column(db.Text, nullable=True)            # dernier payload (JSON)
```

- [ ] **Step 5: Ajouter l'ALTER runtime idempotent**

Dans `app/__init__.py`, dans le bloc `if 'onboarding_dossiers' in tables:` (ligne 328), après la boucle `for _col in ('chef_mission_id', ...)` (ligne 335) et **avant** `if 'dossiers' in tables:` (ligne 336), insérer :

```python
                for _col, _type in (('pennylane_customer_id', 'VARCHAR(64)'),
                                    ('pennylane_sync_statut', 'VARCHAR(20)'),
                                    ('pennylane_sync_le', 'TIMESTAMP'),
                                    ('pennylane_payload', 'TEXT')):
                    if _col not in onbd_cols:
                        conn.execute(db.text(
                            f"ALTER TABLE onboarding_dossiers ADD COLUMN {_col} {_type}"))
                        app.logger.info(f"Added {_col} column to onboarding_dossiers")
```

- [ ] **Step 6: Lancer le test, vérifier le succès**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_onboarding_pennylane.py -v`
Expected: PASS.

- [ ] **Step 7: Suite complète**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest -q`
Expected: 379 passed (378 + 1).

- [ ] **Step 8: Commit local (sans `app/__init__.py`)**

```bash
git add migrations/versions/b8c9d0e1f2a3_onboarding_pennylane_sync.py app/models.py tests/test_onboarding_pennylane.py
git diff --cached --stat
git commit -m "feat(onboarding): colonnes de suivi Pennylane sur onboarding_dossiers"
```

---

### Task 2 : Payload — mapping des champs

**Files:**
- Create: `app/integrations/pl_onboarding.py`
- Test: `tests/test_pl_onboarding.py`

**Interfaces:**
- Consumes: `OnboardingDossier` (attributs `nom_dossier`, `nom_client`, `mail`, `telephone`, `etablissement`, `ec_chef_mission`, `type_dossier`, `honoraires_an`, `collab_comptable/social/juridique`), `TYPES_DOSSIER`.
- Produces :
  - `PENNYLANE_NOUVEAU_DOSSIER_URL: str`
  - `JETON_TTL_SECONDS: int`, `JETON_PREFIX: str`, `SETTING_AUTO: str`
  - `construire_payload(d) -> dict` (clés : `nom`, `raison_sociale`, `email`, `telephone`, `etablissement`, `expert_comptable`, `type_dossier`, `honoraires_an`, `collaborateurs{comptable,social,juridique}`).

- [ ] **Step 1: Écrire le test qui échoue**

Créer `tests/test_pl_onboarding.py` :

```python
"""Pont Pennylane : payload et jetons à usage unique (livraison 1)."""


def test_construire_payload_mapping():
    from app.models import OnboardingDossier
    from app.integrations.pl_onboarding import construire_payload
    d = OnboardingDossier(nom_dossier='DUPONT ET FILS', nom_client='Dupont',
                          mail='contact@dupont.fr', telephone='0601020304',
                          etablissement='Paris', ec_chef_mission='M. Martin',
                          type_dossier='creation', honoraires_an=5400.0,
                          collab_comptable='A. B', collab_social='C. D',
                          collab_juridique=None)
    p = construire_payload(d)
    assert p['nom'] == 'Dupont'
    assert p['raison_sociale'] == 'DUPONT ET FILS'
    assert p['email'] == 'contact@dupont.fr'
    assert p['telephone'] == '0601020304'
    assert p['etablissement'] == 'Paris'
    assert p['expert_comptable'] == 'M. Martin'
    assert p['type_dossier'] == 'Création'
    assert p['honoraires_an'] == 5400.0
    assert p['collaborateurs'] == {'comptable': 'A. B', 'social': 'C. D', 'juridique': None}


def test_construire_payload_valeurs_vides():
    from app.models import OnboardingDossier
    from app.integrations.pl_onboarding import construire_payload
    d = OnboardingDossier(nom_dossier='SOLO', mail='   ', type_dossier='reprise')
    p = construire_payload(d)
    assert p['nom'] == 'SOLO'      # repli : nom_dossier quand nom_client est vide
    assert p['email'] is None      # espaces -> None, jamais de chaîne vide
    assert p['type_dossier'] == 'Reprise'
```

- [ ] **Step 2: Lancer le test, vérifier l'échec**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_pl_onboarding.py -v`
Expected: FAIL (`ModuleNotFoundError` / `ImportError` — module absent).

- [ ] **Step 3: Créer le module**

Créer `app/integrations/pl_onboarding.py` :

```python
"""Pont Pennylane — payload d'onboarding et jetons à usage unique (livraison 1).

Aucun appel HTTP ici : mapping pur des champs + stockage en base (AppSetting).
Les routes (app/routes_onboarding.py) exposent ces fonctions via des endpoints.
"""
from ..onboarding_steps import TYPES_DOSSIER

PENNYLANE_NOUVEAU_DOSSIER_URL = 'https://app.pennylane.com/portfolio/crm/companies/entry'
JETON_TTL_SECONDS = 600
JETON_PREFIX = 'ONBOARDING_PL_PREFILL_'
SETTING_AUTO = 'ONBOARDING_PL_AUTO'


def _txt(v):
    """Chaîne nettoyée, ou None si vide (évite les '' dans le payload)."""
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def construire_payload(d):
    """Mappe un OnboardingDossier vers les champs du formulaire Pennylane.

    Les clés sont neutres (métier) : l'extension fait correspondre chaque clé
    à un champ du DOM (voir extensions/orbit-pennylane/field-map.js).
    """
    return {
        'nom': _txt(d.nom_client) or _txt(d.nom_dossier),
        'raison_sociale': _txt(d.nom_dossier),
        'email': _txt(d.mail),
        'telephone': _txt(d.telephone),
        'etablissement': _txt(d.etablissement),
        'expert_comptable': _txt(d.ec_chef_mission),
        'type_dossier': TYPES_DOSSIER.get(d.type_dossier) if d.type_dossier else None,
        'honoraires_an': d.honoraires_an,
        'collaborateurs': {
            'comptable': _txt(d.collab_comptable),
            'social': _txt(d.collab_social),
            'juridique': _txt(d.collab_juridique),
        },
    }
```

- [ ] **Step 4: Lancer le test, vérifier le succès**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_pl_onboarding.py -v`
Expected: 2 passed.

- [ ] **Step 5: Commit local**

```bash
git add app/integrations/pl_onboarding.py tests/test_pl_onboarding.py
git diff --cached --stat
git commit -m "feat(onboarding): payload de mapping Pennylane (construire_payload)"
```

---

### Task 3 : Jetons à usage unique

**Files:**
- Modify: `app/integrations/pl_onboarding.py`
- Test: `tests/test_pl_onboarding.py`

**Interfaces:**
- Consumes: `AppSetting`, `db`.
- Produces :
  - `creer_jeton(dossier_id: int, user_id: int, payload: dict) -> str`
  - `charger_jeton(token: str, consommer: bool = False) -> dict|None` (renvoie `{'dossier_onb_id','user_id','cree_le','payload'}`)
  - `purger_jetons_expires() -> int`

- [ ] **Step 1: Écrire les tests qui échouent**

Ajouter à `tests/test_pl_onboarding.py` :

```python
def test_jeton_aller_retour(flask_app):
    from app.integrations.pl_onboarding import creer_jeton, charger_jeton
    with flask_app.app_context():
        tok = creer_jeton(42, 7, {'nom': 'Test'})
        obj = charger_jeton(tok)
        assert obj['dossier_onb_id'] == 42
        assert obj['user_id'] == 7
        assert obj['payload'] == {'nom': 'Test'}


def test_jeton_usage_unique(flask_app):
    from app.integrations.pl_onboarding import creer_jeton, charger_jeton
    with flask_app.app_context():
        tok = creer_jeton(1, 1, {'a': 1})
        assert charger_jeton(tok, consommer=True) is not None
        assert charger_jeton(tok) is None     # déjà consommé


def test_jeton_inconnu_none(flask_app):
    from app.integrations.pl_onboarding import charger_jeton
    with flask_app.app_context():
        assert charger_jeton('inexistant') is None


def test_jeton_expire_purge(flask_app):
    import json
    from datetime import datetime, timedelta
    from app import db
    from app.models import AppSetting
    from app.integrations.pl_onboarding import (JETON_PREFIX, charger_jeton,
                                                purger_jetons_expires)
    vieux = (datetime.utcnow() - timedelta(seconds=9999)).isoformat(timespec='seconds')
    with flask_app.app_context():
        db.session.add(AppSetting(cle=JETON_PREFIX + 'vieux', type_valeur='json',
                                  service='pennylane',
                                  valeur=json.dumps({'dossier_onb_id': 1, 'user_id': 1,
                                                     'cree_le': vieux, 'payload': {}})))
        db.session.commit()
        assert charger_jeton('vieux') is None     # expiré -> purgé à la lecture
        assert AppSetting.query.filter_by(cle=JETON_PREFIX + 'vieux').first() is None
        db.session.add(AppSetting(cle=JETON_PREFIX + 'vieux2', type_valeur='json',
                                  service='pennylane',
                                  valeur=json.dumps({'dossier_onb_id': 1, 'user_id': 1,
                                                     'cree_le': vieux, 'payload': {}})))
        db.session.commit()
        assert purger_jetons_expires() >= 1
```

- [ ] **Step 2: Lancer les tests, vérifier l'échec**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_pl_onboarding.py -v`
Expected: FAIL (`ImportError: cannot import name 'creer_jeton'`).

- [ ] **Step 3: Ajouter les fonctions à `pl_onboarding.py`**

En tête de `app/integrations/pl_onboarding.py`, remplacer la ligne d'import :

```python
from ..onboarding_steps import TYPES_DOSSIER
```

par :

```python
import json
import secrets
from datetime import datetime, timedelta

from .onboarding_steps import TYPES_DOSSIER
```

Puis ajouter à la fin du fichier :

```python
def creer_jeton(dossier_id, user_id, payload):
    """Crée un jeton à usage unique lié à (dossier, user). Renvoie le jeton."""
    from .. import db
    from ..models import AppSetting
    token = secrets.token_urlsafe(24)
    obj = {
        'dossier_onb_id': int(dossier_id),
        'user_id': int(user_id),
        'cree_le': datetime.utcnow().isoformat(timespec='seconds'),
        'payload': payload,
    }
    db.session.add(AppSetting(cle=JETON_PREFIX + token, type_valeur='json',
                              service='pennylane',
                              valeur=json.dumps(obj, ensure_ascii=False)))
    db.session.commit()
    return token


def charger_jeton(token, consommer=False):
    """Renvoie le contenu du jeton s'il est valide (non expiré), sinon None.

    Purge le jeton expiré au passage ; le supprime si `consommer`."""
    from .. import db
    from ..models import AppSetting
    if not token:
        return None
    row = AppSetting.query.filter_by(cle=JETON_PREFIX + token).first()
    if row is None or not row.valeur:
        return None
    try:
        obj = json.loads(row.valeur)
        cree = datetime.fromisoformat(obj.get('cree_le'))
    except (ValueError, TypeError):
        cree = None
    if cree is None or (datetime.utcnow() - cree) > timedelta(seconds=JETON_TTL_SECONDS):
        db.session.delete(row)
        db.session.commit()
        return None
    if consommer:
        db.session.delete(row)
        db.session.commit()
    return obj


def purger_jetons_expires():
    """Supprime tous les jetons préfill expirés. Renvoie le nombre purgé."""
    from .. import db
    from ..models import AppSetting
    limite = datetime.utcnow() - timedelta(seconds=JETON_TTL_SECONDS)
    nb = 0
    for row in AppSetting.query.filter(AppSetting.cle.like(JETON_PREFIX + '%')).all():
        try:
            cree = datetime.fromisoformat(json.loads(row.valeur).get('cree_le'))
        except (ValueError, TypeError):
            cree = None
        if cree is None or cree < limite:
            db.session.delete(row)
            nb += 1
    if nb:
        db.session.commit()
    return nb
```

- [ ] **Step 4: Lancer les tests, vérifier le succès**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_pl_onboarding.py -v`
Expected: 6 passed.

- [ ] **Step 5: Commit local**

```bash
git add app/integrations/pl_onboarding.py tests/test_pl_onboarding.py
git diff --cached --stat
git commit -m "feat(onboarding): jetons prefill a usage unique (creation, TTL, purge)"
```

---

### Task 4 : Déclencheur à 100 %

**Files:**
- Modify: `app/routes_onboarding.py` (helper après `_setting` ~ligne 54 ; appel dans `onboarding_etape` ~ligne 598 ; `onboarding_detail` ~ligne 520)
- Test: `tests/test_onboarding_pennylane.py`

**Interfaces:**
- Consumes: `_setting`, `OnboardingDossier.progression()`, colonnes de Task 1, `SETTING_AUTO`.
- Produces: `_declencher_pennylane(d) -> bool` ; le rendu `onboarding_detail` reçoit `pl_statut: str`.

- [ ] **Step 1: Écrire les tests qui échouent**

Ajouter à `tests/test_onboarding_pennylane.py` :

```python
def _creer_dossier_avec_etapes(flask_app, type_dossier='creation'):
    from app import db
    from app.models import OnboardingDossier, OnboardingEtape
    from app.onboarding_steps import etapes_pour_type
    with flask_app.app_context():
        d = OnboardingDossier(nom_dossier='PL TEST', type_dossier=type_dossier)
        db.session.add(d)
        db.session.flush()
        codes = [c for c, _l, _p in etapes_pour_type(type_dossier)]
        for c in codes:
            db.session.add(OnboardingEtape(dossier_onb_id=d.id, code=c))
        db.session.commit()
        return d.id, codes


def _marquer_faites(flask_app, did, codes, admin_id=1):
    from datetime import date
    from app import db
    from app.models import OnboardingDossier
    with flask_app.app_context():
        d = db.session.get(OnboardingDossier, did)
        for c in codes:
            st = d.etape(c)
            st.date_fait = date.today()
            st.fait_par_id = admin_id
        db.session.commit()


def test_etape_finale_passe_en_propose(admin_client, flask_app):
    from app import db
    from app.models import OnboardingDossier
    did, codes = _creer_dossier_avec_etapes(flask_app)
    _marquer_faites(flask_app, did, codes[:-1])
    r = admin_client.post(f'/onboarding/{did}/etape',
                          data={'code': codes[-1], 'marquer': '1'},
                          headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r.status_code == 200
    with flask_app.app_context():
        assert db.session.get(OnboardingDossier, did).pennylane_sync_statut == 'propose'


def test_pas_de_propose_tant_qu_il_reste_une_etape(admin_client, flask_app):
    from app import db
    from app.models import OnboardingDossier
    did, codes = _creer_dossier_avec_etapes(flask_app)
    _marquer_faites(flask_app, did, codes[:-2])   # toutes sauf les 2 dernières
    admin_client.post(f'/onboarding/{did}/etape',
                      data={'code': codes[-1], 'marquer': '1'},
                      headers={'X-Requested-With': 'XMLHttpRequest'})
    with flask_app.app_context():
        # il reste codes[-2] non faite -> pas de 100 % -> pas de proposition
        assert db.session.get(OnboardingDossier, did).pennylane_sync_statut is None


def test_cree_ne_repasse_pas_en_propose(admin_client, flask_app):
    from app import db
    from app.models import OnboardingDossier
    did, codes = _creer_dossier_avec_etapes(flask_app)
    _marquer_faites(flask_app, did, codes)
    with flask_app.app_context():
        d = db.session.get(OnboardingDossier, did)
        d.pennylane_sync_statut = 'cree'
        db.session.commit()
    admin_client.post(f'/onboarding/{did}/etape',
                      data={'code': codes[0], 'marquer': '1'},
                      headers={'X-Requested-With': 'XMLHttpRequest'})
    with flask_app.app_context():
        assert db.session.get(OnboardingDossier, did).pennylane_sync_statut == 'cree'
```

- [ ] **Step 2: Lancer les tests, vérifier l'échec**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_onboarding_pennylane.py -v`
Expected: FAIL (`pennylane_sync_statut` reste `None`).

- [ ] **Step 3: Ajouter le helper de déclenchement**

Dans `app/routes_onboarding.py`, après la fonction `_setting` (ligne ~54) :

```python
def _declencher_pennylane(d):
    """Passe le dossier en 'propose' si toutes les étapes sont faites.

    Idempotent : ne touche pas un dossier déjà créé. Respecte le réglage
    ONBOARDING_PL_AUTO ('0' désactive le déclenchement).
    """
    from .integrations.pl_onboarding import SETTING_AUTO
    if _setting(SETTING_AUTO, '1') == '0':
        return False
    faites, total = d.progression()
    if total == 0 or faites < total:
        return False
    if (d.pennylane_sync_statut or '') == 'cree':
        return False
    d.pennylane_sync_statut = 'propose'
    d.pennylane_sync_le = datetime.utcnow()
    return True
```

- [ ] **Step 4: Brancher le déclencheur dans `onboarding_etape`**

Dans `onboarding_etape`, juste après le second `db.session.commit()` (celui qui suit `_executer_action`, ligne ~598), ajouter :

```python
    if s.est_fait and _declencher_pennylane(d):
        db.session.commit()
```

Puis, dans le retour JSON (`if request.headers.get('X-Requested-With') == 'XMLHttpRequest':`), remplacer la dernière ligne du dict :

```python
                        'mails': mails, 'manquants': manquants})
```

par :

```python
                        'mails': mails, 'manquants': manquants,
                        'pennylane': d.pennylane_sync_statut})
```

- [ ] **Step 5: Exposer le statut au template**

Dans `onboarding_detail`, dans l'appel `render_template('onboarding_detail.html', ...)` (ligne ~520), ajouter l'argument :

```python
                           pl_statut=d.pennylane_sync_statut or 'jamais',
```

- [ ] **Step 6: Lancer les tests, vérifier le succès**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_onboarding_pennylane.py -v`
Expected: les 3 nouveaux tests PASS.

- [ ] **Step 7: Suite complète**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest -q`
Expected: tous verts.

- [ ] **Step 8: Commit local**

```bash
git add app/routes_onboarding.py tests/test_onboarding_pennylane.py
git diff --cached --stat
git commit -m "feat(onboarding): declenchement Pennylane a 100%% des etapes"
```

---

### Task 5 : Endpoints proposer / statut / annuler

**Files:**
- Modify: `app/routes_onboarding.py` (ajouter à la fin du fichier)
- Test: `tests/test_onboarding_pennylane.py`

**Interfaces:**
- Consumes: `construire_payload`, `creer_jeton`, `PENNYLANE_NOUVEAU_DOSSIER_URL`, `_peut_editer`.
- Produces :
  - `GET /api/onboarding/<id>/pennylane/proposer` → `{ok, url, token}` (403 si non éditeur)
  - `GET /api/onboarding/<id>/pennylane/statut` → `{ok, statut, customer_id}`
  - `POST /api/onboarding/<id>/pennylane/annuler` → `{ok, statut}`

- [ ] **Step 1: Écrire les tests qui échouent**

Ajouter à `tests/test_onboarding_pennylane.py` :

```python
def test_proposer_renvoie_jeton_et_url(admin_client, flask_app):
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    r = admin_client.get(f'/api/onboarding/{did}/pennylane/proposer')
    assert r.status_code == 200
    data = r.get_json()
    assert data['ok'] is True
    assert data['token']
    assert data['url'].startswith('https://app.pennylane.com/')


def test_proposer_reserve_aux_editeurs(membre_client, flask_app):
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    r = membre_client.get(f'/api/onboarding/{did}/pennylane/proposer')
    assert r.status_code == 403


def test_annuler_pose_le_statut(admin_client, flask_app):
    from app import db
    from app.models import OnboardingDossier
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    r = admin_client.post(f'/api/onboarding/{did}/pennylane/annuler')
    assert r.status_code == 200
    with flask_app.app_context():
        assert db.session.get(OnboardingDossier, did).pennylane_sync_statut == 'annule'


def test_statut_lisible(admin_client, flask_app):
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    r = admin_client.get(f'/api/onboarding/{did}/pennylane/statut')
    assert r.get_json()['statut'] == 'jamais'
```

- [ ] **Step 2: Lancer les tests, vérifier l'échec**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_onboarding_pennylane.py -v`
Expected: FAIL (404 sur les routes absentes).

- [ ] **Step 3: Ajouter les trois routes**

À la fin de `app/routes_onboarding.py` :

```python
# ---------------------------------------------------------------------------
# Pont Pennylane (livraison 1) — pré-remplissage via extension, sans écrire
# dans Pennylane côté serveur.
# ---------------------------------------------------------------------------
@app.route('/api/onboarding/<int:dossier_id>/pennylane/proposer', methods=['GET'])
@login_required
def api_pennylane_proposer(dossier_id):
    if not _peut_editer():
        return jsonify({'ok': False, 'message': 'Réservé aux managers et admins.'}), 403
    d = db.session.get(OnboardingDossier, dossier_id)
    if d is None:
        abort(404)
    from .integrations.pl_onboarding import (construire_payload, creer_jeton,
                                             PENNYLANE_NOUVEAU_DOSSIER_URL)
    payload = construire_payload(d)
    d.pennylane_payload = json.dumps(payload, ensure_ascii=False)
    d.pennylane_sync_statut = 'propose'
    d.pennylane_sync_le = datetime.utcnow()
    db.session.commit()
    token = creer_jeton(d.id, current_user.id, payload)
    return jsonify({'ok': True, 'url': PENNYLANE_NOUVEAU_DOSSIER_URL, 'token': token})


@app.route('/api/onboarding/<int:dossier_id>/pennylane/statut', methods=['GET'])
@login_required
def api_pennylane_statut(dossier_id):
    d = db.session.get(OnboardingDossier, dossier_id)
    if d is None:
        abort(404)
    return jsonify({'ok': True, 'statut': d.pennylane_sync_statut or 'jamais',
                    'customer_id': d.pennylane_customer_id})


@app.route('/api/onboarding/<int:dossier_id>/pennylane/annuler', methods=['POST'])
@login_required
def api_pennylane_annuler(dossier_id):
    if not _peut_editer():
        return jsonify({'ok': False, 'message': 'Réservé aux managers et admins.'}), 403
    d = db.session.get(OnboardingDossier, dossier_id)
    if d is None:
        abort(404)
    if (d.pennylane_sync_statut or '') != 'cree':
        d.pennylane_sync_statut = 'annule'
        d.pennylane_sync_le = datetime.utcnow()
        db.session.commit()
    return jsonify({'ok': True, 'statut': d.pennylane_sync_statut})
```

- [ ] **Step 4: Lancer les tests, vérifier le succès**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_onboarding_pennylane.py -v`
Expected: PASS.

- [ ] **Step 5: Commit local**

```bash
git add app/routes_onboarding.py tests/test_onboarding_pennylane.py
git diff --cached --stat
git commit -m "feat(onboarding): endpoints pennylane proposer/statut/annuler"
```

---

### Task 6 : Endpoint prefill (CORS, sans session)

**Files:**
- Modify: `app/routes_onboarding.py` (ajouter à la fin du fichier)
- Test: `tests/test_onboarding_pennylane.py`

**Interfaces:**
- Consumes: `charger_jeton`, `app`, `jsonify`.
- Produces :
  - `GET /api/orbit/pennylane/prefill?token=…` → `{ok, payload, dossier_onb_id}` + en-têtes CORS ; `404` si jeton invalide.
  - `OPTIONS /api/orbit/pennylane/prefill` → `204` + en-têtes CORS.
  - `_cors_pl(reponse) -> reponse` (helper réutilisé par Task 7).

- [ ] **Step 1: Écrire les tests qui échouent**

Ajouter à `tests/test_onboarding_pennylane.py` :

```python
def test_prefill_renvoie_payload_et_cors(admin_client, flask_app):
    from app.integrations.pl_onboarding import creer_jeton
    with flask_app.app_context():
        tok = creer_jeton(3, 1, {'nom': 'ACME'})
    r = admin_client.get(f'/api/orbit/pennylane/prefill?token={tok}',
                         headers={'Origin': 'https://app.pennylane.com'})
    assert r.status_code == 200
    assert r.get_json()['payload'] == {'nom': 'ACME'}
    assert r.headers['Access-Control-Allow-Origin'] == 'https://app.pennylane.com'


def test_prefill_jeton_invalide(flask_app):
    r = flask_app.test_client().get('/api/orbit/pennylane/prefill?token=faux')
    assert r.status_code == 404


def test_prefill_options_preflight(flask_app):
    r = flask_app.test_client().options('/api/orbit/pennylane/prefill')
    assert r.status_code == 204
    assert r.headers.get('Access-Control-Allow-Origin') == 'https://app.pennylane.com'
```

- [ ] **Step 2: Lancer les tests, vérifier l'échec**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_onboarding_pennylane.py -v`
Expected: FAIL (404).

- [ ] **Step 3: Ajouter le helper CORS et la route**

À la fin de `app/routes_onboarding.py` :

```python
_ORIGINE_PL = 'https://app.pennylane.com'


def _cors_pl(reponse):
    """En-têtes CORS pour la seule origine Pennylane (auth par jeton, sans cookie)."""
    reponse.headers['Access-Control-Allow-Origin'] = _ORIGINE_PL
    reponse.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
    reponse.headers['Access-Control-Allow-Headers'] = 'Content-Type'
    reponse.headers['Vary'] = 'Origin'
    return reponse


@app.route('/api/orbit/pennylane/prefill', methods=['GET', 'OPTIONS'])
def api_pennylane_prefill():
    """Payload de pré-remplissage pour l'extension (pas de session requise)."""
    if request.method == 'OPTIONS':
        resp = app.make_response(('', 204))
        return _cors_pl(resp)
    from .integrations.pl_onboarding import charger_jeton
    obj = charger_jeton(request.args.get('token') or '')
    if obj is None:
        resp = jsonify({'ok': False, 'message': 'Jeton invalide ou expiré.'})
        resp.status_code = 404
        return _cors_pl(resp)
    resp = jsonify({'ok': True, 'payload': obj.get('payload') or {},
                    'dossier_onb_id': obj.get('dossier_onb_id')})
    return _cors_pl(resp)
```

- [ ] **Step 4: Lancer les tests, vérifier le succès**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_onboarding_pennylane.py -v`
Expected: PASS.

- [ ] **Step 5: Commit local**

```bash
git add app/routes_onboarding.py tests/test_onboarding_pennylane.py
git diff --cached --stat
git commit -m "feat(onboarding): endpoint prefill CORS pour l'extension Pennylane"
```

---

### Task 7 : Endpoint confirmer (lien + étape marquée)

**Files:**
- Modify: `app/routes_onboarding.py` (ajouter à la fin du fichier)
- Test: `tests/test_onboarding_pennylane.py`

**Interfaces:**
- Consumes: `charger_jeton`, `_cors_pl`, `_peut_editer`, `OnboardingDossier.etape`.
- Produces : `POST /api/onboarding/<id>/pennylane/confirmer` (JSON `{token?, customer_id}`) → `{ok, customer_id, statut}` ; `403` si ni jeton valide ni session éditeur ; `400` si `customer_id` vide.

- [ ] **Step 1: Écrire les tests qui échouent**

Ajouter à `tests/test_onboarding_pennylane.py` :

```python
def test_confirmer_avec_jeton_relie_et_marque(flask_app):
    from app import db
    from app.models import OnboardingDossier
    from app.integrations.pl_onboarding import creer_jeton
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    with flask_app.app_context():
        tok = creer_jeton(did, 1, {'nom': 'ACME'})
    r = flask_app.test_client().post(
        f'/api/onboarding/{did}/pennylane/confirmer',
        json={'token': tok, 'customer_id': 98765},
        headers={'Origin': 'https://app.pennylane.com'})
    assert r.status_code == 200
    with flask_app.app_context():
        d = db.session.get(OnboardingDossier, did)
        assert d.pennylane_customer_id == '98765'
        assert d.pennylane_sync_statut == 'cree'
        st = d.etape('dossier_pennylane')
        if st is not None:                      # applicable selon le type de dossier
            assert st.est_fait


def test_confirmer_via_session_editeur(admin_client, flask_app):
    from app import db
    from app.models import OnboardingDossier
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    r = admin_client.post(f'/api/onboarding/{did}/pennylane/confirmer',
                          json={'customer_id': '42'})
    assert r.status_code == 200
    with flask_app.app_context():
        assert db.session.get(OnboardingDossier, did).pennylane_customer_id == '42'


def test_confirmer_sans_auth_refuse(flask_app):
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    r = flask_app.test_client().post(f'/api/onboarding/{did}/pennylane/confirmer',
                                     json={'customer_id': '1'})
    assert r.status_code == 403


def test_confirmer_jeton_autre_dossier_refuse(flask_app):
    from app.integrations.pl_onboarding import creer_jeton
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    with flask_app.app_context():
        tok = creer_jeton(did + 999, 1, {})
    r = flask_app.test_client().post(f'/api/onboarding/{did}/pennylane/confirmer',
                                     json={'token': tok, 'customer_id': '1'})
    assert r.status_code == 403
```

- [ ] **Step 2: Lancer les tests, vérifier l'échec**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_onboarding_pennylane.py -v`
Expected: FAIL (404).

- [ ] **Step 3: Ajouter la route**

À la fin de `app/routes_onboarding.py` :

```python
@app.route('/api/onboarding/<int:dossier_id>/pennylane/confirmer',
           methods=['POST', 'OPTIONS'])
def api_pennylane_confirmer(dossier_id):
    """Relie une société Pennylane créée au dossier et marque l'étape dédiée.

    Auth : jeton à usage unique (extension, cross-site) OU session éditeur."""
    if request.method == 'OPTIONS':
        return _cors_pl(app.make_response(('', 204)))
    from .integrations.pl_onboarding import charger_jeton
    data = request.get_json(silent=True) or {}
    token = data.get('token') or request.form.get('token') or ''
    customer_id = str(data.get('customer_id') or request.form.get('customer_id') or '').strip()

    obj = charger_jeton(token) if token else None
    if obj is not None and obj.get('dossier_onb_id') != dossier_id:
        obj = None
    editeur = current_user.is_authenticated and _peut_editer()
    if obj is None and not editeur:
        resp = jsonify({'ok': False, 'message': 'Non autorisé.'})
        resp.status_code = 403
        return _cors_pl(resp)

    d = db.session.get(OnboardingDossier, dossier_id)
    if d is None:
        abort(404)
    if not customer_id:
        resp = jsonify({'ok': False, 'message': 'customer_id requis.'})
        resp.status_code = 400
        return _cors_pl(resp)

    d.pennylane_customer_id = customer_id
    d.pennylane_sync_statut = 'cree'
    d.pennylane_sync_le = datetime.utcnow()
    st = d.etape('dossier_pennylane')
    if st is not None and not st.est_fait:
        st.date_fait = date.today()
        st.fait_par_id = obj.get('user_id') if obj else (current_user.id if editeur else None)
    db.session.commit()
    if obj is not None:
        charger_jeton(token, consommer=True)     # usage unique
    resp = jsonify({'ok': True, 'customer_id': customer_id, 'statut': 'cree'})
    return _cors_pl(resp)
```

- [ ] **Step 4: Lancer les tests, vérifier le succès**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_onboarding_pennylane.py -v`
Expected: PASS.

- [ ] **Step 5: Suite complète**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest -q`
Expected: tous verts.

- [ ] **Step 6: Commit local**

```bash
git add app/routes_onboarding.py tests/test_onboarding_pennylane.py
git diff --cached --stat
git commit -m "feat(onboarding): endpoint confirmer (lie la societe Pennylane, marque l'etape)"
```

---

### Task 8 : Sous-fenêtre (modale) + JS dans `onboarding_detail`

**Files:**
- Modify: `templates/onboarding_detail.html` (modale après la ligne 514 ; script après la ligne 644)
- Test: `tests/test_onboarding_pennylane.py`

**Interfaces:**
- Consumes: `pl_statut` (Task 4), endpoints Task 5/6/7, meta `csrf-token`, `d.id`.
- Produces: modale `#modalPennylane` + logique ouvrir / poller / confirmer / plus tard.

- [ ] **Step 1: Écrire le test qui échoue**

Ajouter à `tests/test_onboarding_pennylane.py` :

```python
def test_detail_affiche_modale_pennylane(admin_client, flask_app):
    from app import db
    from app.models import OnboardingDossier
    did, _codes = _creer_dossier_avec_etapes(flask_app)
    with flask_app.app_context():
        d = db.session.get(OnboardingDossier, did)
        d.pennylane_sync_statut = 'propose'
        db.session.commit()
    html = admin_client.get(f'/onboarding/{did}').get_data(as_text=True)
    assert 'modalPennylane' in html
    assert 'data-pl-statut="propose"' in html
```

- [ ] **Step 2: Lancer le test, vérifier l'échec**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_onboarding_pennylane.py::test_detail_affiche_modale_pennylane -v`
Expected: FAIL (`modalPennylane` absent).

- [ ] **Step 3: Ajouter la modale**

Dans `templates/onboarding_detail.html`, entre le `{% endif %}` de la ligne 514 (fin de la modale destinataire) et le `{% if peut_editer %}` de la ligne 516 :

```html
{% if peut_editer %}
<!-- Sous-fenêtre : création du dossier dans Pennylane (pré-remplissage via extension) -->
<div class="modal fade" id="modalPennylane" tabindex="-1" aria-hidden="true"
     data-dossier-id="{{ d.id }}" data-pl-statut="{{ pl_statut }}">
    <div class="modal-dialog modal-dialog-centered">
        <div class="modal-content">
            <div class="modal-header">
                <h5 class="modal-title"><i class="bi bi-box-arrow-up-right me-2"></i>Créer le dossier dans Pennylane</h5>
                <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Fermer"></button>
            </div>
            <div class="modal-body">
                <p class="mb-3" style="font-size: .9rem;">
                    Toutes les étapes sont terminées. Pennylane s'ouvre dans une nouvelle fenêtre :
                    connectez-vous si besoin, puis les champs seront <strong>pré-remplis automatiquement</strong>.
                </p>
                <div id="plEtat" class="small text-tertiary mb-2"></div>
                <div class="border rounded p-3">
                    <label class="form-label" for="plCustomerId">Création manuelle — identifiant Pennylane</label>
                    <div class="input-group">
                        <input class="form-control" id="plCustomerId" placeholder="Ex. 123456">
                        <button class="btn btn-premium-outline" type="button" id="plMarquer">Marquer comme créé</button>
                    </div>
                    <small class="text-tertiary">Sans extension : créez le dossier à la main, puis collez son identifiant.</small>
                </div>
                <div id="plErreur" class="text-danger small mt-2 d-none"></div>
            </div>
            <div class="modal-footer">
                <button type="button" class="btn btn-premium-outline" id="plPlusTard">Plus tard</button>
                <button type="button" class="btn btn-premium-primary" id="plOuvrir">
                    <i class="bi bi-box-arrow-up-right"></i> Ouvrir Pennylane
                </button>
            </div>
        </div>
    </div>
</div>
{% endif %}
```

- [ ] **Step 4: Ajouter le script de la sous-fenêtre**

Dans `templates/onboarding_detail.html`, juste après le `</script>` de la ligne 644 et avant `{% endblock %}` (ligne 646) :

```html
{% if peut_editer %}
<script>
(function () {
    var el = document.getElementById('modalPennylane');
    if (!el) { return; }
    var DOSSIER_ID = el.dataset.dossierId;
    var STATUT = el.dataset.plStatut;
    var CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';
    var modal = bootstrap.Modal.getOrCreateInstance(el);
    var poll = null;

    function toast(msg, type) {
        if (window.showToast) { showToast(msg, type || 'info'); } else { console.log(msg); }
    }
    function erreur(msg) {
        var e = document.getElementById('plErreur');
        e.textContent = msg; e.classList.remove('d-none');
    }
    function etat(msg) { document.getElementById('plEtat').textContent = msg || ''; }

    function demarrerPolling() {
        if (poll) { return; }
        var n = 0;
        etat('En attente de la création dans Pennylane…');
        poll = setInterval(function () {
            n += 1;
            if (n > 40) { clearInterval(poll); poll = null; etat('Délai dépassé — utilisez « Marquer comme créé ».'); return; }
            fetch('/api/onboarding/' + DOSSIER_ID + '/pennylane/statut')
                .then(function (r) { return r.json(); })
                .then(function (res) {
                    if (res && res.ok && res.statut === 'cree') {
                        clearInterval(poll); poll = null;
                        modal.hide();
                        toast('Dossier Pennylane relié (' + res.customer_id + ').', 'success');
                        setTimeout(function () { location.reload(); }, 800);
                    }
                }).catch(function () {});
        }, 3000);
    }

    document.getElementById('plOuvrir').addEventListener('click', function () {
        var btn = this; btn.disabled = true;
        fetch('/api/onboarding/' + DOSSIER_ID + '/pennylane/proposer')
            .then(function (r) { return r.json(); })
            .then(function (res) {
                btn.disabled = false;
                if (!res || !res.ok) { erreur((res && res.message) || 'Préparation impossible.'); return; }
                var url = res.url + '#orbit-token=' + encodeURIComponent(res.token);
                window.open(url, 'orbit_pennylane', 'width=1200,height=900');
                demarrerPolling();
            }).catch(function () { btn.disabled = false; erreur('Service indisponible.'); });
    });

    document.getElementById('plMarquer').addEventListener('click', function () {
        var cid = document.getElementById('plCustomerId').value.trim();
        if (!cid) { erreur('Identifiant Pennylane requis.'); return; }
        fetch('/api/onboarding/' + DOSSIER_ID + '/pennylane/confirmer', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF },
            body: JSON.stringify({ customer_id: cid })
        }).then(function (r) { return r.json(); }).then(function (res) {
            if (!res || !res.ok) { erreur((res && res.message) || 'Erreur.'); return; }
            modal.hide();
            toast('Dossier Pennylane relié.', 'success');
            setTimeout(function () { location.reload(); }, 800);
        }).catch(function () { erreur('Service indisponible.'); });
    });

    document.getElementById('plPlusTard').addEventListener('click', function () {
        fetch('/api/onboarding/' + DOSSIER_ID + '/pennylane/annuler', {
            method: 'POST', headers: { 'X-CSRFToken': CSRF }
        }).finally(function () { modal.hide(); });
    });

    if (STATUT === 'propose') { modal.show(); }
})();
</script>
{% endif %}
```

- [ ] **Step 5: Lancer le test, vérifier le succès**

Run: `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest tests/test_onboarding_pennylane.py -v`
Expected: PASS.

- [ ] **Step 6: Vérification navigateur (Playwright, DOM)**

Lancer le serveur, puis vérifier l'ouverture automatique de la modale sur un dossier `propose` :

```bash
PYTHONIOENCODING=utf-8 USE_POSTGRES=false ORBIT_NO_SCHEDULER=1 ./venv/Scripts/python.exe run.py
```

Dans un autre terminal (adapter le chemin) :

```python
from playwright.sync_api import sync_playwright
import os
os.environ.setdefault('PYTHONPATH', r'C:\Users\Mohamed Aziz JLASSI\Desktop\aziz gestion de cabinet\cabinet_team_manager')
from app import app
from itsdangerous import URLSafeTimedSerializer
ser = URLSafeTimedSerializer(app.secret_key, salt='cookie-session')
cookie = ser.dumps({'_user_id': '1', '_fresh': True})

with sync_playwright() as p:
    b = p.chromium.launch(channel='chrome', headless=True)
    ctx = b.new_context()
    ctx.add_cookies([{'name': 'session', 'value': cookie,
                      'domain': '127.0.0.1', 'path': '/'}])
    pg = ctx.new_page()
    pg.goto('http://127.0.0.1:5000/onboarding/<ID_PROPOSE>')
    pg.wait_for_timeout(800)
    assert pg.eval_on_selector('#modalPennylane', 'e => e.classList.contains("show")')
    pg.click('#plOuvrir')   # ouvre la popup (fermée en headless) + démarre le polling
    pg.wait_for_timeout(500)
    b.close()
```

Expected : la modale est `show` à l'ouverture ; aucun message d'erreur serveur dans le terminal.

- [ ] **Step 7: Commit local**

```bash
git add templates/onboarding_detail.html tests/test_onboarding_pennylane.py
git diff --cached --stat
git commit -m "feat(onboarding): sous-fenetre Pennylane (modale + JS popup/poll/confirmation)"
```

---

### Task 9 : Extension — matcher de champs (testable en Node)

**Files:**
- Create: `extensions/orbit-pennylane/field-map.js`
- Create: `extensions/orbit-pennylane/tests/field-map.test.js`

**Interfaces:**
- Consumes: le payload de Task 2 (mêmes clés).
- Produces : `matchField(haystack: str) -> str|null` ; `valeurPour(payload, cle) -> str|null` ; `MATCHERS: object`.

- [ ] **Step 1: Écrire le test qui échoue**

Créer `extensions/orbit-pennylane/tests/field-map.test.js` :

```js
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
```

- [ ] **Step 2: Lancer le test, vérifier l'échec**

Run: `node extensions/orbit-pennylane/tests/field-map.test.js`
Expected: FAIL (`Cannot find module '../field-map.js'`).

- [ ] **Step 3: Créer le module**

Créer `extensions/orbit-pennylane/field-map.js` :

```js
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
        nom: [/^nom$/i, /nom\s*commercial/i, /nom\s*du\s*client/i],
        email: [/e-?mail/i, /courriel/i],
        telephone: [/t[eé]l[eé]phone/i, /\bt[eé]l\b/i],
        etablissement: [/[eé]tablissement/i],
        expert_comptable: [/expert[-\s]*comptable/i, /chef\s*de\s*mission/i],
        type_dossier: [/forme\s*juridique/i, /type\s*(de\s*)?dossier/i],
        honoraires_an: [/honoraires/i]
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
            return payload.collaborateurs ? (payload.collaborateurs[sub] || null) : null;
        }
        var v = payload[cle];
        if (v === undefined || v === null || v === '') { return null; }
        return typeof v === 'number' ? String(v) : v;
    }

    return { MATCHERS: MATCHERS, matchField: matchField, valeurPour: valeurPour };
});
```

- [ ] **Step 4: Lancer le test, vérifier le succès**

Run: `node extensions/orbit-pennylane/tests/field-map.test.js`
Expected: `field-map: OK`.

- [ ] **Step 5: Commit local**

```bash
git add extensions/orbit-pennylane/field-map.js extensions/orbit-pennylane/tests/field-map.test.js
git diff --cached --stat
git commit -m "feat(extension): matcher de champs Pennylane (field-map + test Node)"
```

---

### Task 10 : Extension — manifeste, content script, README

**Files:**
- Create: `extensions/orbit-pennylane/manifest.json`
- Create: `extensions/orbit-pennylane/content.js`
- Create: `extensions/orbit-pennylane/README.md`

**Interfaces:**
- Consumes: `field-map.js` (Task 9), endpoints prefill/confirmer (Task 6/7).
- Produces : extension chargeable « Load unpacked ».

- [ ] **Step 1: Créer le manifeste**

Créer `extensions/orbit-pennylane/manifest.json` :

```json
{
  "manifest_version": 3,
  "name": "Orbit — pré-remplissage Pennylane",
  "version": "1.0.0",
  "description": "Pré-remplit le formulaire de création de dossier Pennylane depuis JMH Orbit.",
  "permissions": ["storage"],
  "host_permissions": [
    "https://app.pennylane.com/*",
    "http://127.0.0.1:5000/*",
    "http://localhost:5000/*"
  ],
  "content_scripts": [
    {
      "matches": ["https://app.pennylane.com/*"],
      "js": ["field-map.js", "content.js"],
      "run_at": "document_idle"
    }
  ]
}
```

> **Note déploiement** : ajouter l'origine de **prod** (URL Render, ex.
> `https://cabinet-team-manager.onrender.com/*`) à `host_permissions`, sinon le
> `fetch` vers l'app sera bloqué. Le script `content.js` doit alors recevoir la
> même origine dans `APPS` (Step 2).

- [ ] **Step 2: Créer le content script**

Créer `extensions/orbit-pennylane/content.js` :

```js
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
```

- [ ] **Step 3: Créer le README d'installation**

Créer `extensions/orbit-pennylane/README.md` :

```markdown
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

## Production

Ajouter l'origine de l'app déployée (URL Render) dans `manifest.json`
(`host_permissions`) et dans `APPS` (`content.js`).
```

- [ ] **Step 4: Vérifier le manifeste et le script (syntaxe)**

```bash
node -e "JSON.parse(require('fs').readFileSync('extensions/orbit-pennylane/manifest.json','utf8')); console.log('manifest OK')"
node --check extensions/orbit-pennylane/content.js && echo "content.js OK"
node extensions/orbit-pennylane/tests/field-map.test.js
```
Expected : `manifest OK`, `content.js OK`, `field-map: OK`.

- [ ] **Step 5: Vérification manuelle (utilisateur)**

1. Charger l'extension non empaquetée (voir README).
2. Ouvrir un dossier `propose`, cliquer **Ouvrir Pennylane**.
3. Vérifier que le formulaire de création se remplit (après login si besoin),
   puis que le dossier Orbit passe en `cree` (`customer_id` affiché).

- [ ] **Step 6: Commit local**

```bash
git add extensions/orbit-pennylane/manifest.json extensions/orbit-pennylane/content.js extensions/orbit-pennylane/README.md
git diff --cached --stat
git commit -m "feat(extension): manifeste MV3, content script de prefill et README"
```

---

## Vérification finale

- [ ] Suite Python complète verte : `PYTHONIOENCODING=utf-8 ORBIT_NO_SCHEDULER=1 ORBIT_SKIP_DB_INIT=1 ./venv/Scripts/python.exe -m pytest -q`
- [ ] Test Node : `node extensions/orbit-pennylane/tests/field-map.test.js`
- [ ] `git status` : seuls les fichiers de ce lot sont modifiés/ajoutés (hors `app/__init__.py` volontairement laissé en worktree).
- [ ] Parcours manuel de la sous-fenêtre (Task 8 / Task 10).
- [ ] **Ne pas pousser** sans validation explicite de l'utilisateur.

## Auto-revue du plan

- **Couverture de la spec** : §3 livraison 1 → Tasks 2,6,7,9,10 ; §4 déclencheur →
  Task 4 ; §5 colonnes → Task 1 ; §6 endpoints → Tasks 5,6,7 ; §7 mapping → Task 2
  (clés) + Task 9 (DOM) ; §8 sécurité → jetons Task 3 + CORS sans credentials
  Tasks 6,7 ; §9 erreurs → « Plus tard »/annuler Task 5+8, doublon géré par la
  livraison 2 (hors périmètre ici) ; §10 tests → Tasks 1-9.
- **Livraison 2** (création serveur-side) : **hors de ce plan**, conformément au
  séquencement validé.
- **Pas de placeholder** : seuls les **libellés DOM Pennylane** restent à affiner
  à l'usage ; `field-map.js` fournit déjà un jeu de regex concret et testé, à
  compléter si un champ n'est pas reconnu (procédure : ouvrir la page de
  création, inspecter le label, ajouter une regex).
- **Cohérence des types** : `construire_payload` → clés `nom`, `raison_sociale`,
  `email`, `telephone`, `etablissement`, `expert_comptable`, `type_dossier`,
  `honoraires_an`, `collaborateurs.{comptable,social,juridique}` ; identiques
  dans `field-map.js` (`valeurPour` gère `collaborateurs.<x>`). Statuts
  `propose | cree | annule` homogènes entre modèle, routes et extension.
