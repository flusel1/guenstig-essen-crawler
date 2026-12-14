-- Neue Region (Stand 13.12.2026), einmal im Supabase SQL Editor ausführen:
-- Ludwigshafen am Rhein. Vier kleine Kreise, die nur links vom Rhein liegen,
-- damit Mannheim (Baden-Württemberg) nicht mit abgefragt wird.
-- Mehrfaches Ausführen schadet nicht.
insert into regions (name, lat, lng, radius_km) values
  ('Ludwigshafen Mitte',      49.4780, 8.4120, 2.8),
  ('Ludwigshafen Nord',       49.5220, 8.3980, 3),
  ('Ludwigshafen West',       49.4780, 8.3550, 3.2),
  ('Ludwigshafen Süd',        49.4430, 8.4000, 3)
on conflict (name) do update
  set lat = excluded.lat, lng = excluded.lng, radius_km = excluded.radius_km;

-- Startgebiete für den täglichen kostenlosen Crawler (je 1 km Umkreis).
insert into crawl_areas (cell, lat, lng, requests) values
  ('49.48,8.44', 49.48, 8.44, 100),   -- Ludwigshafen Mitte
  ('49.49,8.43', 49.49, 8.43, 100),   -- Hemshof / Nord
  ('49.47,8.43', 49.47, 8.43, 100),   -- Süd
  ('49.50,8.41', 49.50, 8.41, 100),   -- Friesenheim
  ('49.52,8.40', 49.52, 8.40, 100),   -- Oppau / Edigheim
  ('49.49,8.37', 49.49, 8.37, 100),   -- Oggersheim
  ('49.47,8.32', 49.47, 8.32, 100),   -- Ruchheim
  ('49.45,8.37', 49.45, 8.37, 100),   -- Maudach
  ('49.46,8.42', 49.46, 8.42, 100),   -- Mundenheim
  ('49.44,8.42', 49.44, 8.42, 100)    -- Rheingönheim
on conflict (cell) do nothing;
