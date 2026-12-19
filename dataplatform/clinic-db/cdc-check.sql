-- `make -C dataplatform wal-check`: logical replication state of clinic-db (docs/stream-design.md, section 2).
-- Prints settings, the publication's tables with their replica identity, the replication slot and the CDC role's
-- attributes and table grants. No password is read or printed (the role name comes from the container environment).
\getenv cdc_user CLINIC_CDC_USER
\pset footer off
SELECT name, setting FROM pg_settings
 WHERE name IN ('wal_level', 'max_replication_slots', 'max_wal_senders', 'max_slot_wal_keep_size') ORDER BY name;
SELECT p.pubname, t.schemaname || '.' || t.tablename AS published_table,
       CASE c.relreplident WHEN 'd' THEN 'DEFAULT (primary key)' WHEN 'f' THEN 'FULL' WHEN 'n' THEN 'NOTHING'
            ELSE 'INDEX' END AS replica_identity
  FROM pg_publication p JOIN pg_publication_tables t ON t.pubname = p.pubname
  JOIN pg_class c ON c.oid = (t.schemaname || '.' || t.tablename)::regclass
 ORDER BY 2;
SELECT slot_name, plugin, slot_type, active, wal_status,
       pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)) AS retained_wal
  FROM pg_replication_slots;
SELECT rolname AS cdc_role, rolcanlogin AS login, rolreplication AS replication, rolsuper AS superuser,
       rolcreatedb AS createdb, rolcreaterole AS createrole
  FROM pg_roles WHERE rolname = :'cdc_user';
SELECT table_name, string_agg(privilege_type, ', ' ORDER BY privilege_type) AS cdc_role_privileges
  FROM information_schema.role_table_grants
 WHERE grantee = :'cdc_user' AND table_schema = 'clinic' GROUP BY table_name ORDER BY table_name;
