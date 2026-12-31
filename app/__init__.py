from flask import Flask, render_template, request
from flask_login import current_user
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
import os
import secrets
import logging
import sys as _sys
import threading as _threading
from logging.handlers import SMTPHandler
from datetime import date as _date, datetime as _datetime
from dotenv import load_dotenv

# Charge le .env local AVANT toute lecture de configuration. Sans ceci, le
# développement local ignorait silencieusement SECRET_KEY / BOOTSTRAP_* /
# DATABASE_URL (seules les variables plateforme étaient vues en prod).
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '.env'))

app = Flask(
    __name__,
    template_folder=os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'templates'),
    static_folder=os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'static')
)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'dev-secret-key-change-in-production')

# PID du process qui importe l'application. Sert à détecter un fork après
# import (gunicorn --preload), qui prive le worker de tous les threads du
# parent — APScheduler en tête. Exposé par /health.
_ORBIT_PID_DEMARRAGE = os.getpid()

# === Alertes erreurs 500 par email (SMTPHandler) ============================
# Envoie un email aux admins quand une erreur 500 survient en production.
# Nécessite MAIL_SERVER, MAIL_PORT, MAIL_USERNAME, MAIL_PASSWORD configurés.
# Désactivé en debug / si MAIL_SERVER absent.
if not app.debug and os.environ.get('MAIL_SERVER'):
    try:
        mail_handler = SMTPHandler(
            mailhost=(os.environ.get('MAIL_SERVER', 'localhost'),
                      int(os.environ.get('MAIL_PORT', 587))),
            fromaddr=os.environ.get('MAIL_DEFAULT_SENDER', 'no-reply@cabinet-jmh.local'),
            toaddrs=[e.strip() for e in os.environ.get('ADMIN_EMAILS', '').split(',') if e.strip()],
            subject='Erreur 500 — Cabinet JMH',
            credentials=(os.environ.get('MAIL_USERNAME'), os.environ.get('MAIL_PASSWORD'))
            if os.environ.get('MAIL_USERNAME') else None,
        )
        mail_handler.setLevel(logging.ERROR)
        mail_handler.setFormatter(logging.Formatter(
            '''Type: %(levelname)s
Location: %(pathname)s:%(lineno)d
Module: %(module)s
Function: %(funcName)s
Message:
%(message)s'''
        ))
        app.logger.addHandler(mail_handler)
        app.logger.info("[ALERTES] SMTPHandler actif — erreurs 500 notifiées à ADMIN_EMAILS")
    except Exception as e:
        app.logger.warning(f"[ALERTES] SMTPHandler non configuré : {e}")

# Service worker : servi sans cache HTTP, enregistre a la racine (scope = toute l'app).
# Sans ceci, Chrome garde l'ancien sw.js (max-age statique) et les correctifs HTML ne
# parviennent jamais aux clients PWA.
@app.route('/sw.js')
@app.route('/static/sw.js')
def _service_worker():
    from flask import send_from_directory
    resp = send_from_directory(app.static_folder, 'sw.js', mimetype='application/javascript')
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return resp

# Pages HTML : jamais de cache navigateur (les correctifs UI doivent arriver immediatement).
# Fichiers statiques versionnes (?v=<mtime>) : cache longue duree, TOUS types —
# images comprises. Sans ?v= : pas de cache long (fichier potentiellement mutable
# sous une URL stable, on ne veut pas figer une ancienne version un an).
# La version est desormais produite par asset() (date de modification du fichier)
# et NON plus par des ?v=N ecrits a la main dans les gabarits.
@app.after_request
def _cache_policy(resp):
    if resp.mimetype == 'text/html':
        resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        resp.headers['Pragma'] = 'no-cache'
    elif (request.path.startswith('/static/')
          and request.path.endswith('/sw.js') is False
          and request.args.get('v')):
        resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    return resp

basedir = os.path.abspath(os.path.dirname(__file__))
# --- Lecture + normalisation ROBUSTE de DATABASE_URL ------------------------------
# Tolere les erreurs de copier-coller classiques : espaces, guillemets, backticks,
# prefixe "psql ", prefixe "DATABASE_URL=" collE dans le champ valeur, et les
# options non supportees par psycopg2 (ex: channel_binding=require, present par
# defaut dans les chaines de connexion Neon).
def _orbit_clean_db_url(_v):
    _v = (_v or '').strip()
    for _ in range(4):
        _v = _v.strip()
        _low = _v.lower()
        if _low.startswith('database_url='):
            _v = _v.split('=', 1)[1].strip()
            continue
        if _low.startswith('psql '):
            _v = _v[5:].strip()
            continue
        if _low.startswith('psql\t'):
            _v = _v[5:].strip()
            continue
        if len(_v) > 1 and _v[0] in ('"', "'", '`') and _v[-1] == _v[0]:
            _v = _v[1:-1].strip()
            continue
        break
    if _v.startswith('postgres://'):
        _v = _v.replace('postgres://', 'postgresql://', 1)
    for _bad in ('&channel_binding=require', '?channel_binding=require',
                 'channel_binding=require&', 'channel_binding=require'):
        _v = _v.replace(_bad, '')
    _v = _v.replace('?&', '?').replace('&&', '&').rstrip('?&')
    return _v


database_url = _orbit_clean_db_url(os.environ.get('DATABASE_URL'))
use_postgres = bool(database_url.startswith('postgresql://'))
if use_postgres and 'sslmode' not in database_url:
    database_url += ('&' if '?' in database_url else '?') + 'sslmode=require'

# Trace sur une ligne, sans jamais exposer identifiants ni mot de passe.
_orbit_scheme = database_url.split('://', 1)[0].lower() if '://' in database_url else 'none'
if _orbit_scheme not in ('postgresql', 'postgres'):
    _orbit_scheme = 'none' if not database_url else 'other'
app.logger.info("[DB] DATABASE_URL set=%s scheme=%s use_postgres=%s",
                bool(database_url), _orbit_scheme, use_postgres)

# For Render free tier, use a writable SQLite path by default
# PostgreSQL can be enabled later by setting USE_POSTGRES=true
# ORBIT_SQLITE_PATH : override pour les tests (base SQLite jetable hors repo).
db_path = os.environ.get('ORBIT_SQLITE_PATH') or os.path.join(basedir, '..', 'data', 'app.db')
os.makedirs(os.path.dirname(db_path), exist_ok=True)
if os.environ.get('USE_POSTGRES', 'false').lower() == 'true' and database_url:
    app.config['SQLALCHEMY_DATABASE_URI'] = database_url
else:
    app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{db_path}'
    if use_postgres:
        app.logger.info(f"Using SQLite instead of PostgreSQL. Set USE_POSTGRES=true to enable PostgreSQL.")

# --- Garde-fou base de donnees : alerte visible si PostgreSQL est ignore en production ---
# Objectif : ne plus jamais perdre de donnees en silence (SQLite ephemere sur Render/Railway).
_orbit_pg_active = bool(use_postgres and os.environ.get('USE_POSTGRES', 'false').lower() == 'true')
_orbit_on_render = bool(os.environ.get('RENDER') or os.environ.get('RENDER_EXTERNAL_URL'))
orbit_db_warning = None
if use_postgres and not _orbit_pg_active:
    orbit_db_warning = ("Une base PostgreSQL est configuree via DATABASE_URL mais elle est IGNOREE "
                        "car USE_POSTGRES n'est pas exactement 'true'. L'application tourne sur une "
                        "base SQLite ephemere : les donnees disparaissent a chaque deploiement. "
                        "Corrigez USE_POSTGRES=true dans Render > Environment.")
