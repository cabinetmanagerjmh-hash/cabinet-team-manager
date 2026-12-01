"""Audit LECTURE SEULE de la base Neon : tailles, lignes, index, caches, retention.

Usage (Render > Shell, où DATABASE_URL est définie) :
    python scripts/audit_neon.py

N'affiche jamais la chaîne de connexion. Aucune écriture en base.
"""
import os
import sys


def _moi(octets):
    if octets is None:
        return '—'
    return f'{octets / 1048576:9.2f} Mo'


def main():
    url = (os.environ.get('DATABASE_URL') or '').strip()
    if not url:
        sys.exit('DATABASE_URL absente : lance ce script dans le Shell Render.')
    import psycopg2

    con = psycopg2.connect(url, connect_timeout=20)
    con.set_session(readonly=True)
    cur = con.cursor()

    def q(sql, args=None):
        cur.execute(sql, args or ())
        return cur.fetchall()

    print('=' * 72)
    print('AUDIT NEON — JMH Orbit (lecture seule)')
    print('=' * 72)

    taille = q("SELECT pg_size_pretty(pg_database_size(current_database()))")[0][0]
    print(f'Base courante : {taille}')

    print('\n--- TAILLE PAR TABLE (données + index + TOAST) ---')
    rows = q("""
        SELECT c.relname,
               pg_total_relation_size(c.oid) AS total,
               pg_relation_size(c.oid)       AS donnees,
               pg_indexes_size(c.oid)        AS index,
               c.reltuples::bigint AS lignes_estimees
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind = 'r' AND n.nspname = 'public'
        ORDER BY total DESC
    """)
    for nom, total, donnees, index, est in rows:
        print(f'{_moi(total)}  {nom:<28} données {_moi(donnees)}  index {_moi(index)}  ~{est} lignes')

    print('\n--- ACTIVITE DES TABLES (pg_stat_user_tables) ---')
    rows = q("""
        SELECT relname, n_live_tup, n_dead_tup, n_tup_ins, n_tup_upd, n_tup_del,
               last_autovacuum::date, last_autoanalyze::date
        FROM pg_stat_user_tables
        ORDER BY pg_total_relation_size(relid) DESC
        LIMIT 15
    """)
    for nom, viv, morts, ins, upd, dele, vac, ana in rows:
        print(f'{nom:<28} vives={viv:<7} mortes={morts:<6} ins={ins:<8} upd={upd:<8} del={dele:<7} '
              f'autovac={vac} autoanalyze={ana}')

    print('\n--- INDEX LES PLUS GROS ---')
    for nom, taille in q("""
        SELECT indexrelname, pg_relation_size(indexrelid)
        FROM pg_stat_user_indexes ORDER BY 2 DESC LIMIT 12
    """):
        print(f'{_moi(taille)}  {nom}')

    print('\n--- APP_SETTINGS : CACHE PENNYLANE ---')
    n, tot = q("""
        SELECT count(*), coalesce(sum(length(valeur)), 0)
        FROM app_settings WHERE cle LIKE 'PL_CACHE_V2_%'
    """)[0]
    print(f'PL_CACHE_V2 : {n} clés, {tot / 1048576:.2f} Mo')
    orphelins, tot_orph = q("""
        SELECT count(*), coalesce(sum(length(valeur)), 0)
        FROM app_settings s
        WHERE cle LIKE 'PL_CACHE_V2_%'
          AND NOT EXISTS (SELECT 1 FROM dossiers d WHERE 'PL_CACHE_V2_' || d.id = s.cle)
    """)[0]
    print(f'  dont orphelines (dossier supprimé) : {orphelins} clés, {tot_orph / 1048576:.2f} Mo')
    print('  Top 10 clés :')
    for cle, taille in q("""
        SELECT cle, coalesce(length(valeur), 0) FROM app_settings
        ORDER BY 2 DESC LIMIT 10
    """):
        print(f'    {_moi(taille)}  {cle}')

    print('\n--- PENNYLANE_ITEMS ---')
    tot, mini, maxi = q("SELECT count(*), min(date_item), max(date_item) FROM pennylane_items")[0]
    print(f'{tot} lignes, dates {mini or "—"} → {maxi or "—"}')
    doublons = q("""
        SELECT count(*) FROM (
            SELECT dossier_id, item_type, item_id FROM pennylane_items
            GROUP BY 1, 2, 3 HAVING count(*) > 1
        ) t
    """)[0][0]
    print(f'doublons (dossier, type, id) : {doublons}')
    print('  par dossier (top 10) :')
    for did, c in q("""
        SELECT dossier_id, count(*) FROM pennylane_items
        GROUP BY 1 ORDER BY 2 DESC LIMIT 10
    """):
        print(f'    dossier {did}: {c}')
    vieux = q("""
        SELECT count(*) FROM pennylane_items
        WHERE date_item ~ '^\\d{4}-' AND date_item < to_char(now() - interval '24 months', 'YYYY-MM-DD')
    """)[0][0]
    print(f'  items de plus de 24 mois (purgeables en théorie) : {vieux}')

    print('\n--- RETENTION DES LOGS / HISTORIQUES ---')
    for table in ('notifications', 'commentaires_taches', 'assistant_messages',
                  'assistant_memoires', 'tva_statuts_pennylane', 'rappels'):
        try:
            n = q(f'SELECT count(*) FROM {table}')[0][0]
            print(f'{table:<26} {n} lignes')
        except Exception as exc:
            con.rollback()
            print(f'{table:<26} erreur : {str(exc).splitlines()[0][:60]}')

    print('\n--- PHOTOS (BYTEA) ---')
    try:
        n, tot = q("""
            SELECT count(*), coalesce(sum(length(photo_data)), 0)
            FROM users WHERE photo_data IS NOT NULL
        """)[0]
        print(f'{n} photos, {tot / 1048576:.2f} Mo')
    except Exception as exc:
        con.rollback()
        print(f'photos : erreur {str(exc).splitlines()[0][:60]}')

    print('\n--- VACUUM / BLOAT ---')
    for nom, taille in q("""
        SELECT relname, pg_total_relation_size(oid)
        FROM pg_class WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace
        ORDER BY 2 DESC LIMIT 5
    """):
        print(f'{_moi(taille)}  {nom}')

    print('\nTerminé. Pour les branches/historique : Neon Console > Branches.')
    con.close()


if __name__ == '__main__':
    main()