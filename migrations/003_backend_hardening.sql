-- Shared request quotas, transactional administrative audit records, and a
-- durable private-storage cleanup outbox. Apply after migrations 001 and 002.

create table public.rate_limit_buckets (
    bucket_hash text primary key check (bucket_hash ~ '^[0-9a-f]{64}$'),
    window_started_at timestamptz not null,
    request_count integer not null check (request_count > 0),
    last_seen_at timestamptz not null
);
create index rate_limit_last_seen_idx on public.rate_limit_buckets(last_seen_at);
alter table public.rate_limit_buckets enable row level security;
revoke all on public.rate_limit_buckets from public, anon, authenticated;
grant all on public.rate_limit_buckets to service_role;

create function public.consume_rate_limit(p_bucket_hash text, p_limit integer, p_window_seconds integer)
returns boolean
language plpgsql security definer set search_path = pg_catalog
as $$
declare
    v_now timestamptz := pg_catalog.clock_timestamp();
    v_count integer;
begin
    if p_bucket_hash !~ '^[0-9a-f]{64}$' or p_limit < 1 or p_limit > 10000
       or p_window_seconds < 1 or p_window_seconds > 86400 then
        raise exception using errcode = '22023', message = 'invalid_rate_limit_arguments';
    end if;
    insert into public.rate_limit_buckets(bucket_hash, window_started_at, request_count, last_seen_at)
    values (p_bucket_hash, v_now, 1, v_now)
    on conflict (bucket_hash) do update set
        window_started_at = case
            when public.rate_limit_buckets.window_started_at + p_window_seconds * interval '1 second' <= v_now then v_now
            else public.rate_limit_buckets.window_started_at end,
        request_count = case
            when public.rate_limit_buckets.window_started_at + p_window_seconds * interval '1 second' <= v_now then 1
            when public.rate_limit_buckets.request_count < p_limit then public.rate_limit_buckets.request_count + 1
            else p_limit + 1 end,
        last_seen_at = v_now
    returning request_count into v_count;

    if pg_catalog.random() < 0.02 then
        delete from public.rate_limit_buckets where last_seen_at < v_now - interval '2 days';
    end if;
    return v_count <= p_limit;
end;
$$;
revoke all on function public.consume_rate_limit(text, integer, integer) from public, anon, authenticated;
grant execute on function public.consume_rate_limit(text, integer, integer) to service_role;

create table public.reference_cleanup_jobs (
    id uuid primary key default gen_random_uuid(),
    event_id uuid not null,
    object_path text not null,
    state text not null check (state in ('staged', 'pending', 'completed', 'cancelled')),
    attempts integer not null default 0 check (attempts >= 0),
    created_at timestamptz not null default now(),
    claimed_until timestamptz,
    completed_at timestamptz,
    unique (event_id, object_path)
);
create index reference_cleanup_pending_idx on public.reference_cleanup_jobs(state, claimed_until, created_at);
alter table public.reference_cleanup_jobs enable row level security;
revoke all on public.reference_cleanup_jobs from public, anon, authenticated;
grant all on public.reference_cleanup_jobs to service_role;

create function public.create_event_with_audit(
    p_actor_id uuid, p_name text, p_description text, p_starts_at timestamptz,
    p_ends_at timestamptz, p_max_attempts integer
) returns public.events
language plpgsql security definer set search_path = pg_catalog
as $$
declare
    v_event public.events%rowtype;
begin
    if not exists (select 1 from public.profiles where id = p_actor_id and role in ('admin','organizer')) then
        raise exception using errcode = '42501', message = 'organizer_required';
    end if;
    insert into public.events(name, description, starts_at, ends_at, max_attempts, created_by)
    values (pg_catalog.btrim(p_name), p_description, p_starts_at, p_ends_at, p_max_attempts, p_actor_id)
    returning * into v_event;
    insert into public.audit_logs(actor_id, action, entity_type, entity_id, metadata)
    values (p_actor_id, 'event.created', 'event', v_event.id, pg_catalog.jsonb_build_object('name', v_event.name));
    return v_event;
end;
$$;
revoke all on function public.create_event_with_audit(uuid, text, text, timestamptz, timestamptz, integer) from public, anon, authenticated;
grant execute on function public.create_event_with_audit(uuid, text, text, timestamptz, timestamptz, integer) to service_role;

