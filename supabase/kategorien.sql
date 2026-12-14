-- Günstig essen: Kategorien für Gerichte (Pizza, Pasta, Burger, ...), Dezember 2026
-- Einmalig im Supabase-Dashboard unter "SQL Editor" einfügen und "Run" klicken.
-- Legt die Spalte kind an (füllt der Crawler kostenlos: Stichwörter, sonst Groq)
-- und liefert sie an die App. Mehrfaches Ausführen schadet nicht.
-- Enthält auch die Spalten aus englisch.sql, falls die noch fehlen.

alter table restaurants add column if not exists web_hours jsonb;
alter table dishes add column if not exists name_en text;
alter table dishes add column if not exists special_en text;
alter table dishes add column if not exists kind text;
create index if not exists dishes_kind_null on dishes (id) where kind is null;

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

grant execute on function nearby(double precision, double precision, int) to anon, authenticated;