elif _orbit_on_render and not database_url:
    orbit_db_warning = ("DATABASE_URL n'est PAS definie sur Render : l'application tourne sur une "
                        "base SQLite ephemere, donc dossiers, taches et membres sont perdus a chaque "
                        "deploiement. Ajoutez DATABASE_URL = votre chaine de connexion Neon "
                        "(postgresql://...?sslmode=require) dans Render > Environment, puis relancez "
                        "un deploiement.")
elif _orbit_on_render and not _orbit_pg_active:
    orbit_db_warning = ("DATABASE_URL est definie mais son format n'est pas reconnu : elle doit "
                        "commencer par postgresql:// . Verifiez la valeur dans Render > Environment "
                        "(sans guillemets, sans espace avant, sans prefixe 'psql' ni 'DATABASE_URL='), "
                        "puis relancez un deploiement.")
if orbit_db_warning:
    app.logger.error("[DB GUARD] %s", orbit_db_warning)

app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
# pool_pre_ping : verifie la connexion au checkout (remplace le SELECT 1 execute a chaque requete).
# pool_recycle : renouvelle les connexions avant qu'elles ne soient coupees (SSL Neon/Render).
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {'pool_pre_ping': True, 'pool_recycle': 280}
app.config['UPLOAD_FOLDER'] = os.path.join(basedir, '..', 'static', 'uploads')
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024

db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message = 'Veuillez vous connecter.'

# --- Flask-Migrate : gestion versionnee du schema (voir scripts/release_migrate.py) ---
from flask_migrate import Migrate  # noqa: E402
migrate = Migrate(app, db, compare_type=True)

os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

# Le schema est gere par Flask-Migrate (voir migrations/ et
# scripts/release_migrate.py execute au demarrage) : les migrations ad hoc
# (migrate_schema.py, ALTER suggestions_taches) ont ete retirees — la baseline
# 9be1d41da284 cree le schema complet depuis les models.
_SKIP_DB_INIT = os.environ.get('ORBIT_SKIP_DB_INIT', '').lower() in ('1', 'true')
if _SKIP_DB_INIT:
    app.logger.info("[DB] ORBIT_SKIP_DB_INIT actif : create_all saute (outilage migrations)")

from app import routes  # noqa: F401
from app import social_routes  # noqa: F401  (pole social : suivi DSN & écritures de paie)
from app import routes_onboarding  # noqa: F401  (suivi nouveaux dossiers / dossiers partis)
from app import routes_annuaire  # noqa: F401  (contacts hors cabinet : clients, notaires…)
from app import routes_agenda  # noqa: F401  (agenda personnel par compte : tâches + rappels)
from app import routes_suivi_temps  # noqa: F401  (suivi de temps : chrono + page Suivi de temps)
from app import routes_widgets  # noqa: F401  (fenêtres ancrables : chrono + tâches du jour)
from app import routes_cron  # noqa: F401  (ping externe GitHub Actions : session Pennylane + synchros)
from app.models import User, AppSetting, SuggestionTache, Equipe, Notification  # noqa: F401

# ===== CSRF global : tous les POST authentifiés exigent un token. =====
# Les pages auth autonomes (login 3D / register / team_select) sont exemptées :
# elles gèrent leur propre flux de soumission. Les tokens circulent via
# meta csrf-token + injection JS (orbit-base.js) dans les <form> et les fetch/XHR.
from flask_wtf import CSRFProtect
from flask_wtf.csrf import generate_csrf
csrf = CSRFProtect(app)
app.jinja_env.globals['csrf_token'] = generate_csrf
for _ep in ('login', 'register', 'team_select', 'cron_pennylane', 'api_pennylane_confirmer'):
    _view = app.view_functions.get(_ep)
    if _view is not None:
        csrf.exempt(_view)

