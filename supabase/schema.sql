-- Nadlan survey – database schema for Supabase (Postgres). Safe to run again: everything is "if not exists".

-- ===== Deals (Israel Tax Authority, via GovMap / nadlan.gov.il) =====
create table if not exists public.deals (
  id          text primary key,             -- GovMap deal id, or a hash for manual imports
  deal_date   date        not null,
  price       bigint      not null,
  area        numeric(8,2),
  rooms       numeric(3,1),
  floor       smallint,
  floors      smallint,
  year_built  smallint,
  city        text        not null,
  hood        text,
  street      text,
  house_no    text,
  gush        text,                          -- "gush-helka-subhelka"
  prop_type   text,
  lat         double precision,
  lng         double precision,
  source      text,
  updated_at  timestamptz not null default now()
);
create index if not exists deals_city_date on public.deals (city, deal_date desc);
create index if not exists deals_city_hood on public.deals (city, hood);
create index if not exists deals_latlng    on public.deals (lat, lng) where lat is not null;

-- ===== Plans (Planning Administration XPLAN) =====
create table if not exists public.plans (
  id          text primary key,              -- plan number
  name        text,
  status      text,
  plan_type   text,
  units       numeric,
  area_dunam  numeric,
  url         text,
  city        text,
  min_lng double precision, min_lat double precision, max_lng double precision, max_lat double precision,
  geom        jsonb,                         -- GeoJSON geometry (WGS84)
  updated_at  timestamptz not null default now()
);
create index if not exists plans_bbox on public.plans (min_lng, max_lng, min_lat, max_lat);
create index if not exists plans_city on public.plans (city);

-- ===== Sync log =====
create table if not exists public.sync_runs (
  id          bigserial primary key,
  started_at  timestamptz not null default now(),
  finished_at timestamptz,
  cities      text[],
  deals_upserted integer default 0,
  plans_upserted integer default 0,
  ok          boolean,
  message     text
);

-- ===== Per-user data: neighbourhood profiles, survey templates, developer projects =====
create table if not exists public.user_data (
  user_id    uuid  not null default auth.uid(),
  kind       text  not null check (kind in ('profiles','templates','projects')),
  key        text  not null,
  body       jsonb not null,
  updated_at timestamptz not null default now(),
  primary key (user_id, kind, key)
);

-- ===== Row level security =====
-- Deals and plans: any signed-in user may read; only the sync job (service role, which bypasses RLS) writes.
alter table public.deals     enable row level security;
alter table public.plans     enable row level security;
alter table public.sync_runs enable row level security;
alter table public.user_data enable row level security;

do $$ begin
  if not exists (select 1 from pg_policies where tablename='deals' and policyname='deals_read') then
    create policy deals_read on public.deals for select to authenticated using (true); end if;
  if not exists (select 1 from pg_policies where tablename='plans' and policyname='plans_read') then
    create policy plans_read on public.plans for select to authenticated using (true); end if;
  if not exists (select 1 from pg_policies where tablename='sync_runs' and policyname='sync_read') then
    create policy sync_read on public.sync_runs for select to authenticated using (true); end if;
  if not exists (select 1 from pg_policies where tablename='user_data' and policyname='own_rows') then
    create policy own_rows on public.user_data for all to authenticated
      using (user_id = auth.uid()) with check (user_id = auth.uid()); end if;
end $$;

-- ===== Fast summary for the quick survey (runs inside the database) =====
create or replace function public.area_stats(p_city text, p_hood text default null, p_rooms numeric default null, p_months int default 12)
returns table (n bigint, mean_ppsqm numeric, median_ppsqm numeric, median_price numeric, last_deal date)
language sql stable security invoker as $$
  with ref as (select max(deal_date) d from public.deals where city = p_city),
  s as (
    select price, price / nullif(area,0) as pps, deal_date from public.deals, ref
    where city = p_city and (p_hood is null or hood = p_hood)
      and (p_rooms is null or rooms = p_rooms)
      and area > 15 and price > 100000
      and deal_date >= ref.d - make_interval(months => p_months)
  )
  select count(*), round(avg(pps)), round(percentile_cont(0.5) within group (order by pps)::numeric),
         round(percentile_cont(0.5) within group (order by price)::numeric), max(deal_date) from s;
$$;
grant execute on function public.area_stats(text,text,numeric,int) to authenticated;