create function public.update_event_with_audit(p_actor_id uuid, p_event_id uuid, p_changes jsonb)
returns public.events
language plpgsql security definer set search_path = pg_catalog
as $$
declare
    v_event public.events%rowtype;
    v_role text;
    v_fields jsonb;
begin
    select role into v_role from public.profiles where id = p_actor_id;
    select * into v_event from public.events where id = p_event_id for update;
    if not found then raise exception using errcode = 'P0002', message = 'event_not_found'; end if;
    if coalesce(v_role, '') not in ('admin','organizer') or (v_role <> 'admin' and v_event.created_by <> p_actor_id) then
        raise exception using errcode = '42501', message = 'event_access_denied';
    end if;
    if p_changes is null or pg_catalog.jsonb_typeof(p_changes) <> 'object' or p_changes = '{}'::jsonb
       or exists (select 1 from pg_catalog.jsonb_object_keys(p_changes) as keys(key_name)
                  where key_name not in ('name','description','starts_at','ends_at','max_attempts','status','reference_visibility')) then
        raise exception using errcode = '22023', message = 'invalid_event_changes';
    end if;
    update public.events set
        name = case when p_changes ? 'name' then pg_catalog.btrim(p_changes->>'name') else name end,
        description = case when p_changes ? 'description' then p_changes->>'description' else description end,
        starts_at = case when p_changes ? 'starts_at' then (p_changes->>'starts_at')::timestamptz else starts_at end,
        ends_at = case when p_changes ? 'ends_at' then (p_changes->>'ends_at')::timestamptz else ends_at end,
        max_attempts = case when p_changes ? 'max_attempts' then (p_changes->>'max_attempts')::integer else max_attempts end,
        status = case when p_changes ? 'status' then p_changes->>'status' else status end,
        reference_visibility = case when p_changes ? 'reference_visibility' then p_changes->>'reference_visibility' else reference_visibility end
    where id = p_event_id returning * into v_event;
    if v_event.status = 'active' and not exists (select 1 from public.challenges where event_id = p_event_id and is_active) then
        raise exception using errcode = 'P0001', message = 'active_event_requires_challenge';
    end if;
    select pg_catalog.jsonb_agg(k order by k) into v_fields from pg_catalog.jsonb_object_keys(p_changes) as fields(k);
    insert into public.audit_logs(actor_id, action, entity_type, entity_id, metadata)
    values (p_actor_id, 'event.updated', 'event', p_event_id, pg_catalog.jsonb_build_object('fields', v_fields));
    return v_event;
end;
$$;
revoke all on function public.update_event_with_audit(uuid, uuid, jsonb) from public, anon, authenticated;
grant execute on function public.update_event_with_audit(uuid, uuid, jsonb) to service_role;

create function public.moderate_submission_with_audit(p_actor_id uuid, p_event_id uuid, p_submission_id uuid, p_status text)
returns public.submissions
language plpgsql security definer set search_path = pg_catalog
as $$
declare
    v_submission public.submissions%rowtype;
    v_role text;
    v_owner uuid;
begin
    select role into v_role from public.profiles where id = p_actor_id;
    select created_by into v_owner from public.events where id = p_event_id;
    if coalesce(v_role, '') not in ('admin','organizer') or (v_role <> 'admin' and v_owner is distinct from p_actor_id) then
        raise exception using errcode = '42501', message = 'event_access_denied';
    end if;
    if p_status not in ('verified','rejected') then
        raise exception using errcode = '22023', message = 'invalid_moderation_status';
    end if;
    update public.submissions set status = p_status
    where event_id = p_event_id and id = p_submission_id and status = 'pending'
    returning * into v_submission;
    if not found then raise exception using errcode = 'P0002', message = 'pending_submission_not_found'; end if;
    insert into public.audit_logs(actor_id, action, entity_type, entity_id, metadata)
    values (p_actor_id, 'submission.' || p_status, 'submission', p_submission_id, pg_catalog.jsonb_build_object('event_id', p_event_id));
    return v_submission;
end;
$$;
revoke all on function public.moderate_submission_with_audit(uuid, uuid, uuid, text) from public, anon, authenticated;
grant execute on function public.moderate_submission_with_audit(uuid, uuid, uuid, text) to service_role;

