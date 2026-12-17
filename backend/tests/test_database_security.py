from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import database


def test_missing_bearer_token_is_rejected_before_database_access(monkeypatch):
    def unexpected_database_call():
        raise AssertionError("database must not be accessed without a bearer token")

    monkeypatch.setattr(database, "get_database", unexpected_database_call)
    with pytest.raises(HTTPException) as error:
        database.require_organizer(None)
    assert error.value.status_code == 401


def test_supabase_configuration_failure_fails_closed(monkeypatch):
    class MissingSettings:
        supabase_url = ""
        supabase_service_role_key = ""

    monkeypatch.setattr(database, "get_settings", lambda: MissingSettings())
    with pytest.raises(database.SupabaseNotConfigured):
        database.get_database()


def test_protected_dependency_reports_missing_configuration(monkeypatch):
    class MissingSettings:
        supabase_url = ""
        supabase_service_role_key = ""

    monkeypatch.setattr(database, "get_settings", lambda: MissingSettings())
    with pytest.raises(HTTPException) as error:
        database.require_organizer("Bearer token")
    assert error.value.status_code == 503


def test_invalid_access_token_is_rejected_without_provider_details(monkeypatch):
    class AuthFailure(Exception):
        status = 401

    class FakeAuth:
        def get_user(self, _token):
            raise AuthFailure("private provider response details")

    monkeypatch.setattr(database, "get_database", lambda: SimpleNamespace(auth=FakeAuth()))
    with pytest.raises(HTTPException) as error:
        database.require_organizer("Bearer bad-token")
    assert error.value.status_code == 401
    assert "private provider" not in error.value.detail


def test_auth_provider_outage_is_reported_as_unavailable(monkeypatch):
    class FakeAuth:
        def get_user(self, _token):
            raise RuntimeError("private provider response details")

    monkeypatch.setattr(database, "get_database", lambda: SimpleNamespace(auth=FakeAuth()))
    with pytest.raises(HTTPException) as error:
        database.require_organizer("Bearer token")
    assert error.value.status_code == 503


def test_unprivileged_profile_is_denied(monkeypatch):
    class Query:
        def select(self, *_): return self
        def eq(self, *_): return self
        def maybe_single(self): return self
        def execute(self): return SimpleNamespace(data={"id": "user-1", "role": "participant", "display_name": "Guest"})

    class FakeClient:
        auth = SimpleNamespace(get_user=lambda token: SimpleNamespace(user=SimpleNamespace(id="user-1")))
        def table(self, _): return Query()

    monkeypatch.setattr(database, "get_database", lambda: FakeClient())
    with pytest.raises(HTTPException) as error:
        database.require_organizer("Bearer valid-looking-token")
    assert error.value.status_code == 403


def test_migration_limits_public_access_and_serializes_attempts():
    migration = Path(__file__).parents[2] / "migrations" / "001_competition_schema.sql"
    sql = migration.read_text().lower()
    assert sql.count("enable row level security") == 6
    assert "from public, anon, authenticated" in sql
    assert "create view public.public_leaderboard" in sql
    assert "participant_code_hash" not in sql.split("create view public.public_leaderboard", 1)[1].split("-- the reference image bucket", 1)[0]
    assert "pg_advisory_xact_lock" in sql
    assert "attempt_limit_reached" in sql
    assert "with (security_barrier = true)" in sql


def test_submission_integrity_migration_locks_down_rpc_and_prevents_replays():
    migration = Path(__file__).parents[2] / "migrations" / "002_submission_integrity.sql"
    sql = migration.read_text().lower()
    assert "security definer" in sql
    assert "set search_path = pg_catalog" in sql
    assert "revoke all on function" in sql and "from public, anon, authenticated" in sql
    assert "to service_role" in sql
    assert "pg_catalog.pg_advisory_xact_lock" in sql
    assert "unique index submissions_idempotency_idx" in sql
    assert "unique index submissions_candidate_image_idx" in sql
    assert "duplicate_submission_replay" in sql
    assert "create function public.replace_event_challenge" in sql
    assert "active_event_reference_locked" in sql
    assert "grant execute on function public.replace_event_challenge" in sql
