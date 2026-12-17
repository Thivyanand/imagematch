"""Server-only Supabase access and organizer token verification."""

from typing import Any
from hashlib import sha256

from fastapi import Header, HTTPException
from supabase import Client, create_client

from .config import get_settings


class SupabaseNotConfigured(RuntimeError):
    """Raised when a database operation is requested without server credentials."""


def get_database() -> Client:
    settings = get_settings()
    if not settings.supabase_url or not settings.supabase_service_role_key:
        raise SupabaseNotConfigured("Supabase is not configured")
    return create_client(settings.supabase_url, settings.supabase_service_role_key)


def enforce_shared_rate_limit(bucket: str, limit: int, window_seconds: int) -> None:
    """Consume one shared fixed-window quota using an opaque bucket identifier."""
    try:
        result = get_database().rpc("consume_rate_limit", {
            "p_bucket_hash": sha256(bucket.encode("utf-8")).hexdigest(),
            "p_limit": limit,
            "p_window_seconds": window_seconds,
        }).execute()
    except SupabaseNotConfigured as exc:
        raise HTTPException(status_code=503, detail="Competition service is not configured.") from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Shared request limiting is temporarily unavailable.") from exc
    if result.data is not True:
        raise HTTPException(status_code=429, detail="Too many requests. Please try again shortly.")


def write_audit_log(
    *,
    actor_id: str | None,
    action: str,
    entity_type: str,
    entity_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Persist an administrative action without exposing audit access to clients."""
    get_database().table("audit_logs").insert(
        {
            "actor_id": actor_id,
            "action": action,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "metadata": metadata or {},
        }
    ).execute()


def require_organizer(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    """Verify the bearer token with Supabase Auth and require an organizer profile."""
    if not authorization:
        raise HTTPException(status_code=401, detail="A valid bearer token is required.")
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="A valid bearer token is required.")
    if not token:
        raise HTTPException(status_code=401, detail="A valid bearer token is required.")

    try:
        client = get_database()
    except SupabaseNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Competition service is temporarily unavailable.") from exc

    try:
        auth_result = client.auth.get_user(token)
        user = auth_result.user
    except Exception as exc:
        provider_status = getattr(exc, "status", None) or getattr(exc, "status_code", None)
        if provider_status in {400, 401, 403}:
            raise HTTPException(status_code=401, detail="Invalid or expired access token.") from exc
        raise HTTPException(status_code=503, detail="Authentication service is temporarily unavailable.") from exc
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid or expired access token.")

    try:
        profile_result = (
            client.table("profiles")
            .select("id,role,display_name")
            .eq("id", str(user.id))
            .maybe_single()
            .execute()
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Organizer authorization is temporarily unavailable.") from exc

    profile = profile_result.data
    if not profile or profile.get("role") not in {"admin", "organizer"}:
        raise HTTPException(status_code=403, detail="Organizer access is required.")
    return {"id": str(user.id), "role": profile["role"], "display_name": profile["display_name"]}
