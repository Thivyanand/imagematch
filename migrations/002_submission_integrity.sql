-- Add request idempotency and replace the initial RPC with a stricter definition.
alter table public.submissions
    add column idempotency_key_hash text;
alter table public.submissions
    add column candidate_image_hash text;
alter table public.submissions
    add constraint submissions_idempotency_hash_check
    check (idempotency_key_hash is null or idempotency_key_hash ~ '^[0-9a-f]{64}$');
create unique index submissions_idempotency_idx
    on public.submissions(event_id, participant_id, idempotency_key_hash)
    where idempotency_key_hash is not null;
alter table public.submissions
    add constraint submissions_candidate_hash_check
    check (candidate_image_hash is null or candidate_image_hash ~ '^[0-9a-f]{64}$');
create unique index submissions_candidate_image_idx
    on public.submissions(event_id, participant_id, candidate_image_hash)
    where candidate_image_hash is not null;

drop function if exists public.record_competition_submission(uuid, uuid, uuid, numeric, numeric, numeric, numeric, text, text);

create function public.record_competition_submission(
    p_event_id uuid, p_challenge_id uuid, p_participant_id uuid,
    p_idempotency_key_hash text, p_candidate_image_hash text,
    p_similarity_score numeric, p_phash_score numeric, p_ssim_score numeric,
    p_orb_score numeric, p_classification text, p_scoring_version text
) returns uuid
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    v_event public.events%rowtype;
    v_submission_id uuid;
    v_attempts integer;
begin
    perform pg_catalog.pg_advisory_xact_lock(
        pg_catalog.hashtextextended(p_event_id::text || ':' || p_participant_id::text, 0)
    );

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
    if p_idempotency_key_hash is null or p_idempotency_key_hash !~ '^[0-9a-f]{64}$' then
        raise exception using errcode = '22023', message = 'invalid_idempotency_key';
    end if;
    if p_candidate_image_hash is null or p_candidate_image_hash !~ '^[0-9a-f]{64}$' then
        raise exception using errcode = '22023', message = 'invalid_candidate_image_hash';
    end if;
    if exists (select 1 from public.submissions where event_id = p_event_id
               and participant_id = p_participant_id and idempotency_key_hash = p_idempotency_key_hash) then
        raise exception using errcode = 'P0001', message = 'duplicate_submission_replay';
    end if;
    if exists (select 1 from public.submissions where event_id = p_event_id
               and participant_id = p_participant_id and candidate_image_hash = p_candidate_image_hash) then
        raise exception using errcode = 'P0001', message = 'duplicate_submission_image';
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

    insert into public.submissions(event_id, challenge_id, participant_id, idempotency_key_hash, candidate_image_hash,
        similarity_score, phash_score, ssim_score, orb_score, classification, status, scoring_version)
    values (p_event_id, p_challenge_id, p_participant_id, p_idempotency_key_hash, p_candidate_image_hash,
        p_similarity_score, p_phash_score, p_ssim_score, p_orb_score, p_classification, 'pending', p_scoring_version)
    returning id into v_submission_id;
    return v_submission_id;
end;
$$;
revoke all on function public.record_competition_submission(uuid, uuid, uuid, text, text, numeric, numeric, numeric, numeric, text, text) from public, anon, authenticated;
grant execute on function public.record_competition_submission(uuid, uuid, uuid, text, text, numeric, numeric, numeric, numeric, text, text) to service_role;

-- Replace a challenge atomically so a failed insert cannot deactivate the prior one.
create function public.replace_event_challenge(
    p_event_id uuid, p_title text, p_reference_image_path text,
    p_reference_image_hash text, p_scoring_version text
) returns uuid
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    v_status text;
    v_challenge_id uuid;
begin
    select status into v_status from public.events where id = p_event_id for update;
    if not found then
        raise exception using errcode = 'P0001', message = 'event_not_found';
    end if;
    if v_status = 'active' then
        raise exception using errcode = 'P0001', message = 'active_event_reference_locked';
    end if;
    if p_reference_image_hash !~ '^[0-9a-f]{64}$' then
        raise exception using errcode = '22023', message = 'invalid_reference_image_hash';
    end if;
    update public.challenges set is_active = false where event_id = p_event_id and is_active;
    insert into public.challenges(event_id, title, reference_image_path, reference_image_hash, scoring_version, is_active)
    values (p_event_id, p_title, p_reference_image_path, p_reference_image_hash, p_scoring_version, true)
    returning id into v_challenge_id;
    return v_challenge_id;
end;
$$;
revoke all on function public.replace_event_challenge(uuid, text, text, text, text) from public, anon, authenticated;
grant execute on function public.replace_event_challenge(uuid, text, text, text, text) to service_role;
