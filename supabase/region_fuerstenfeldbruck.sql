-- Landkreis Fürstenfeldbruck aufnehmen (Kreis mit 15 km um die Kreismitte).
-- Einmal im Supabase SQL Editor ausführen.
insert into regions (name, lat, lng, radius_km)
values ('Landkreis Fürstenfeldbruck', 48.2100, 11.2600, 15)
on conflict (name) do nothing;

-- Startgebiete: Fürstenfeldbruck, Germering, Olching, Puchheim
insert into crawl_areas (cell, lat, lng, requests) values
  ('48.18,11.25', 48.18, 11.25, 100),
  ('48.13,11.37', 48.13, 11.37, 50),
  ('48.21,11.33', 48.21, 11.33, 50),
  ('48.15,11.35', 48.15, 11.35, 50)
on conflict (cell) do nothing;