with app.app_context():
    if not _SKIP_DB_INIT:
        try:
            db.create_all()
        except Exception as e:
            app.logger.warning(f"db.create_all failed: {e}")
        # One-shot : supprime les lignes du cache Pennylane en base (abandonné
        # au profit du cache mémoire) — no-op dès le premier démarrage.
        try:
            from app.integrations.pennylane import purger_caches_pennylane_obsoletes
            purger_caches_pennylane_obsoletes()
        except Exception as e:
            app.logger.warning(f"Purge cache Pennylane au démarrage: {e}")

    # Bootstrap admin de secours : si AUCUN utilisateur dans la base (ex: base
    # Render expirée/recréée), on crée automatiquement un compte admin pour
    # permettre le login et la recréation des équipes/dossiers.
    def _print_safe(msg):
        # Un emoji dans un print() plante le demarrage si la console est
        # cp1252 (Windows) : on degrade au lieu de lever.
        try:
            print(msg)
        except UnicodeEncodeError:
            print(msg.encode('ascii', 'replace').decode('ascii'))

    try:
        if not _SKIP_DB_INIT and db.session.query(User).count() == 0:
            admin = User(
                email='admin@cabinet-jmh.com',
                nom='JMH', prenom='Admin',
                role='admin', actif=True,
            )
            _bootstrap_pwd = (os.environ.get('BOOTSTRAP_ADMIN_PASSWORD') or '').strip()
            _pwd_generee = False
            if not _bootstrap_pwd:
                # Pas de mot de passe en dur dans le repo : generation aleatoire
                # (a noter une seule fois) si la variable d'environnement est absente.
                _bootstrap_pwd = secrets.token_urlsafe(14)
                _pwd_generee = True
            admin.set_password(_bootstrap_pwd)
            db.session.add(admin)
            db.session.commit()
            if _pwd_generee:
                _print_safe("Base vide -> admin de secours créé : admin@cabinet-jmh.com")
                _print_safe(f"   Mot de passe GÉNÉRÉ (à enregistrer tout de suite) : {_bootstrap_pwd}")
            else:
                _print_safe("Base vide -> admin de secours créé : admin@cabinet-jmh.com (mot de passe = variable BOOTSTRAP_ADMIN_PASSWORD)")
            app.logger.info("Bootstrap admin créé (base vide)")
    except Exception as e:
        try:
            db.session.rollback()
        except Exception:
            pass
        app.logger.warning(f"Bootstrap admin failed: {e}")

    # 🔑 Reset one-time du mot de passe admin de secours (incidents DB) :
    # s'exécute UNE seule fois (marqueur stocké en base), puis jamais plus.
    try:
        _reset_done = True if _SKIP_DB_INIT else AppSetting.query.filter_by(
            cle='_pwd_reset_2026_09_incident').first()
        if not _reset_done:
            _reset_pwd = (os.environ.get('ADMIN_RESET_PASSWORD') or '').strip()
            if _reset_pwd:
                _admin = User.query.filter_by(email='admin@cabinet-jmh.com').first()
                if _admin is None:
                    _admin = User(email='admin@cabinet-jmh.com', nom='JMH',
                                  prenom='Admin', role='admin', actif=True)
                    db.session.add(_admin)
                _admin.set_password(_reset_pwd)
                _admin.role = 'admin'
                _admin.actif = True
                db.session.add(AppSetting(cle='_pwd_reset_2026_09_incident',
                                          valeur='done', service='general'))
                db.session.commit()
                _print_safe("Reset one-time admin appliqué : admin@cabinet-jmh.com (mot de passe = variable ADMIN_RESET_PASSWORD)")
            else:
                _print_safe("Reset one-time admin ignoré : définir ADMIN_RESET_PASSWORD pour l'activer (aucun mot de passe en dur)")
    except Exception as e:
        try:
            db.session.rollback()
        except Exception:
            pass
        app.logger.warning(f"Reset one-time admin failed: {e}")

    # Migrate team email column if missing (Cloudflare Email Routing only)
    try:
        inspector = db.inspect(db.engine)
        if 'equipes' in inspector.get_table_names():
            equipes_cols = [col['name'] for col in inspector.get_columns('equipes')]
            with db.engine.begin() as conn:
                if 'equipe_email' not in equipes_cols:
                    conn.execute(db.text("ALTER TABLE equipes ADD COLUMN equipe_email VARCHAR(200)"))
                    app.logger.info("Added equipe_email column")
    except Exception as e:
        app.logger.warning(f"Migration error (equipes mailbox): {e}")

    # Suivi nouveaux dossiers : colonne « fait sans date » (X du modèle Excel)
    try:
        inspector = db.inspect(db.engine)
        if 'onboarding_etapes' in inspector.get_table_names():
            onb_cols = [c['name'] for c in inspector.get_columns('onboarding_etapes')]
            with db.engine.begin() as conn:
                if 'sans_date' not in onb_cols:
                    conn.execute(db.text("ALTER TABLE onboarding_etapes ADD COLUMN sans_date BOOLEAN DEFAULT FALSE"))
                    app.logger.info("Added sans_date column to onboarding_etapes")
    except Exception as e:
        app.logger.warning(f"Migration error (onboarding_etapes.sans_date): {e}")

    # Suivi nouveaux dossiers : responsables par dossier + actions mail configurables
    try:
        inspector = db.inspect(db.engine)
        tables = inspector.get_table_names()
        if 'onboarding_dossiers' in tables:
            onbd_cols = [c['name'] for c in inspector.get_columns('onboarding_dossiers')]
            with db.engine.begin() as conn:
                for _col in ('chef_mission_id', 'expert_comptable_id',
                             'resp_juridique_id', 'resp_social_id'):
                    if _col not in onbd_cols:
                        conn.execute(db.text(f"ALTER TABLE onboarding_dossiers ADD COLUMN {_col} INTEGER"))
                        app.logger.info(f"Added {_col} column to onboarding_dossiers")
                for _col, _type in (('pennylane_customer_id', 'VARCHAR(64)'),
                                    ('pennylane_sync_statut', 'VARCHAR(20)'),
                                    ('pennylane_sync_le', 'TIMESTAMP'),
                                    ('pennylane_payload', 'TEXT')):
                    if _col not in onbd_cols:
                        conn.execute(db.text(
                            f"ALTER TABLE onboarding_dossiers ADD COLUMN {_col} {_type}"))
                        app.logger.info(f"Added {_col} column to onboarding_dossiers")
        if 'dossiers' in tables:
            dossiers_cols = [c['name'] for c in inspector.get_columns('dossiers')]
            with db.engine.begin() as conn:
                if 'charge_juridique_id' not in dossiers_cols:
                    conn.execute(db.text("ALTER TABLE dossiers ADD COLUMN charge_juridique_id INTEGER"))
                    app.logger.info("Added charge_juridique_id column to dossiers")
    except Exception as e:
        app.logger.warning(f"Migration error (responsables/actions onboarding): {e}")

    # Actions mail par défaut du suivi nouveaux dossiers (idempotent)
    try:
        from app.routes_onboarding import _seed_actions_defaut
        _seed_actions_defaut()
    except Exception as e:
        app.logger.warning(f"Seed actions onboarding: {e}")

    # Annuaire : catégorie « Client » par défaut (idempotent)
    try:
        from app.models import AnnuaireCategorie
        if AnnuaireCategorie.query.filter_by(nom='Client').first() is None:
            db.session.add(AnnuaireCategorie(nom='Client', ordre=0))
            db.session.commit()
    except Exception as e:
        try:
            db.session.rollback()
        except Exception:
            pass
        app.logger.warning(f"Seed annuaire: {e}")

    # Ensure dossiers table has regime_fiscale and has_cfe columns
    try:
        inspector = db.inspect(db.engine)
        if 'dossiers' in inspector.get_table_names():
            dossiers_cols = [c['name'] for c in inspector.get_columns('dossiers')]
            with db.engine.begin() as conn:
                if 'regime_fiscale' not in dossiers_cols:
                    conn.execute(db.text("ALTER TABLE dossiers ADD COLUMN regime_fiscale VARCHAR(10)"))
                    app.logger.info("Added regime_fiscale column to dossiers")
                if 'has_cfe' not in dossiers_cols:
                    conn.execute(db.text("ALTER TABLE dossiers ADD COLUMN has_cfe BOOLEAN DEFAULT FALSE"))
                    app.logger.info("Added has_cfe column to dossiers")
                if 'date_acompte_1' not in dossiers_cols:
                    conn.execute(db.text("ALTER TABLE dossiers ADD COLUMN date_acompte_1 DATE"))
                    app.logger.info("Added date_acompte_1 column to dossiers")
                if 'date_acompte_2' not in dossiers_cols:
                    conn.execute(db.text("ALTER TABLE dossiers ADD COLUMN date_acompte_2 DATE"))
                    app.logger.info("Added date_acompte_2 column to dossiers")
                if 'pennylane_customer_id' not in dossiers_cols:
                    conn.execute(db.text("ALTER TABLE dossiers ADD COLUMN pennylane_customer_id VARCHAR(64)"))
                    app.logger.info("Added pennylane_customer_id column to dossiers")
                # Checklist : mode synchro Pennylane (True = état imposé par la synchro)
                cl_cols = [c['name'] for c in inspector.get_columns('checklist_entries')] \
                    if 'checklist_entries' in inspector.get_table_names() else []
                if cl_cols and 'pl_mode' not in cl_cols:
                    conn.execute(db.text("ALTER TABLE checklist_entries ADD COLUMN pl_mode BOOLEAN DEFAULT FALSE"))
                    app.logger.info("Added pl_mode column to checklist_entries")
                if cl_cols and 'source' not in cl_cols:
                    conn.execute(db.text("ALTER TABLE checklist_entries ADD COLUMN source VARCHAR(20)"))
                    app.logger.info("Added source column to checklist_entries")
                # Seed de reliage Pennylane (idempotent) : matching nom/SIRET auto a
                # deja echoue pour Pro Store (nom client PL different) — on force le lien.
                try:
                    if 'pennylane_customer_id' in dossiers_cols:
                        conn.execute(db.text(
                            "UPDATE dossiers SET pennylane_customer_id = '23281030' "
                            "WHERE (pennylane_customer_id IS NULL OR pennylane_customer_id = '') "
                            "AND LOWER(REPLACE(intitule, ' ', '')) LIKE '%prostore%'"))
                        app.logger.info("Pennylane seed: dossiers 'Pro Store' relies a company 23281030")
                except Exception as _seed_e:
                    app.logger.warning(f"Pennylane seed Pro Store: {_seed_e}")
                if 'pennylane_api_token' not in dossiers_cols:
                    conn.execute(db.text("ALTER TABLE dossiers ADD COLUMN pennylane_api_token VARCHAR(256)"))
                if 'forme_juridique' not in dossiers_cols:
                    conn.execute(db.text("ALTER TABLE dossiers ADD COLUMN forme_juridique VARCHAR(20)"))
                if 'secteur_activite' not in dossiers_cols:
                    conn.execute(db.text("ALTER TABLE dossiers ADD COLUMN secteur_activite VARCHAR(60)"))
                if 'honoraires_mensuel' not in dossiers_cols:
                    conn.execute(db.text("ALTER TABLE dossiers ADD COLUMN honoraires_mensuel FLOAT"))
                    app.logger.info("Added pennylane_api_token column to dossiers")
                if 'siren' not in dossiers_cols:
                    conn.execute(db.text("ALTER TABLE dossiers ADD COLUMN siren VARCHAR(9)"))
                    app.logger.info("Added siren column to dossiers")
                if 'collaborateur_social_id' not in dossiers_cols:
                    conn.execute(db.text("ALTER TABLE dossiers ADD COLUMN collaborateur_social_id INTEGER REFERENCES users(id)"))
                    app.logger.info("Added collaborateur_social_id column to dossiers")
                # Colonnes d'enrichissement SIREN (idempotent)
                _enrich_cols = {
                    'tva_intra': 'VARCHAR(20)',
                    'naf_code': 'VARCHAR(10)',
                    'effectif_label': 'VARCHAR(40)',
                    'categorie_entreprise': 'VARCHAR(5)',
                    'date_creation_entreprise': 'DATE',
                    'dirigeant': 'VARCHAR(200)',
                    'adresse_siege': 'VARCHAR(250)',
                    'etat_administratif': 'VARCHAR(5)',
                    'enrichi_le': 'TIMESTAMP',
                }
                for _col, _type in _enrich_cols.items():
                    if _col not in dossiers_cols:
                        try:
                            conn.execute(db.text(f"ALTER TABLE dossiers ADD COLUMN {_col} {_type}"))
                            app.logger.info(f"Added {_col} column to dossiers")
                        except Exception as _e:
                            app.logger.warning(f"Migration {_col}: {_e}")
                # Table pennylane_items : suivi documents/transactions + statut traitement
                if db.engine.dialect.name == 'postgresql':
                    pl_tables = [r[0] for r in conn.execute(db.text("SELECT tablename FROM pg_tables WHERE schemaname='public'")).fetchall()]
                else:
                    pl_tables = inspector.get_table_names()
                if 'pennylane_items' not in pl_tables:
                    _sql_pl = ("CREATE TABLE pennylane_items (id SERIAL PRIMARY KEY, dossier_id INTEGER NOT NULL "
                               "REFERENCES dossiers(id) ON DELETE CASCADE, item_type VARCHAR(30) NOT NULL, "
                               "item_id VARCHAR(64) NOT NULL, reference VARCHAR(120), montant FLOAT, "
                               "date_item VARCHAR(30), vu_premiere_fois TIMESTAMP WITHOUT TIME ZONE DEFAULT NOW(), "
                               "statut VARCHAR(20) DEFAULT 'a_traiter', statut_par_id INTEGER, "
                               "statut_date TIMESTAMP WITHOUT TIME ZONE)")
                    conn.execute(db.text(_sql_pl))
                    conn.execute(db.text("CREATE UNIQUE INDEX uq_pl_item ON pennylane_items (dossier_id, item_type, item_id)"))
                    conn.execute(db.text("CREATE INDEX ix_pl_items_dossier ON pennylane_items (dossier_id)"))
                    app.logger.info("Created table pennylane_items")
                # Ajouter api_statut si absent
                try:
                    if db.engine.dialect.name == 'postgresql':
                        pl_cols = [c[0] for c in conn.execute(db.text(
                            "SELECT column_name FROM information_schema.columns WHERE table_name='pennylane_items'"
                        )).fetchall()]
                        if 'api_statut' not in pl_cols:
                            conn.execute(db.text("ALTER TABLE pennylane_items ADD COLUMN api_statut VARCHAR(30)"))
                            app.logger.info("Added api_statut to pennylane_items")
                except Exception as _apistat_e:
                    app.logger.warning(f"Migration api_statut: {_apistat_e}")
    except Exception as e:
        app.logger.warning(f"Migration error (dossiers columns): {e}")

    # Ensure taches table has cree_par as nullable
    try:
        inspector = db.inspect(db.engine)
        if 'taches' in inspector.get_table_names():
            taches_cols = [c['name'] for c in inspector.get_columns('taches')]
            taches_meta = {c['name']: c for c in inspector.get_columns('taches')}
            # Check if cree_par column exists and is NOT NULL
            if 'cree_par' in taches_cols:
                col_info = taches_meta['cree_par']
                # PostgreSQL column is nullable by default; check if constraint exists
                # We try to alter column to drop NOT NULL if it exists
                try:
                    with db.engine.begin() as conn:
                        # PostgreSQL syntax
                        conn.execute(db.text("ALTER TABLE taches ALTER COLUMN cree_par DROP NOT NULL"))
                        app.logger.info("Made cree_par nullable in taches table")
                except Exception as alter_err:
                    app.logger.warning(f"Could not alter cree_par (may already be nullable): {alter_err}")
            # Also make assigne_a nullable
            if 'assigne_a' in taches_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(db.text("ALTER TABLE taches ALTER COLUMN assigne_a DROP NOT NULL"))
                        app.logger.info("Made assigne_a nullable in taches table")
                except Exception as alter_err:
                    app.logger.warning(f"Could not alter assigne_a (may already be nullable): {alter_err}")
    except Exception as e:
        app.logger.warning(f"Migration error (taches column): {e}")

    # Ensure taches table has new columns (frequence_repetition, template_id, photo_data, photo_mimetype)
    try:
        inspector = db.inspect(db.engine)
        if 'taches' in inspector.get_table_names():
            taches_cols = [c['name'] for c in inspector.get_columns('taches')]
            for col in ['frequence_repetition', 'fin_repetition', 'template_id', 'statut_source']:
                if col not in taches_cols:
                    try:
                        with db.engine.begin() as conn:
                            if col == 'template_id':
                                conn.execute(db.text(f"ALTER TABLE taches ADD COLUMN {col} INTEGER REFERENCES taches(id)"))
                            elif col == 'fin_repetition':
                                conn.execute(db.text(f"ALTER TABLE taches ADD COLUMN {col} DATE"))
                            else:
                                conn.execute(db.text(f"ALTER TABLE taches ADD COLUMN {col} VARCHAR(20)"))
                            app.logger.info(f"Added column {col} to taches")
                    except Exception as e2:
                        app.logger.warning(f"Could not add {col}: {e2}")
        if 'users' in inspector.get_table_names():
            users_cols = [c['name'] for c in inspector.get_columns('users')]
            if 'pole' not in users_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(db.text("ALTER TABLE users ADD COLUMN pole VARCHAR(20) DEFAULT 'comptable'"))
                        app.logger.info("Added pole column to users")
                except Exception as e2:
                    app.logger.warning(f"Could not add pole: {e2}")
            if 'seuil_inactivite_min' not in users_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(db.text("ALTER TABLE users ADD COLUMN seuil_inactivite_min INTEGER NOT NULL DEFAULT 5"))
                        app.logger.info("Added seuil_inactivite_min column to users")
                except Exception as e2:
                    app.logger.warning(f"Could not add seuil_inactivite_min: {e2}")
            for col in ['photo_data', 'photo_mimetype']:
                if col not in users_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(db.text(f"ALTER TABLE users ADD COLUMN {col} BYTEA" if col == 'photo_data' else f"ALTER TABLE users ADD COLUMN {col} VARCHAR(50)"))
                            app.logger.info(f"Added column {col} to users")
                    except Exception as e2:
                        app.logger.warning(f"Could not add {col}: {e2}")
        if 'suivi_temps' in inspector.get_table_names():
            st_cols = [c['name'] for c in inspector.get_columns('suivi_temps')]
            if 'sous_categorie' not in st_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(db.text("ALTER TABLE suivi_temps ADD COLUMN sous_categorie VARCHAR(80)"))
                        app.logger.info("Added sous_categorie column to suivi_temps")
                except Exception as e2:
                    app.logger.warning(f"Could not add sous_categorie: {e2}")
    except Exception as e:
        app.logger.warning(f"Migration error (new columns): {e}")

    # Index de performance (idempotent, SQLite + PostgreSQL) : les filtres les plus
    # fréquents de l'app (échéances, assignations, notifications non lues, filtrage équipe).
    try:
        with db.engine.begin() as conn:
            _indexes = [
                "CREATE INDEX IF NOT EXISTS ix_taches_assigne_a ON taches (assigne_a)",
                "CREATE INDEX IF NOT EXISTS ix_taches_dossier_id ON taches (dossier_id)",
                "CREATE INDEX IF NOT EXISTS ix_taches_date_echeance ON taches (date_echeance)",
                "CREATE INDEX IF NOT EXISTS ix_taches_statut ON taches (statut)",
                "CREATE INDEX IF NOT EXISTS ix_notifications_user_id ON notifications (user_id)",
                "CREATE INDEX IF NOT EXISTS ix_notifications_lu ON notifications (lu)",
                "CREATE INDEX IF NOT EXISTS ix_dossiers_collaborateur_id ON dossiers (collaborateur_id)",
                "CREATE INDEX IF NOT EXISTS ix_dossiers_equipe_id ON dossiers (equipe_id)",
                "CREATE INDEX IF NOT EXISTS ix_users_equipe_id ON users (equipe_id)",
                "CREATE INDEX IF NOT EXISTS ix_users_role ON users (role)",
                "CREATE INDEX IF NOT EXISTS ix_commentaires_tache ON commentaires_taches (tache_id)",
            ]
            for _ix in _indexes:
                try:
                    conn.execute(db.text(_ix))
                except Exception as e2:
                    app.logger.warning(f"Index skipped ({_ix.split()[5] if len(_ix.split()) > 5 else _ix}): {e2}")
        app.logger.info("Performance indexes ensured")
    except Exception as e:
        app.logger.warning(f"Index migration error: {e}")

    # Create default team if none exists
    try:
        admin_user = User.query.filter_by(role='admin').first()
        if not Equipe.query.first():
            default_team = Equipe(
                nom="Équipe Cabinet JMH",
                description="Équipe par défaut du cabinet",
                couleur="#E07A5F",
                icon="bi-people",
                manager_id=admin_user.id if admin_user else None
            )
            db.session.add(default_team)
            db.session.commit()
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"Could not create default team: {e}")

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# Make date available in templates
app.jinja_env.globals['date'] = _date
app.jinja_env.globals['app_build'] = _datetime.now().strftime('%d/%m %H:%M')
app.jinja_env.globals['orbit_db_warning'] = orbit_db_warning


