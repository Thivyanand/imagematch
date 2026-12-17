import asyncio
from io import BytesIO
from pathlib import Path
import struct
import zlib
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from PIL import Image

from app.config import Settings
from app.database import enforce_shared_rate_limit
from app.events.repository import SupabaseCompetitionRepository
from app.image_validation import ImageValidationError, decode_image
from app.request_limits import RequestBodyLimitMiddleware


EVENT_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
EVENT_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def png_bytes():
    output = BytesIO()
    Image.new("RGB", (4, 4), "red").save(output, "PNG")
    return output.getvalue()


def test_image_dimensions_are_rejected_from_header_before_decode(monkeypatch):
    encoded = bytearray(png_bytes())
    encoded[16:24] = struct.pack(">II", 7000, 7000)
    encoded[29:33] = struct.pack(">I", zlib.crc32(encoded[12:29]) & 0xFFFFFFFF)

    def forbidden_decode(_self, *args, **kwargs):
        raise AssertionError("oversized pixel data must be rejected before decode")

    monkeypatch.setattr(Image.Image, "load", forbidden_decode)
    with pytest.raises(ImageValidationError, match="dimensions"):
        decode_image(bytes(encoded), max_bytes=1_000_000, max_pixels=25_000_000, max_dimension=8_000)


def test_request_body_middleware_enforces_route_specific_aggregate_limits():
    responses = []

    async def app_that_must_not_run(scope, receive, send):
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    middleware = RequestBodyLimitMiddleware(app_that_must_not_run, max_upload_bytes=100, overhead_bytes=10)

    async def send(response):
        responses.append(response)

    async def run(path, length):
        async def receive():
            return {"type": "http.request", "body": b"x" * length, "more_body": False}
        await middleware({"type": "http", "path": path, "headers": []}, receive, send)

    asyncio.run(run("/api/v1/events/e/submit", 111))
    assert responses[0]["status"] == 413
    responses.clear()
    asyncio.run(run("/api/v1/compare", 210))
    assert responses[0]["status"] == 200


def test_supabase_quota_is_shared_and_uses_only_hashed_bucket_keys(monkeypatch):
    state = {}
    seen = []

    class RPC:
        def __init__(self, params): self.params = params
        def execute(self):
            key = self.params["p_bucket_hash"]
            seen.append(key)
            state[key] = state.get(key, 0) + 1
            return SimpleNamespace(data=state[key] <= self.params["p_limit"])

    class FakeClient:
        def rpc(self, name, params):
            assert name == "consume_rate_limit"
            return RPC(params)

    monkeypatch.setattr("app.database.get_database", lambda: FakeClient())
    # Two independent callers have no local state; both hit the same shared counter.
    enforce_shared_rate_limit("admin:actor:secret-user-id", 1, 60)
    with pytest.raises(HTTPException) as error:
        enforce_shared_rate_limit("admin:actor:secret-user-id", 1, 60)
    assert error.value.status_code == 429
    assert seen[0] == seen[1]
    assert "secret-user-id" not in seen[0]


def test_storage_deletion_rejects_another_events_object_path():
    removed = []

    class StorageBucket:
        def remove(self, paths): removed.extend(paths)

    class Storage:
        def from_(self, _bucket): return StorageBucket()

    repository = object.__new__(SupabaseCompetitionRepository)
    repository.client = SimpleNamespace(storage=Storage())
    foreign_path = f"{EVENT_B}/{uuid4()}.png"
    with pytest.raises(ValueError, match="does not belong"):
        repository.delete_reference(EVENT_A, foreign_path)
    assert removed == []
    owned_path = f"{EVENT_A}/{uuid4()}.png"
    repository.delete_reference(EVENT_A, owned_path)
    assert removed == [owned_path]


def test_wildcard_cors_configuration_is_rejected():
    with pytest.raises(ValueError, match="Wildcard CORS"):
        Settings(cors_origins="https://example.test,*")


def test_hardening_migration_scopes_rpc_access_and_cleanup_jobs():
    sql = (Path(__file__).parents[2] / "migrations" / "003_backend_hardening.sql").read_text().lower()
    assert "on conflict (bucket_hash) do update" in sql
    assert "grant execute on function public.consume_rate_limit" in sql
    assert "from public, anon, authenticated" in sql
    assert "for update skip locked" in sql
    assert "state = 'staged'" in sql and "state = 'pending'" in sql
    assert "event_access_denied" in sql
    assert "reference.replaced" in sql and "reference.removed" in sql
    assert "submission.' || p_status" in sql


def test_administrative_audit_inserts_are_inside_mutation_functions():
    sql = (Path(__file__).parents[2] / "migrations" / "003_backend_hardening.sql").read_text().lower()
    for function_name, return_marker in (
        ("create_event_with_audit", "return v_event"),
        ("update_event_with_audit", "return v_event"),
        ("moderate_submission_with_audit", "return v_submission"),
        ("replace_event_challenge", "return pg_catalog.jsonb_build_object"),
    ):
        section = sql.split(f"create function public.{function_name}", 1)[1].split("$$;", 1)[0]
        assert "insert into public.audit_logs" in section
        assert return_marker in section

    route_source = (Path(__file__).parents[1] / "app" / "events" / "router.py").read_text()
    assert "_audit(" not in route_source
