-- Zugriffsrechte (neuere Supabase-Projekte vergeben diese nicht mehr automatisch).
-- Im SQL Editor ausführen. Kann gefahrlos mehrfach ausgeführt werden.
grant usage on schema public to anon, authenticated, service_role;
grant select on table restaurants, dishes, regions to anon, authenticated;
grant select, insert, update, delete on table restaurants, dishes, crawl_areas, regions to service_role;
grant usage, select on all sequences in schema public to service_role;
grant execute on function nearby(double precision, double precision, int) to anon, authenticated;
