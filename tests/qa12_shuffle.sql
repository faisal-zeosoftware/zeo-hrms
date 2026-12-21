-- QA 12/16 (1.107.2): put the rows of every table of one schema in another physical order (the same rows, the same ids), as
-- after a restore, a VACUUM FULL or a move to another server. Run as a database superuser:
--   psql -d <database> -v schema=<company> -f tests/qa12_shuffle.sql
-- A report without its own order then shows its rows in another order.
SET session_replication_role = replica;
SELECT set_config('qa12.schema', :'schema', false);
DO $$
DECLARE t record; sch text := current_setting('qa12.schema'); skipped int := 0; done int := 0;
BEGIN
  FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace s ON s.oid = c.relnamespace
           WHERE s.nspname = sch AND c.relkind = 'r' LOOP
    BEGIN
      EXECUTE format('CREATE TEMP TABLE _qa12_x AS SELECT * FROM %I.%I ORDER BY md5(ctid::text)', sch, t.relname);
      EXECUTE format('DELETE FROM %I.%I', sch, t.relname);
      EXECUTE format('INSERT INTO %I.%I OVERRIDING SYSTEM VALUE SELECT * FROM _qa12_x', sch, t.relname);
      DROP TABLE _qa12_x;
      done := done + 1;
    EXCEPTION WHEN others THEN
      skipped := skipped + 1;
      RAISE NOTICE 'kept as it was: % (%)', t.relname, SQLERRM;
    END;
  END LOOP;
  RAISE NOTICE 'tables reordered: %, kept: %', done, skipped;
END $$;