def _fr_pct(value, decimals=1):
    """Formate un pourcentage à la française : « 75,5 % », « 25 % ».

    - virgule décimale, espace insécable avant le % ;
    - les décimales inutiles sont supprimées (25,0 → 25) ;
    - toute valeur non numérique retombe sur 0 %.
    """
    try:
        n = float(value)
    except (TypeError, ValueError):
        n = 0.0
    if decimals and abs(n - round(n)) < 0.05:
        decimals = 0
    s = f"{n:,.{decimals}f}".replace(",", "\u202f").replace(".", ",")
    return f"{s}\u00a0%"


def _fr_num(value, decimals=0):
    """Séparateur de milliers insécable + virgule décimale (montants, volumes)."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        n = 0.0
    s = f"{n:,.{decimals}f}".replace(",", "\u202f").replace(".", ",")
    return s


app.jinja_env.filters['pct'] = _fr_pct
app.jinja_env.filters['frnum'] = _fr_num


def _plural(count, singular="", plural="s"):
    """Accord simple : `{{ n }} tâche{{ n|plur }}` → « 1 tâche » / « 3 tâches ».

    Renvoie la chaîne à coller au mot (rien au singulier, « s » au pluriel).
    """
    try:
        n = abs(float(count))
    except (TypeError, ValueError):
        n = 0.0
    return singular if n == 1 else plural


app.jinja_env.filters['plur'] = _plural

from .route_common import fmt_paris as _fmt_paris  # noqa: E402
app.jinja_env.filters['paris'] = _fmt_paris

# --- Versionnement automatique des fichiers statiques ------------------------
# Les gabarits écrivaient « ?v=3 » à la main. Deux défauts : la version n'était
# pas incrémentée à chaque modification (le navigateur gardait l'ancien CSS et
# l'interface semblait cassée après un déploiement), et sans version les
# fichiers n'étaient pas cachables. asset() dérive la version de la date de
# modification du fichier : elle change toute seule quand le fichier change.
_VERSIONS_STATIQUES = {}


def _version_statique(filename: str) -> str:
    # En debug, on relit le mtime a chaque rendu : un edit de CSS/JS est
    # immediatement servi avec une nouvelle URL de cache (pas de restart requis).
    if app.debug:
        try:
            return str(int(os.path.getmtime(os.path.join(app.static_folder, filename))))
        except OSError:
            return '0'
    version = _VERSIONS_STATIQUES.get(filename)
    if version is None:
        try:
            version = str(int(os.path.getmtime(os.path.join(app.static_folder, filename))))
        except OSError:
            version = '0'
        _VERSIONS_STATIQUES[filename] = version
    return version


@app.template_global()
def asset(filename: str) -> str:
    """URL d'un fichier statique versionné par sa date de modification."""
    from flask import url_for
    return f"{url_for('static', filename=filename)}?v={_version_statique(filename)}"


