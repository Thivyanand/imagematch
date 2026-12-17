-- ImageMatch Phase 2 schema. Apply manually to a Supabase project after review.
-- All application table writes are performed by the trusted FastAPI service.
create extension if not exists pgcrypto;

create table public.profiles (
    id uuid primary key references auth.users(id) on delete cascade,
    role text not null default 'organizer' check (role in ('admin', 'organizer')),
    display_name text not null check (length(trim(display_name)) between 1 and 120),
    created_at timestamptz not null default now()
);
create table public.events (
    id uuid primary key default gen_random_uuid(),
    name text not null check (length(trim(name)) between 1 and 160),
    description text not null default '',
    status text not null default 'draft' check (status in ('draft', 'active', 'paused', 'completed')),
    starts_at timestamptz, ends_at timestamptz,
    max_attempts integer not null default 1 check (max_attempts between 1 and 100),
    reference_visibility text not null default 'hidden' check (reference_visibility in ('hidden', 'revealed')),
    created_by uuid not null references public.profiles(id) on delete restrict,
    created_at timestamptz not null default now(),
    check (ends_at is null or starts_at is null or ends_at > starts_at)
);
create table public.challenges (
    id uuid primary key default gen_random_uuid(),
    event_id uuid not null references public.events(id) on delete cascade,
    title text not null check (length(trim(title)) between 1 and 160),
    reference_image_path text not null,
    reference_image_hash text not null check (reference_image_hash ~ '^[0-9a-f]{64}$'),
    scoring_version text not null default 'phase1-v1', is_active boolean not null default true,
    created_at timestamptz not null default now(),
    unique (id, event_id)
);
create unique index one_active_challenge_per_event on public.challenges(event_id) where is_active;
create table public.participants (
    id uuid primary key default gen_random_uuid(),
    event_id uuid not null references public.events(id) on delete cascade,
    display_name text not null check (length(trim(display_name)) between 1 and 80),
    participant_code_hash text not null check (length(participant_code_hash) = 64),
    created_at timestamptz not null default now(),
    unique (event_id, participant_code_hash), unique (id, event_id)
);
create table public.submissions (
    id uuid primary key default gen_random_uuid(),
    event_id uuid not null references public.events(id) on delete cascade,
    challenge_id uuid not null,
    participant_id uuid not null,
    similarity_score numeric(6, 2) not null check (similarity_score between 0 and 100),
    phash_score numeric(6, 2) not null check (phash_score between 0 and 100),
    ssim_score numeric(6, 2) not null check (ssim_score between 0 and 100),
    orb_score numeric(6, 2) not null check (orb_score between 0 and 100),
    classification text not null,
    status text not null default 'pending' check (status in ('pending', 'verified', 'rejected')),
    scoring_version text not null, submitted_at timestamptz not null default now(),
    foreign key (participant_id, event_id) references public.participants(id, event_id) on delete cascade,
    foreign key (challenge_id, event_id) references public.challenges(id, event_id) on delete restrict
);
create table public.audit_logs (
    id uuid primary key default gen_random_uuid(),
    actor_id uuid references public.profiles(id) on delete set null,
    action text not null check (length(action) between 1 and 120),
    entity_type text not null check (length(entity_type) between 1 and 80),
    entity_id uuid, metadata jsonb not null default '{}'::jsonb, created_at timestamptz not null default now()
);

create index events_public_window_idx on public.events(status, starts_at, ends_at);
create index events_owner_idx on public.events(created_by, created_at desc);
create index participants_event_idx on public.participants(event_id, created_at);
create index submissions_attempts_idx on public.submissions(event_id, participant_id, submitted_at);
create index submissions_rank_idx on public.submissions(event_id, status, similarity_score desc, submitted_at asc, id asc);
create index audit_logs_entity_idx on public.audit_logs(entity_type, entity_id, created_at desc);

alter table public.profiles enable row level security;
alter table public.events enable row level security;
alter table public.challenges enable row level security;
alter table public.participants enable row level security;
alter table public.submissions enable row level security;
alter table public.audit_logs enable row level security;

-- Browser clients cannot read or write base tables. FastAPI verifies Supabase Auth
-- tokens and roles, then accesses the database using the server-only service role.
revoke all on public.profiles, public.events, public.challenges, public.participants,
    public.submissions, public.audit_logs from public, anon, authenticated;
