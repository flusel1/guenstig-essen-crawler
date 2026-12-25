-- Landkreise Dachau und Starnberg aufnehmen (Stand 25.12.2026), einmal im
-- Supabase SQL Editor ausführen. Mehrfaches Ausführen schadet nicht.
-- Dachau: ein Kreis um den ganzen Landkreis. Starnberg: zwei Kreise, weil der
-- Landkreis lang und schmal ist.
insert into regions (name, lat, lng, radius_km) values
  ('Landkreis Dachau', 48.3160, 11.3435, 17.9),
  ('Landkreis Starnberg Nord', 48.0347, 11.2848, 13.6),
  ('Landkreis Starnberg Süd',  47.8961, 11.3007, 8.9)
on conflict (name) do update
  set lat = excluded.lat, lng = excluded.lng, radius_km = excluded.radius_km;

-- Startgebiete für den täglichen kostenlosen Crawler (je 1 km Umkreis),
-- dort liegen die meisten Lokale. Schon vorhandene Gebiete bleiben unverändert.
insert into crawl_areas (cell, lat, lng, requests) values
  ('48.26,11.44', 48.26, 11.44, 100),
  ('48.23,11.47', 48.23, 11.47, 100),
  ('48.26,11.47', 48.26, 11.47, 100),
  ('48.36,11.38', 48.36, 11.38, 100),
  ('48.31,11.2', 48.31, 11.20, 100),
  ('48.25,11.45', 48.25, 11.45, 100),
  ('48.32,11.55', 48.32, 11.55, 100),
  ('48.39,11.26', 48.39, 11.26, 100),
  ('48.41,11.47', 48.41, 11.47, 100),
  ('48,11.35', 48.00, 11.35, 100),
  ('48,11.17', 48.00, 11.17, 100),
  ('48.07,11.38', 48.07, 11.38, 100),
  ('48.11,11.29', 48.11, 11.29, 100),
  ('47.91,11.28', 47.91, 11.28, 100),
  ('48.09,11.41', 48.09, 11.41, 100),
  ('48.08,11.15', 48.08, 11.15, 100),
  ('48.06,11.2', 48.06, 11.20, 100),
  ('47.95,11.29', 47.95, 11.29, 100)
on conflict (cell) do nothing;