# Context processor — makes current_equipe available in all templates
@app.context_processor
def inject_globals():
    from flask import session
    current_equipe = None
    if current_user.is_authenticated:
        equipe_id = session.get('current_equipe_id')
        if equipe_id:
            current_equipe = Equipe.query.get(equipe_id)
        # Default to user's assigned team (sauf admin : contexte global par
        # defaut, il choisit une equipe explicitement via le switcher)
        if current_user.equipe and current_user.role != 'admin':
            current_equipe = current_user.equipe
    # Teams visible in the navbar team-switcher dropdown (admin sees all, manager sees their teams + unassigned)
    from flask import session
    if current_user.is_authenticated:
        if current_user.role == 'admin':
            all_equipes_for_switch = Equipe.query.order_by(Equipe.nom).all()
        elif current_user.role == 'manager':
            all_equipes_for_switch = Equipe.query.filter(
                (Equipe.manager_id == current_user.id) | (Equipe.manager_id == None)
            ).order_by(Equipe.nom).all()
        else:
            all_equipes_for_switch = Equipe.query.filter(
                Equipe.id == current_user.equipe_id
            ).all() if current_user.equipe_id else []
    else:
        all_equipes_for_switch = []
    
    # Nombre de validations en attente (pour le badge sidebar)
    _pending_validations = 0
    if current_user.is_authenticated:
        try:
            from .route_common import get_pending_validations_count_for_user
            _pending_validations = get_pending_validations_count_for_user(current_user)
        except Exception:
            pass
    
    return dict(current_equipe=current_equipe, all_equipes_for_switch=all_equipes_for_switch,
                _pending_validations=_pending_validations)

# Global error handlers to avoid silent 500s
def _reference_erreur() -> str:
    """Identifiant court à montrer à l'utilisateur et à retrouver dans les logs.

    Avant, la page d'erreur affichait le NOM de l'exception Python
    (« Erreur interne: KeyError ») : fuite d'information interne et message
    inutile pour l'utilisateur. On affiche une référence, l'exception part
    entière dans les logs.
    """
    import uuid
    return uuid.uuid4().hex[:8].upper()


@app.errorhandler(403)
def interdit(error):
    return render_template('error.html', code=403,
                           message="Accès refusé — ton profil ne permet pas cette action."), 403


@app.errorhandler(404)
def not_found(error):
    return render_template('error.html', code=404, message="Page non trouvée."), 404


@app.errorhandler(405)
def methode_non_autorisee(error):
    return render_template('error.html', code=405,
                           message="Cette action n'est pas autorisée par cette méthode."), 405


