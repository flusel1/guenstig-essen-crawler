-- Mannheim aufnehmen (Stand 27.12.2026), einmal im Supabase SQL Editor ausführen.
-- Zwei Kreise über das ganze Stadtgebiet samt Ilvesheim und Edingen-Neckarhausen.
-- Mehrfaches Ausführen schadet nicht.
insert into regions (name, lat, lng, radius_km) values
  ('Mannheim Nord', 49.5425, 8.4641, 5.6),
  ('Mannheim Süd',  49.4700, 8.5274, 7)
on conflict (name) do update
  set lat = excluded.lat, lng = excluded.lng, radius_km = excluded.radius_km;

-- Startgebiete für den täglichen kostenlosen Crawler (je 1 km Umkreis),
-- dort liegen die meisten Lokale. Schon vorhandene Gebiete bleiben unverändert.
insert into crawl_areas (cell, lat, lng, requests) values
  ('49.49,8.47', 49.49, 8.47, 100),   -- Innenstadt
  ('49.48,8.47', 49.48, 8.47, 100),   -- Schwetzingerstadt / Lindenhof
  ('49.5,8.47', 49.50, 8.47, 100),    -- Neckarstadt
  ('49.48,8.49', 49.48, 8.49, 100),   -- Oststadt
  ('49.51,8.47', 49.51, 8.47, 100),   -- Neckarstadt-West
  ('49.5,8.49', 49.50, 8.49, 100),    -- Wohlgelegen
  ('49.46,8.49', 49.46, 8.49, 100),   -- Neckarau
  ('49.45,8.48', 49.45, 8.48, 100),   -- Neckarau Süd
  ('49.49,8.53', 49.49, 8.53, 100),   -- Feudenheim
  ('49.47,8.56', 49.47, 8.56, 100),   -- Seckenheim / Ilvesheim
  ('49.51,8.52', 49.51, 8.52, 100),   -- Käfertal
  ('49.54,8.45', 49.54, 8.45, 100),   -- Sandhofen
  ('49.53,8.48', 49.53, 8.48, 100),   -- Waldhof / Gartenstadt
  ('49.44,8.52', 49.44, 8.52, 100),   -- Rheinau
  ('49.53,8.56', 49.53, 8.56, 100),   -- Vogelstang Nord / Viernheim
  ('49.49,8.56', 49.49, 8.56, 100)    -- Wallstadt
on conflict (cell) do nothing;
