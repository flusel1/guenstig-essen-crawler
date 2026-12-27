-- Günstig essen: Datenbank-Schema für Supabase
-- Einmalig im Supabase-Dashboard unter "SQL Editor" einfügen und "Run" klicken.

create table if not exists restaurants (
  id          text primary key,          -- z. B. osm-node-123
  name        text not null,
  lat         double precision not null,
  lng         double precision not null,
  address     text default '',
  phone       text default '',
  website     text default '',
  hours       jsonb default '{}'::jsonb, -- {"1": [["11:00","22:00"]], ...} aus OpenStreetMap
  web_hours   jsonb,                     -- dasselbe von der Webseite (null = noch nicht gesucht)
  checked_at  timestamptz,
  fingerprint jsonb default '{}'::jsonb  -- erkennt unveränderte Speisekarten
);
create index if not exists restaurants_lat_lng on restaurants (lat, lng);
alter table restaurants add column if not exists web_hours jsonb;
alter table restaurants add column if not exists google_place_id text;        -- Google-Kennung, '' = kein Treffer
alter table restaurants add column if not exists google_checked_at timestamptz;

create table if not exists dishes (
  id            bigint generated always as identity primary key,
  restaurant_id text not null references restaurants(id) on delete cascade,
  name          text not null,
  price         numeric(6,2) not null,
  category      text default 'Sonstiges',
  vegetarian    boolean default false,
  days          int[] default '{}',
  time_from     text,
  time_to       text,
  valid_from    date,
  valid_to      date,
  special       text,
  source        text,
  checked       date,
  name_en       text,                    -- englischer Name (Crawler übersetzt über Groq)
  special_en    text,
  kind          text                     -- Kategorie: pizza, pasta, burger, ... (Crawler)
);
create index if not exists dishes_restaurant on dishes (restaurant_id);
alter table dishes add column if not exists name_en text;
alter table dishes add column if not exists special_en text;
alter table dishes add column if not exists kind text;

-- Gebiete (ca. 1 x 1 km), in denen die App genutzt wurde. Der Crawler
-- arbeitet die meistgefragten zuerst ab.
create table if not exists crawl_areas (
  cell            text primary key,      -- gerundete Koordinaten "48.14,11.58"
  lat             double precision not null,
  lng             double precision not null,
  requests        int default 1,
  last_request    timestamptz default now(),
  last_crawled_at timestamptz
);

-- Städte, die der Crawler abdeckt. Weitere Stadt = eine Zeile hinzufügen.
create table if not exists regions (
  name      text primary key,
  lat       double precision not null,
  lng       double precision not null,
  radius_km double precision not null
);
insert into regions (name, lat, lng, radius_km) values
  ('München', 48.1374, 11.5755, 17),  -- ganzes Stadtgebiet inkl. Aubing, Lochhausen, Freiham
  ('Köln',    50.9375,  6.9603, 10),
  ('Landkreis Fürstenfeldbruck', 48.2100, 11.2600, 15),
  -- Dachau: ein Kreis um den ganzen Landkreis; Starnberg: zwei Kreise.
  ('Landkreis Dachau', 48.3160, 11.3435, 17.9),
  ('Landkreis Starnberg Nord', 48.0347, 11.2848, 13.6),
  ('Landkreis Starnberg Süd',  47.8961, 11.3007, 8.9),
  ('Nürnberg', 49.4539, 11.0775, 12),
  ('Fürth',    49.4776, 10.9890,  8),
  ('Berlin',   52.5200, 13.4050, 22),
  ('Hamburg',  53.5511,  9.9937, 17),
  ('Frankfurt', 50.1106, 8.6821, 13),  -- Römer, ganzes Stadtgebiet
  ('Kassel', 51.3100, 9.4600, 9),  -- ganzes Stadtgebiet samt nahem Umland
  -- Speyer + Rhein-Pfalz-Kreis: mehrere kleine Kreise, damit Ludwigshafen-Mitte
  -- und Mannheim nicht mit abgefragt werden (Frankenthal liegt im Nord-Kreis).
  ('Speyer',                  49.3120, 8.4050, 6),
  ('Rhein-Pfalz-Kreis Süd',   49.3900, 8.3600, 6.5),
  ('Rhein-Pfalz-Kreis Mitte', 49.4570, 8.2900, 5),
  ('Rhein-Pfalz-Kreis Nord',  49.5550, 8.3180, 6),
  ('Rhein-Pfalz-Kreis Ost',   49.4050, 8.4600, 5),
  -- Ludwigshafen: vier kleine Kreise links vom Rhein, Mannheim ist eine eigene Region.
  ('Ludwigshafen Mitte',      49.4780, 8.4120, 2.8),
  ('Ludwigshafen Nord',       49.5220, 8.3980, 3),
  ('Ludwigshafen West',       49.4780, 8.3550, 3.2),
  ('Ludwigshafen Süd',        49.4430, 8.4000, 3),
  -- Mannheim: zwei Kreise über das ganze Stadtgebiet.
  ('Mannheim Nord',           49.5425, 8.4641, 5.6),
  ('Mannheim Süd',            49.4700, 8.5274, 7)