@app.errorhandler(413)
def fichier_trop_volumineux(error):
    limite = app.config.get('MAX_CONTENT_LENGTH') or 0
    return render_template('error.html', code=413,
                           message=f"Fichier trop volumineux (limite {limite // (1024 * 1024)} Mo)."), 413


@app.errorhandler(429)
def trop_de_requetes(error):
    return render_template('error.html', code=429,
                           message="Trop de requêtes. Patiente un instant puis réessaie."), 429


@app.errorhandler(500)
def internal_error(error):
    reference = _reference_erreur()
    app.logger.error("[ref %s] 500 : %s", reference, error)
    try:
        db.session.rollback()
    except Exception:
        pass
    return render_template('error.html', code=500,
                           message=f"Une erreur interne est survenue (référence {reference}).",
                           reference=reference), 500

# Global exception handler for debugging
@app.errorhandler(Exception)
def handle_all_exceptions(e):
    # Les erreurs HTTP attendues (404, 400 CSRF, 401...) gardent leur code réel :
    # les transformer en 500 masquerait la cause et casserait les clients d'API.
    from werkzeug.exceptions import HTTPException
    from flask_wtf.csrf import CSRFError
    if isinstance(e, (HTTPException, CSRFError)):
        code = getattr(e, 'code', 400) or 400
        if request.path.startswith('/api/'):
            from flask import jsonify
            return jsonify({'erreur': e.description if hasattr(e, 'description') else str(e)}), code
        return e
    reference = _reference_erreur()
    app.logger.error("[ref %s] Exception non gérée: %s: %s", reference,
                     type(e).__name__, e, exc_info=True)
    try:
        db.session.rollback()
    except Exception:
        pass
    if request.path.startswith('/api/'):
        from flask import jsonify
        return jsonify({'erreur': f"Erreur interne (référence {reference})."}), 500
    return render_template('error.html', code=500,
                           message=f"Une erreur inattendue s'est produite (référence {reference}).",
                           reference=reference), 500

# APScheduler for daily notifications
# Etat du planificateur, expose par /health (supervision).
_ORBIT_SCHEDULER = {'actif': False}