create function public.schedule_reference_upload(p_actor_id uuid, p_event_id uuid, p_object_path text)
returns uuid
language plpgsql security definer set search_path = pg_catalog
as $$
declare
    v_role text;
    v_owner uuid;
    v_status text;
    v_job_id uuid;
begin
    select role into v_role from public.profiles where id = p_actor_id;
    select created_by, status into v_owner, v_status from public.events where id = p_event_id;
    if not found then raise exception using errcode = 'P0002', message = 'event_not_found'; end if;
    if coalesce(v_role, '') not in ('admin','organizer') or (v_role <> 'admin' and v_owner is distinct from p_actor_id) then
        raise exception using errcode = '42501', message = 'event_access_denied';
    end if;
    if v_status = 'active' then raise exception using errcode = 'P0001', message = 'active_event_reference_locked'; end if;
    if p_object_path !~ ('^' || p_event_id::text || '/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.(jpg|png|webp)$') then
        raise exception using errcode = '22023', message = 'invalid_reference_object_path';
    end if;
    insert into public.reference_cleanup_jobs(event_id, object_path, state)
    values (p_event_id, p_object_path, 'staged') returning id into v_job_id;
    return v_job_id;
end;
$$;
revoke all on function public.schedule_reference_upload(uuid, uuid, text) from public, anon, authenticated;
grant execute on function public.schedule_reference_upload(uuid, uuid, text) to service_role;

drop function public.replace_event_challenge(uuid, text, text, text, text);
create function public.replace_event_challenge(
    p_actor_id uuid, p_event_id uuid, p_upload_job_id uuid, p_title text,
    p_reference_image_path text, p_reference_image_hash text, p_scoring_version text
) returns jsonb
language plpgsql security definer set search_path = pg_catalog
as $$
declare
    v_role text;
    v_event public.events%rowtype;
    v_job public.reference_cleanup_jobs%rowtype;
    v_old_path text;
    v_challenge_id uuid;
begin
    select role into v_role from public.profiles where id = p_actor_id;
    select * into v_event from public.events where id = p_event_id for update;
    if not found then raise exception using errcode = 'P0002', message = 'event_not_found'; end if;
    if coalesce(v_role, '') not in ('admin','organizer') or (v_role <> 'admin' and v_event.created_by is distinct from p_actor_id) then
        raise exception using errcode = '42501', message = 'event_access_denied';
    end if;
    if v_event.status = 'active' then raise exception using errcode = 'P0001', message = 'active_event_reference_locked'; end if;
    select * into v_job from public.reference_cleanup_jobs where id = p_upload_job_id and event_id = p_event_id for update;
    if not found or v_job.state <> 'staged' or v_job.object_path <> p_reference_image_path then
        raise exception using errcode = 'P0001', message = 'reference_upload_intent_invalid';
    end if;
    if p_reference_image_hash !~ '^[0-9a-f]{64}$' then raise exception using errcode = '22023', message = 'invalid_reference_image_hash'; end if;
    select reference_image_path into v_old_path from public.challenges where event_id = p_event_id and is_active for update;
    update public.challenges set is_active = false where event_id = p_event_id and is_active;
    insert into public.challenges(event_id, title, reference_image_path, reference_image_hash, scoring_version, is_active)
    values (p_event_id, p_title, p_reference_image_path, p_reference_image_hash, p_scoring_version, true)
    returning id into v_challenge_id;
    update public.reference_cleanup_jobs set state = 'completed', completed_at = pg_catalog.clock_timestamp()
      where id = p_upload_job_id;
    if v_old_path is not null and v_old_path <> p_reference_image_path then
        insert into public.reference_cleanup_jobs(event_id, object_path, state)
        values (p_event_id, v_old_path, 'pending') on conflict (event_id, object_path) do nothing;
    end if;
    insert into public.audit_logs(actor_id, action, entity_type, entity_id, metadata)
    values (p_actor_id, 'reference.replaced', 'challenge', v_challenge_id, pg_catalog.jsonb_build_object('event_id', p_event_id));
    return pg_catalog.jsonb_build_object('id', v_challenge_id, 'event_id', p_event_id, 'title', p_title);
end;
$$;
revoke all on function public.replace_event_challenge(uuid, uuid, uuid, text, text, text, text) from public, anon, authenticated;
grant execute on function public.replace_event_challenge(uuid, uuid, uuid, text, text, text, text) to service_role;