grant all on public.profiles, public.events, public.challenges, public.participants,
    public.submissions, public.audit_logs to service_role;

-- Narrow owner-rights views are the only public read surface.
create view public.public_events with (security_barrier = true) as
select id, name, description, status, starts_at, ends_at, max_attempts, reference_visibility, created_at
from public.events where status in ('active', 'paused', 'completed');
create view public.public_challenges with (security_barrier = true) as
select c.id, c.event_id, c.title, (e.reference_visibility = 'revealed') as reference_revealed,
       c.created_at
from public.challenges c join public.events e on e.id = c.event_id
where c.is_active and e.status in ('active', 'paused', 'completed');
create view public.public_leaderboard with (security_barrier = true) as
with best as (
    select distinct on (s.event_id, s.participant_id)
        s.event_id, s.participant_id, s.similarity_score, s.classification, s.submitted_at, s.id
    from public.submissions s where s.status = 'verified'
    order by s.event_id, s.participant_id, s.similarity_score desc, s.submitted_at asc, s.id asc
)
select row_number() over (partition by b.event_id order by b.similarity_score desc, b.submitted_at asc, b.id asc)::integer as rank,
       b.event_id, p.display_name, b.similarity_score, b.classification, b.submitted_at
from best b join public.participants p on p.id = b.participant_id;
revoke all on public.public_events, public.public_challenges, public.public_leaderboard from public, authenticated;
grant select on public.public_events, public.public_challenges, public.public_leaderboard to anon, authenticated;

-- The reference image bucket is private; storage access is reserved for the backend.
insert into storage.buckets (id, name, public)
values ('reference-images', 'reference-images', false)
on conflict (id) do update set public = false;
drop policy if exists imagematch_reference_service_only on storage.objects;
create policy imagematch_reference_service_only on storage.objects
    for all to service_role using (bucket_id = 'reference-images')
    with check (bucket_id = 'reference-images');

-- Serialize each participant's attempts so concurrent requests cannot exceed the cap.
create or replace function public.record_competition_submission(
    p_event_id uuid, p_challenge_id uuid, p_participant_id uuid,
    p_similarity_score numeric, p_phash_score numeric, p_ssim_score numeric,
    p_orb_score numeric, p_classification text, p_scoring_version text
) returns uuid
language plpgsql security definer set search_path = pg_catalog
as $$
declare
    v_event public.events%rowtype;
    v_submission_id uuid;
    v_attempts integer;
begin
    perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(p_event_id::text || ':' || p_participant_id::text, 0));
    select * into v_event from public.events where id = p_event_id for share;
    if not found or v_event.status <> 'active'
       or (v_event.starts_at is not null and pg_catalog.now() < v_event.starts_at)
       or (v_event.ends_at is not null and pg_catalog.now() > v_event.ends_at) then
        raise exception using errcode = 'P0001', message = 'event_not_accepting_submissions';
    end if;
    if not exists (select 1 from public.challenges where id = p_challenge_id and event_id = p_event_id and is_active)
       or not exists (select 1 from public.participants where id = p_participant_id and event_id = p_event_id) then
        raise exception using errcode = 'P0001', message = 'invalid_submission_context';
    end if;
    select count(*) into v_attempts from public.submissions
      where event_id = p_event_id and participant_id = p_participant_id;
    if v_attempts >= v_event.max_attempts then
        raise exception using errcode = 'P0001', message = 'attempt_limit_reached';
    end if;
    if p_similarity_score not between 0 and 100 or p_phash_score not between 0 and 100
       or p_ssim_score not between 0 and 100 or p_orb_score not between 0 and 100 then
        raise exception using errcode = '22023', message = 'invalid_score';
    end if;
    insert into public.submissions(event_id, challenge_id, participant_id, similarity_score,
        phash_score, ssim_score, orb_score, classification, status, scoring_version)
    values (p_event_id, p_challenge_id, p_participant_id, p_similarity_score,
        p_phash_score, p_ssim_score, p_orb_score, p_classification, 'pending', p_scoring_version)
    returning id into v_submission_id;
    return v_submission_id;
end;
$$;
revoke all on function public.record_competition_submission(uuid, uuid, uuid, numeric, numeric, numeric, numeric, text, text) from public, anon, authenticated;
grant execute on function public.record_competition_submission(uuid, uuid, uuid, numeric, numeric, numeric, numeric, text, text) to service_role;