try:
    # ORBIT_NO_SCHEDULER=1 : tests/CI — pas de taches de fond dans le processus.
    if os.environ.get('ORBIT_NO_SCHEDULER', '').lower() in ('1', 'true'):
        raise RuntimeError("ORBIT_NO_SCHEDULER actif (tests/CI)")
    from apscheduler.schedulers.background import BackgroundScheduler
    from datetime import date as dt_date
    
    def envoyer_notifications_quotidiennes():
        """Envoyer UN email récapitulatif par destinataire pour les tâches arrivant à échéance aujourd'hui."""
        with app.app_context():
            try:
                from app.models import Tache, User
                from app.integrations.brevo import send_daily_digest_email
                tasks = Tache.query.filter(
                    Tache.date_echeance == dt_date.today(),
                    Tache.statut != 'terminee'
                ).all()
                if not tasks:
                    return
                # Regrouper par destinataire : assigné + manager de l'équipe du dossier
                destinataires = {}  # user_id -> liste de tâches
                for t in tasks:
                    targets = []
                    if t.assigne_a:
                        targets.append(t.assigne_a)
                    if t.dossier and t.dossier.equipe and t.dossier.equipe.manager_id:
                        targets.append(t.dossier.equipe.manager_id)
                    for uid in set(targets):
                        if uid:
                            destinataires.setdefault(uid, []).append(t)
                sent = 0
                date_str = dt_date.today().strftime('%d/%m/%Y')
                for uid, user_tasks in destinataires.items():
                    user = User.query.get(uid)
                    if not user or not user.email:
                        continue
                    if not user.mail_actif('taches'):
                        continue
                    try:
                        if send_daily_digest_email(user, user_tasks, date_str):
                            sent += 1
                    except Exception as e:
                        app.logger.warning(f"Send digest failed for {uid}: {e}")
                if sent:
                    app.logger.info(f"Sent {sent} daily digest email(s)")
            except Exception as e:
                app.logger.error(f"Daily notification error: {e}")
        
        # Générer les tâches récurrentes
        generer_taches_recurrentes()
    
    def generer_taches_recurrentes():
        """Créer les prochaines occurrences des tâches récurrentes terminées ou dépassées."""
        with app.app_context():
            try:
                from app.models import Tache
                from app import db
                from datetime import timedelta
                
                today = dt_date.today()
                # Chercher les tâches récurrentes terminées ou dont l'échéance est passée
                recurring_taches = Tache.query.filter(
                    Tache.frequence_repetition.isnot(None),
                    Tache.frequence_repetition != '',
                ).all()
                
                for t in recurring_taches:
                    # Déterminer si on doit créer la prochaine occurrence
                    should_create = False
                    if t.statut == 'terminee' and t.date_completion:
                        should_create = True
                    elif t.date_echeance and t.date_echeance < today:
                        should_create = True
                    
                    if not should_create:
                        continue
                    
                    # Calculer la prochaine date d'échéance
                    next_date = None
                    if t.frequence_repetition == 'daily':
                        next_date = (t.date_echeance or today) + timedelta(days=1)
                    elif t.frequence_repetition == 'weekly':
                        next_date = (t.date_echeance or today) + timedelta(weeks=1)
                    elif t.frequence_repetition == 'monthly':
                        m = (t.date_echeance or today).month + 1
                        y = (t.date_echeance or today).year
                        if m > 12: m = 1; y += 1
                        try:
                            next_date = dt_date(y, m, (t.date_echeance or today).day)
                        except ValueError:
                            next_date = dt_date(y, m, min((t.date_echeance or today).day, 28))
                    elif t.frequence_repetition == 'yearly':
                        try:
                            next_date = dt_date((t.date_echeance or today).year + 1, (t.date_echeance or today).month, (t.date_echeance or today).day)
                        except ValueError:
                            next_date = dt_date((t.date_echeance or today).year + 1, (t.date_echeance or today).month, 28)
                    
                    if next_date and (not t.fin_repetition or next_date <= t.fin_repetition) and next_date <= today + timedelta(days=30):
                        # Garde-fou : ne pas recréer une occurrence déjà existante avec la même date
                        template_ref = t.template_id or t.id
                        exists = Tache.query.filter(
                            Tache.template_id == template_ref,
                            Tache.date_echeance == next_date
                        ).first()
                        if exists:
                            continue
                        # Créer la nouvelle occurrence (horizon 1 mois, comme les tâches deadlines)
                        new_t = Tache(
                            titre=t.titre,
                            description=t.description,
                            dossier_id=t.dossier_id,
                            assigne_a=t.assigne_a,
                            priorite=t.priorite,
                            statut='a_faire',
                            date_echeance=next_date,
                            cree_par=t.cree_par,
                            frequence_repetition=t.frequence_repetition,
                            fin_repetition=t.fin_repetition,
                            template_id=t.template_id or t.id,
                        )
                        db.session.add(new_t)
                        # Notifier
                        if new_t.assigne_a:
                            notif = Notification(
                                user_id=new_t.assigne_a,
                                tache_id=new_t.id,
                                message=f"Nouvelle occurrence : {new_t.titre}",
                                type_notification='assignation'
                            )
                            db.session.add(notif)
                        app.logger.info(f"Créé occurrence récurrente: {new_t.titre} -> {next_date}")
                
                db.session.commit()
            except Exception as e:
                app.logger.error(f"Recurring tasks error: {e}")
    
    def regenerer_taches_fiscales():
        """Régénérer les tâches fiscales pour le mois suivant."""
        with app.app_context():
            try:
                from app.tva_scheduler import planifier_tous_les_dossiers
                count = planifier_tous_les_dossiers()
                app.logger.info(f"Monthly fiscal refresh: {count} dossiers traités")
            except Exception as e:
                app.logger.error(f"Monthly fiscal refresh error: {e}")

    def envoyer_rappels_depot_j2_job():
        """Rappel email 2 jours avant chaque dépôt fiscal (TVA, IS, CFE)."""
        with app.app_context():
            try:
                from app.tva_scheduler import envoyer_rappels_depot_j2
                n = envoyer_rappels_depot_j2()
                if n:
                    app.logger.info(f"Rappels dépôt J-2 envoyés: {n}")
            except Exception as e:
                app.logger.error(f"Rappels dépôt J-2 error: {e}")

    def creer_rappels_echeances_job():
        """Notifications in-app pour les échéances d'aujourd'hui et de demain."""
        with app.app_context():
            try:
                from app.rappels_notifications import creer_rappels_echeances
                n = creer_rappels_echeances()
                if n:
                    app.logger.info(f"Notifications d'échéance créées: {n}")
            except Exception as e:
                app.logger.error(f"Echeance notifications error: {e}")

    def verifier_rappels_j1_job():
        """Email J+1 pour les rappels non lus depuis plus de 24h."""
        with app.app_context():
            try:
                from app.rappels_notifications import verifier_rappels_j1
                n = verifier_rappels_j1()
                if n:
                    app.logger.info(f"Emails rappel J+1 envoyés: {n}")
            except Exception as e:
                app.logger.error(f"Rappel J+1 email error: {e}")

    def verifier_rappels_echeance_job():
        """Email à la date d'échéance pour les rappels non lus."""
        with app.app_context():
            try:
                from app.rappels_notifications import verifier_rappels_echeance
                n = verifier_rappels_echeance()
                if n:
                    app.logger.info(f"Emails rappel échéance envoyés: {n}")
            except Exception as e:
                app.logger.error(f"Rappel échéance email error: {e}")

    def generer_taches_dsn():
        """Crée les tâches « Dépôt DSN » arrivant à échéance (horizon 20 j)."""
        with app.app_context():
            try:
                from app.social_service import generer_taches_dsn as _g
                n = _g()
                if n:
                    app.logger.info(f"Tâches DSN générées: {n}")
            except Exception as e:
                app.logger.error(f"DSN tasks generation error: {e}")

    def verifier_nouveaux_pennylane():
        """Vérifie les nouveaux documents/transactions Pennylane de tous les dossiers connectés."""
        with app.app_context():
            try:
                from app.models import Dossier
                from app.integrations.pennylane import get_dossier_pennylane_data
                # Dossiers avec token dédié
                dossiers_connectes = Dossier.query.filter(
                    Dossier.pennylane_api_token.isnot(None),
                    Dossier.pennylane_api_token != ''
                ).all()
                # Dossiers avec customer_id (token global)
                dossiers_customer = Dossier.query.filter(
                    Dossier.pennylane_customer_id.isnot(None),
                    (Dossier.pennylane_api_token.is_(None)) | (Dossier.pennylane_api_token == '')
                ).all()
                tous = list(dossiers_connectes) + list(dossiers_customer)
                app.logger.info(f"Pennylane check: {len(tous)} dossier(s) à vérifier")
                for dossier in tous:
                    try:
                        get_dossier_pennylane_data(dossier, force_refresh=True)
                    except Exception as e:
                        app.logger.warning(f"Pennylane check dossier {dossier.id}: {e}")
                app.logger.info("Pennylane check terminé")
            except Exception as e:
                app.logger.error(f"Pennylane check global error: {e}")

    def synchroniser_tva_automatique():
        """Synchro AUTOMATIQUE des statuts TVA Pennylane (vat_forms, session web).
        Tourne toutes les heures — zéro intervention utilisateur.
        Garde la session vivante (auto-refresh des cookies) et alerte par email si elle meurt."""
        with app.app_context():
            try:
                from app.integrations.pennylane_web import has_web_session, sync_checklist_tva
                if not has_web_session():
                    return  # session jamais configurée : rien à faire
                res = sync_checklist_tva()
                if res.get('ok'):
                    app.logger.info(f"TVA auto-sync OK: {res.get('message', '')[:200]}")
                else:
                    app.logger.warning(f"TVA auto-sync KO: {res.get('message', '')[:200]}")
            except Exception as e:
                app.logger.error(f"TVA auto-sync error: {e}")

    def envoyer_digest_pennylane_job():
        """Recapitulatif Pennylane (creneaux configures dans Parametres, heure de Paris)."""
        with app.app_context():
            try:
                from app.integrations.pennylane import envoyer_digest_pennylane
                envoyer_digest_pennylane()
            except Exception as e:
                app.logger.error(f"Digest Pennylane error: {e}")

    def entretien_pennylane():
        """Entretien mensuel : purge du cache DB obsolète + rétention pennylane_items."""
        with app.app_context():
            try:
                from app.integrations.pennylane import (purger_caches_pennylane_obsoletes,
                                                        purger_items_pennylane_anciens)
                purger_caches_pennylane_obsoletes()
                purger_items_pennylane_anciens()
            except Exception as e:
                app.logger.error(f"Entretien Pennylane error: {e}")

    # misfire_grace_time + coalesce : si l'instance dormait à l'heure prévue
    # (cas normal sur un hébergeur qui met le process en veille), le job est
    # rejoué UNE fois au réveil au lieu d'être silencieusement perdu.
    GRACE = 6 * 3600

    def exporter_archives_astro_job():
        """Export fin de journée : mémoire + conversations vers Drive (ou secours
        local), dédup contre le fichier principal, puis purge du tampon Neon."""
        with app.app_context():
            try:
                from app.assistant_archive import exporter_archives
                rapport = exporter_archives()
                app.logger.info("Archives ASTRO: ok=%s backend=%s fichiers=%s messages=%s",
                                rapport.get('ok'), rapport.get('backend'),
                                len(rapport.get('fichiers', [])), rapport.get('nb_messages'))
            except Exception as e:
                app.logger.error(f"Archives ASTRO error: {e}")

    scheduler = BackgroundScheduler()
    scheduler.add_job(envoyer_notifications_quotidiennes, 'cron', hour=8, minute=0,
                      misfire_grace_time=GRACE, coalesce=True)
    scheduler.add_job(generer_taches_recurrentes, 'cron', hour=7, minute=0,
                      misfire_grace_time=GRACE, coalesce=True)
    # Planification fiscale : TOUS LES JOURS (et non le 1er du mois).
    # Le calcul est idempotent et ne couvre que 30 j d'horizon glissant :
    # une exécution quotidienne garantit que le mois en cours est toujours
    # planifié, même si plusieurs jours ont été manqués.
    scheduler.add_job(regenerer_taches_fiscales, 'cron', hour=6, minute=0,
                      misfire_grace_time=GRACE, coalesce=True)
    scheduler.add_job(generer_taches_dsn, 'cron', hour=6, minute=30,
                      misfire_grace_time=GRACE, coalesce=True)  # horizon 20j
    scheduler.add_job(envoyer_rappels_depot_j2_job, 'cron', hour=8, minute=15)  # rappel J-2 des dépôts fiscaux
    scheduler.add_job(creer_rappels_echeances_job, 'cron', hour=8, minute=30)  # notifications in-app J et J+1
    scheduler.add_job(verifier_rappels_j1_job, 'cron', hour=9, minute=0)  # email J+1 rappels non lus
    scheduler.add_job(verifier_rappels_echeance_job, 'cron', hour=9, minute=15)  # email date échéance
    scheduler.add_job(verifier_nouveaux_pennylane, 'cron', hour='*/4', minute=0,
                      misfire_grace_time=1800, coalesce=True)  # toutes les 4 heures
    scheduler.add_job(envoyer_digest_pennylane_job, 'cron', minute=5,
                      misfire_grace_time=1800, coalesce=True)  # recapitulatif mail
    scheduler.add_job(synchroniser_tva_automatique, 'cron', minute=10,
                      misfire_grace_time=1800, coalesce=True)  # toutes les heures (:10)
    scheduler.add_job(entretien_pennylane, 'cron', day=1, hour=4, minute=0,
                      misfire_grace_time=GRACE, coalesce=True)  # purge mensuelle (rétention)
    scheduler.add_job(exporter_archives_astro_job, 'cron', hour=23, minute=55,
                      misfire_grace_time=GRACE, coalesce=True)  # archives ASTRO du soir
    # NE PAS démarrer ici : voir _orbit_demarrer_planificateur() plus bas.
    # gunicorn --preload importe l'application dans le process maître PUIS
    # fork les workers ; un thread créé avant le fork n'existe pas dans le
    # worker. Le planificateur serait alors « actif » (drapeau à True) mais
    # totalement inerte — vérifié en prod le 07/11/2026 : forke=true,
    # threads=1, planificateur=true, et pourtant aucune tâche cron exécutée.
    _ORBIT_SCHEDULER['objet'] = scheduler
    app.logger.info("APScheduler configuré (démarrage différé au 1er appel HTTP)")