create function public.orphan_reference_upload(p_actor_id uuid, p_event_id uuid, p_job_id uuid)
returns void
language plpgsql security definer set search_path = pg_catalog
as $$
declare v_role text; v_owner uuid;
begin
    select role into v_role from public.profiles where id = p_actor_id;
    select created_by into v_owner from public.events where id = p_event_id;
    if coalesce(v_role, '') not in ('admin','organizer') or (v_role <> 'admin' and v_owner is distinct from p_actor_id) then
        raise exception using errcode = '42501', message = 'event_access_denied';
    end if;
    update public.reference_cleanup_jobs set state = 'pending', claimed_until = null
    where id = p_job_id and event_id = p_event_id and state = 'staged'
      and not exists (select 1 from public.challenges c where c.reference_image_path = reference_cleanup_jobs.object_path);
end;
$$;
revoke all on function public.orphan_reference_upload(uuid, uuid, uuid) from public, anon, authenticated;
grant execute on function public.orphan_reference_upload(uuid, uuid, uuid) to service_role;

create function public.remove_event_reference(p_actor_id uuid, p_event_id uuid)
returns boolean
language plpgsql security definer set search_path = pg_catalog
as $$
declare v_role text; v_event public.events%rowtype; v_path text;
begin
    select role into v_role from public.profiles where id = p_actor_id;
    select * into v_event from public.events where id = p_event_id for update;
    if not found then raise exception using errcode = 'P0002', message = 'event_not_found'; end if;
    if coalesce(v_role, '') not in ('admin','organizer') or (v_role <> 'admin' and v_event.created_by is distinct from p_actor_id) then
        raise exception using errcode = '42501', message = 'event_access_denied';
    end if;
    if v_event.status = 'active' then raise exception using errcode = 'P0001', message = 'pause_event_before_reference_removal'; end if;
    update public.challenges set is_active = false where event_id = p_event_id and is_active returning reference_image_path into v_path;
    if v_path is null then return false; end if;
    insert into public.reference_cleanup_jobs(event_id, object_path, state)
    values (p_event_id, v_path, 'pending') on conflict (event_id, object_path) do nothing;
    insert into public.audit_logs(actor_id, action, entity_type, entity_id, metadata)
    values (p_actor_id, 'reference.removed', 'event', p_event_id, '{}'::jsonb);
    return true;
end;
$$;
revoke all on function public.remove_event_reference(uuid, uuid) from public, anon, authenticated;
grant execute on function public.remove_event_reference(uuid, uuid) to service_role;

create function public.claim_reference_cleanup(p_event_id uuid default null, p_batch_size integer default 20)
returns table(id uuid, event_id uuid, object_path text)
language plpgsql security definer set search_path = pg_catalog
as $$
begin
    if p_batch_size < 1 or p_batch_size > 100 then raise exception using errcode = '22023', message = 'invalid_batch_size'; end if;
    update public.reference_cleanup_jobs set state = 'pending'
      where state = 'staged' and created_at < pg_catalog.clock_timestamp() - interval '15 minutes'
        and (p_event_id is null or reference_cleanup_jobs.event_id = p_event_id);
    return query
    with picked as (
        select j.id from public.reference_cleanup_jobs j
        where j.state = 'pending' and (j.claimed_until is null or j.claimed_until < pg_catalog.clock_timestamp())
          and (p_event_id is null or j.event_id = p_event_id)
        order by j.created_at for update skip locked limit p_batch_size
    )
    update public.reference_cleanup_jobs j
      set claimed_until = pg_catalog.clock_timestamp() + interval '5 minutes', attempts = j.attempts + 1
      from picked where j.id = picked.id
      returning j.id, j.event_id, j.object_path;
end;
$$;
revoke all on function public.claim_reference_cleanup(uuid, integer) from public, anon, authenticated;
grant execute on function public.claim_reference_cleanup(uuid, integer) to service_role;

create function public.complete_reference_cleanup(p_job_id uuid)
returns void
language plpgsql security definer set search_path = pg_catalog
as $$
begin
    update public.reference_cleanup_jobs set state = 'completed', completed_at = pg_catalog.clock_timestamp(), claimed_until = null
    where id = p_job_id and state = 'pending';
end;
$$;
revoke all on function public.complete_reference_cleanup(uuid) from public, anon, authenticated;
grant execute on function public.complete_reference_cleanup(uuid) to service_role;
