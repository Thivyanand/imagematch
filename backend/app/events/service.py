"""Validation and business rules shared by competition API routes."""

from datetime import datetime, timezone
from hashlib import sha256
import re

from fastapi import HTTPException, Request

from ..config import get_settings
from ..database import enforce_shared_rate_limit
from ..rate_limit import limiter

IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._~-]{16,128}$")


def client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def enforce_limit(request: Request, *, group: str, limit: int, window: int) -> None:
    if not limiter.allow(f"{group}:{client_key(request)}", limit, window):
        raise HTTPException(status_code=429, detail="Too many requests. Please try again shortly.")


def enforce_participant_limit(request: Request, group: str, repository, subject: str | None = None) -> None:
    settings = get_settings()
    key = client_key(request)
    enforce_limit(request, group=group, limit=settings.participant_rate_limit, window=settings.participant_rate_window_seconds)
    repository.consume_rate_limit(f"participant:{group}:ip:{key}", settings.participant_rate_limit, settings.participant_rate_window_seconds)
    if subject:
        repository.consume_rate_limit(f"participant:{group}:subject:{code_hash(subject)}", settings.participant_rate_limit, settings.participant_rate_window_seconds)


def enforce_admin_limit(request: Request) -> None:
    settings = get_settings()
    key = client_key(request)
    enforce_limit(request, group="admin", limit=settings.admin_rate_limit, window=settings.admin_rate_window_seconds)
    enforce_shared_rate_limit(f"admin:ip:{key}", settings.admin_rate_limit, settings.admin_rate_window_seconds)


def enforce_admin_actor_limit(actor_id: str) -> None:
    settings = get_settings()
    enforce_shared_rate_limit(f"admin:actor:{actor_id}", settings.admin_rate_limit, settings.admin_rate_window_seconds)


def code_hash(code: str) -> str:
    return sha256(code.encode("utf-8")).hexdigest()


def idempotency_hash(key: str | None) -> str:
    if key is None or not IDEMPOTENCY_RE.fullmatch(key):
        raise HTTPException(status_code=400, detail="A 16 to 128 character Idempotency-Key is required.")
    return sha256(key.encode("utf-8")).hexdigest()


def event_is_open(event: dict, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    if event.get("status") != "active":
        return False
    starts_at = parse_datetime(event.get("starts_at"))
    ends_at = parse_datetime(event.get("ends_at"))
    return not (starts_at and now < starts_at) and not (ends_at and now > ends_at)


def parse_datetime(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    result = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result


def require_owned_event(repository, event_id: str, actor: dict):
    event = repository.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found.")
    if actor["role"] != "admin" and event.get("created_by") != actor["id"]:
        raise HTTPException(status_code=404, detail="Event not found.")
    return event


def assert_event_open(event: dict) -> None:
    if not event_is_open(event):
        raise HTTPException(status_code=403, detail="This event is not accepting participants or submissions.")