except Exception as e:
    app.logger.warning(f"APScheduler not available: {e}")


def _orbit_apres_fork():
    """Réinitialise le pool de connexions si le process a été forké après import.

    Avec `gunicorn --preload`, l'application (donc le moteur SQLAlchemy) est
    créée dans le process maître, puis forquée. Le pool hérité contient des
    sockets Postgres partagées entre deux process : les deux écrivent sur le
    même flux et l'un des deux reçoit fatalement une erreur de protocole
    (« server closed the connection unexpectedly », « SSL SYSCALL error »).
    Ces erreurs sont intermittentes et se manifestent par des pages qui
    échouent au hasard — exactement le ressenti « glitchy ».

    On vide donc le pool au premier appel du worker : les connexions sont
    recréées par le process qui les utilise réellement.
    """
    if os.getpid() == _ORBIT_PID_DEMARRAGE:
        return False
    try:
        # Appelé depuis un thread de fond : aucun contexte applicatif n'existe
        # encore, or `db.engine` en exige un. On en pousse un explicitement.
        with app.app_context():
            db.engine.dispose()
        app.logger.info("Fork détecté (pid=%s) : pool de connexions réinitialisé", os.getpid())
        return True
    except Exception as exc:
        app.logger.warning("Réinitialisation du pool impossible : %s", exc)
        return False


def _orbit_demarrer_planificateur():
    """Démarre le planificateur dans le process qui sert RÉELLEMENT les requêtes.

    Appelé depuis le premier `before_request` : à cet instant on est dans le
    process worker (post-fork), donc les threads créés survivent. Idempotent.
    """
    scheduler = _ORBIT_SCHEDULER.get('objet')
    if scheduler is None or _ORBIT_SCHEDULER['actif']:
        return False
    try:
        scheduler.start()
        _ORBIT_SCHEDULER['actif'] = True
        app.logger.info("APScheduler démarré dans le worker (pid=%s, threads=%s)",
                        os.getpid(), _threading.active_count())
        return True
    except Exception as e:
        app.logger.warning("APScheduler : démarrage impossible (%s)", e)
        return False

# ---------------------------------------------------------------------------
# Rattrapage de la planification fiscale au premier usage du process.
# Sur un hébergeur qui endort l'instance, le cron de 06:00 peut ne jamais
# s'exécuter : on profite du premier appel HTTP (donc de la sortie de veille)
# pour rejouer la planification, en tâche de fond pour ne pas ralentir la page.
# ---------------------------------------------------------------------------
_ORBIT_CATCHUP = {'done': False}


def _orbit_run_fiscal_catchup():
    with app.app_context():
        try:
            from app.tva_scheduler import planifier_si_necessaire
            planifier_si_necessaire()
        except Exception as exc:  # jamais bloquant pour l'utilisateur
            app.logger.warning("Fiscal catch-up ignoré : %s", exc)
        try:
            # Même logique pour la synchro des statuts TVA Pennylane : sans
            # rattrapage, l'application montre un état vieux de plusieurs jours
            # après chaque mise en veille de l'instance.
            from app.integrations.pennylane_web import sync_si_necessaire
            res = sync_si_necessaire()
            app.logger.info("TVA catch-up : %s", (res or {}).get('message', res))
        except Exception as exc:
            app.logger.warning("TVA catch-up ignoré : %s", exc)


@app.before_request
def _orbit_fiscal_catchup():
    if _ORBIT_CATCHUP['done']:
        return
    _ORBIT_CATCHUP['done'] = True
    if _SKIP_DB_INIT or os.environ.get('ORBIT_NO_SCHEDULER', '').lower() in ('1', 'true'):
        return

    def _demarrage():
        # Ordre : d'abord se débarrasser du pool hérité du process parent,
        # ensuite démarrer le planificateur (il doit naître DANS le process
        # qui sert les requêtes), enfin le rattrapage fiscal.
        _orbit_apres_fork()
        _orbit_demarrer_planificateur()
        _orbit_run_fiscal_catchup()

    try:
        _threading.Thread(target=_demarrage, daemon=True).start()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Sonde de supervision /health.
#
# Sert d'abord a Render (verification de sante), ensuite a nous : elle indique
# d'un seul appel quel type de worker sert REELLEMENT la production. C'est le
# seul moyen de verifier depuis l'exterieur que le passage a gunicorn en mode
# multi-threads (gthread) a bien ete pris en compte — un `startCommand` modifie
# dans render.yaml ne s'applique qu'apres redeploiement.
#
# N'expose AUCUNE donnee sensible : ni chaine de connexion, ni identifiants,
# ni secret. Le SHA de commit est deja public (depot GitHub public).
# ---------------------------------------------------------------------------
def _orbit_worker_gunicorn():
    """Classe de worker gunicorn réellement chargée : gthread, sync, ggevent...

    Les modules de gunicorn s'appellent `gunicorn.workers.sync`,
    `gunicorn.workers.gthread`, `gunicorn.workers.ggevent`... et NON `gsync` :
    l'alias de ligne de commande `-k sync` pointe vers `workers.sync:SyncWorker`.
    """
    concrets = ('gthread', 'ggevent', 'geventlet', 'gtornado', 'gaiohttp', 'sync')
    charges = {m.rsplit('.', 1)[-1] for m in _sys.modules if m.startswith('gunicorn.workers.')}
    for nom in concrets:
        if nom in charges:
            return nom
    return None


@app.route('/health')
def _orbit_health():
    """Etat technique du process (worker, threads, base, planificateur)."""
    from flask import jsonify
    try:
        backend = db.engine.url.get_backend_name()
    except Exception:
        backend = 'indisponible'
    pid = os.getpid()
    return jsonify({
        'statut': 'ok',
        'worker': _orbit_worker_gunicorn(),
        'threads': _threading.active_count(),
        'commit': (os.environ.get('RENDER_GIT_COMMIT') or '')[:7] or None,
        'python': '%d.%d.%d' % _sys.version_info[:3],
        'base': backend,
        'planificateur': bool(_ORBIT_SCHEDULER['actif']),
        # `pid_demarrage` est le PID du process qui a IMPORTÉ l'application.
        # S'il diffère du PID courant, l'application a été importée puis forké
        # (gunicorn --preload) : les threads du process parent ne survivent PAS
        # au fork, donc APScheduler est marqué actif alors que ses threads
        # n'existent plus — plus aucune tâche planifiée ne s'exécute.
        'pid': pid,
        'forke': pid != _ORBIT_PID_DEMARRAGE,
    })