on conflict (name) do nothing;

alter table regions enable row level security;
drop policy if exists "lesen" on regions;
create policy "lesen" on regions for select using (true);

alter table restaurants enable row level security;
alter table dishes enable row level security;
alter table crawl_areas enable row level security;
-- Lesen darf jeder (die Daten sind öffentlich), schreiben nur der Crawler
-- mit dem geheimen Service-Schlüssel.
drop policy if exists "lesen" on restaurants;
create policy "lesen" on restaurants for select using (true);
drop policy if exists "lesen" on dishes;
create policy "lesen" on dishes for select using (true);

-- Von der App aufgerufen: liefert Restaurants mit Gerichten im Umkreis und
-- merkt sich das Gebiet für den Crawler. Der Standort selbst wird nicht
-- gespeichert, nur die auf ca. 1 km gerundete Rasterzelle.
create or replace function nearby(p_lat double precision, p_lng double precision, p_radius_m int default 500)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  r_deg double precision := least(p_radius_m, 5000) / 111320.0;
  cell_lat double precision := round(p_lat::numeric, 2);
  cell_lng double precision := round(p_lng::numeric, 2);
  result jsonb;
begin
  -- Nur Gebiete in abgedeckten Städten vormerken.
  if exists (
    select 1 from regions g
    where 2 * 6371 * asin(sqrt(
            power(sin(radians(p_lat - g.lat) / 2), 2) +
            cos(radians(g.lat)) * cos(radians(p_lat)) * power(sin(radians(p_lng - g.lng) / 2), 2)
          )) <= g.radius_km
  ) then
    insert into crawl_areas (cell, lat, lng)
    values (cell_lat || ',' || cell_lng, cell_lat, cell_lng)
    on conflict (cell) do update
      set requests = crawl_areas.requests + 1, last_request = now();
  end if;

  select coalesce(jsonb_agg(x), '[]'::jsonb) into result from (
    select r.id, r.name, r.lat, r.lng, r.address, r.phone, r.website,
           -- Öffnungszeiten aus OpenStreetMap, sonst die von der Webseite
           case when coalesce(r.hours, '{}'::jsonb) = '{}'::jsonb
                then coalesce(r.web_hours, '{}'::jsonb) else r.hours end as hours,
           r.checked_at,
           -- Google-Kennung für Karte/Foto (Crawler sucht sie einmal, '' = kein Treffer)
           nullif(r.google_place_id, '') as place_id,
           (select coalesce(jsonb_agg(jsonb_build_object(
              'restaurantId', d.restaurant_id, 'name', d.name, 'price', d.price,
              'category', d.category, 'vegetarian', d.vegetarian, 'days', d.days,
              'from', d.time_from, 'to', d.time_to,
              'validFrom', d.valid_from, 'validTo', d.valid_to,
              'special', d.special, 'checked', d.checked,
              'nameEn', d.name_en, 'specialEn', d.special_en, 'kind', d.kind)), '[]'::jsonb)
            from dishes d where d.restaurant_id = r.id) as dishes
    from restaurants r
    where r.lat between p_lat - r_deg and p_lat + r_deg
      and r.lng between p_lng - r_deg / cos(radians(p_lat)) and p_lng + r_deg / cos(radians(p_lat))
      and exists (select 1 from dishes d where d.restaurant_id = r.id)
  ) x;
  return result;
end;
$$;

grant execute on function nearby(double precision, double precision, int) to anon;

-- Zugriffsrechte (neuere Supabase-Projekte vergeben diese nicht automatisch).
grant usage on schema public to anon, authenticated, service_role;
grant select on table restaurants, dishes, regions to anon, authenticated;
grant select, insert, update, delete on table restaurants, dishes, crawl_areas, regions to service_role;
grant usage, select on all sequences in schema public to service_role;
grant execute on function nearby(double precision, double precision, int) to anon, authenticated;

-- Startgebiete: Stadtzentren von München und Köln.
insert into crawl_areas (cell, lat, lng, requests) values
  ('48.14,11.58', 48.14, 11.58, 100),
  ('50.94,6.96',  50.94,  6.96, 100),
  ('48.18,11.25', 48.18, 11.25, 100)   -- Fürstenfeldbruck Zentrum
on conflict (cell) do nothing;
