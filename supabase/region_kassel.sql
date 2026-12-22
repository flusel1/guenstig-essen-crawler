-- Kassel aufnehmen (Stand 22.12.2026), einmal im Supabase SQL Editor ausführen.
-- Ein Kreis mit 9 km: ganzes Stadtgebiet samt nahem Umland.
-- Mehrfaches Ausführen schadet nicht.
insert into regions (name, lat, lng, radius_km)
values ('Kassel', 51.3100, 9.4600, 9)
on conflict (name) do update
  set lat = excluded.lat, lng = excluded.lng, radius_km = excluded.radius_km;

-- Startgebiete für den täglichen kostenlosen Crawler (je 1 km Umkreis),
-- dort liegen die meisten Lokale.
insert into crawl_areas (cell, lat, lng, requests) values
  ('51.32,9.49', 51.32, 9.49, 100),
  ('51.31,9.47', 51.31, 9.47, 100),
  ('51.32,9.44', 51.32, 9.44, 100),
  ('51.32,9.51', 51.32, 9.51, 100),
  ('51.3,9.49', 51.30, 9.49, 100),
  ('51.29,9.47', 51.29, 9.47, 100),
  ('51.27,9.37', 51.27, 9.37, 100),
  ('51.34,9.44', 51.34, 9.44, 100),
  ('51.31,9.54', 51.31, 9.54, 100),
  ('51.31,9.5', 51.31, 9.50, 100),
  ('51.34,9.5', 51.34, 9.50, 100),
  ('51.31,9.42', 51.31, 9.42, 100),
  ('51.3,9.45', 51.30, 9.45, 100),
  ('51.28,9.5', 51.28, 9.50, 100),
  ('51.27,9.45', 51.27, 9.45, 100),
  ('51.33,9.53', 51.33, 9.53, 100)
on conflict (cell) do nothing;
