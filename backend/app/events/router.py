"""Public, participant, and organizer event endpoints."""

from datetime import datetime
from hashlib import sha256
from io import BytesIO
import secrets
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from PIL import Image

from ..config import get_settings
from ..database import SupabaseNotConfigured, enforce_shared_rate_limit, get_database, require_organizer
from ..image_validation import ImageValidationError, decode_image
from ..similarity import compare_images
from .repository import CompetitionConflict, DatabaseUnavailable, EventNotAccepting, SupabaseCompetitionRepository
from .service import (
    assert_event_open, client_key, code_hash, enforce_admin_actor_limit, enforce_limit, enforce_participant_limit,
    event_is_open, idempotency_hash, require_owned_event,
)

router = APIRouter(prefix="/api/v1")
settings = get_settings()


def get_repository() -> SupabaseCompetitionRepository:
    try:
        return SupabaseCompetitionRepository(get_database())
    except SupabaseNotConfigured as exc:
        raise HTTPException(status_code=503, detail="Competition service is not configured.") from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Competition service is temporarily unavailable.") from exc


def admin_rate_guard(request: Request, authorization: str | None = Header(default=None)) -> None:
    settings = get_settings()
    enforce_limit(request, group="admin", limit=settings.admin_rate_limit, window=settings.admin_rate_window_seconds)
    if not authorization or not authorization.partition(" ")[2].strip():
        raise HTTPException(status_code=401, detail="A valid bearer token is required.")
    enforce_shared_rate_limit(f"admin:ip:{client_key(request)}", settings.admin_rate_limit, settings.admin_rate_window_seconds)


def admin_access(authorization: str | None = Header(default=None), _: None = Depends(admin_rate_guard)) -> dict:
    actor = require_organizer(authorization)
    enforce_admin_actor_limit(actor["id"])
    return actor


class EventCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=5000)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    max_attempts: int = Field(default=1, ge=1, le=100)

    @field_validator("starts_at", "ends_at")
    @classmethod
    def require_timezone(cls, value):
        if value is not None and value.utcoffset() is None:
            raise ValueError("event times must include a timezone")
        return value

    @model_validator(mode="after")
    def valid_window(self):
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("name cannot be blank")
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be later than starts_at")
        return self


class EventUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=5000)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    max_attempts: int | None = Field(default=None, ge=1, le=100)
    status: Literal["draft", "active", "paused", "completed"] | None = None
    reference_visibility: Literal["hidden", "revealed"] | None = None

    @field_validator("starts_at", "ends_at")
    @classmethod
    def require_timezone(cls, value):
        if value is not None and value.utcoffset() is None:
            raise ValueError("event times must include a timezone")
        return value

    @model_validator(mode="after")
    def normalized_name(self):
        for field in ("description", "max_attempts", "status", "reference_visibility"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        if self.name is not None:
            self.name = self.name.strip()
            if not self.name:
                raise ValueError("name cannot be blank")
        return self


class Registration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(min_length=1, max_length=80)

    @model_validator(mode="after")
    def normalized_display_name(self):
        self.display_name = self.display_name.strip()
        if not self.display_name:
            raise ValueError("display_name cannot be blank")
        return self


class ModerationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["verified", "rejected"]


async def _validated_upload(upload: UploadFile) -> tuple[bytes, str, str]:
    raw = await upload.read(settings.max_upload_bytes + 1)
    try:
        decode_image(raw, max_bytes=settings.max_upload_bytes, max_pixels=settings.max_pixels, max_dimension=settings.max_dimension)
    except ImageValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    with Image.open(BytesIO(raw)) as image:
        formats = {"JPEG": ("jpg", "image/jpeg"), "PNG": ("png", "image/png"), "WEBP": ("webp", "image/webp")}
        if image.format not in formats:
            raise HTTPException(status_code=415, detail="Only JPEG, PNG, and WebP images are supported.")
        extension, mime = formats[image.format]
    return raw, extension, mime


def _event_record(repository, event_id: str):
    event = repository.get_public_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found.")
    return event


@router.get("/events")
def public_events(
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
    repository: SupabaseCompetitionRepository = Depends(get_repository),
):
    items, total = repository.list_public_events(page, page_size)
    return {"items": items, "page": page, "page_size": page_size, "total": total}


@router.get("/events/{event_id}")
def public_event(event_id: str, repository: SupabaseCompetitionRepository = Depends(get_repository)):
    event = _event_record(repository, event_id)
    challenge = repository.get_public_challenge(event_id)
    return {"event": event, "challenge": challenge}


@router.get("/events/{event_id}/reference")
def revealed_reference(event_id: str, repository: SupabaseCompetitionRepository = Depends(get_repository)):
    event = _event_record(repository, event_id)
    challenge = repository.active_challenge(event_id)
    if event.get("reference_visibility") != "revealed" or not challenge:
        raise HTTPException(status_code=404, detail="Reference image is not available.")
    data = repository.download_reference(challenge["reference_image_path"])
    suffix = challenge["reference_image_path"].rsplit(".", 1)[-1].lower()
    media_type = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}.get(suffix)
    if media_type is None:
        raise HTTPException(status_code=500, detail="Reference image is unavailable.")
    try:
        decode_image(data, max_bytes=settings.max_upload_bytes, max_pixels=settings.max_pixels, max_dimension=settings.max_dimension)
    except ImageValidationError as exc:
        raise HTTPException(status_code=500, detail="Stored reference image failed validation.") from exc
    return Response(content=data, media_type=media_type, headers={"Cache-Control": "private, no-store"})


@router.get("/admin/events")
def admin_events(actor: dict = Depends(admin_access), repository: SupabaseCompetitionRepository = Depends(get_repository)):
    return {"items": repository.list_owned_events(actor)}


@router.get("/admin/events/{event_id}")
def admin_event(event_id: str, actor: dict = Depends(admin_access), repository: SupabaseCompetitionRepository = Depends(get_repository)):
    event = require_owned_event(repository, event_id, actor)
    challenge = repository.active_challenge(event_id)
    public_challenge = None
    if challenge:
        public_challenge = {key: challenge[key] for key in ("id", "title", "is_active", "scoring_version", "created_at") if key in challenge}
    return {"event": event, "challenge": public_challenge}


@router.post("/admin/events", status_code=201)
def create_event(payload: EventCreate, actor: dict = Depends(admin_access), repository: SupabaseCompetitionRepository = Depends(get_repository)):
    values = payload.model_dump(mode="json")
    values.update({"created_by": actor["id"], "status": "draft", "reference_visibility": "hidden"})
    return repository.create_event(values)


@router.patch("/admin/events/{event_id}")
def update_event(event_id: str, payload: EventUpdate, actor: dict = Depends(admin_access), repository: SupabaseCompetitionRepository = Depends(get_repository)):
    current = require_owned_event(repository, event_id, actor)
    values = payload.model_dump(exclude_unset=True, mode="json")
    if not values:
        raise HTTPException(status_code=400, detail="Provide at least one event field to update.")
    starts = values.get("starts_at", current.get("starts_at"))
    ends = values.get("ends_at", current.get("ends_at"))
    if starts and ends:
        start_dt = starts if isinstance(starts, datetime) else datetime.fromisoformat(starts.replace("Z", "+00:00"))
        end_dt = ends if isinstance(ends, datetime) else datetime.fromisoformat(ends.replace("Z", "+00:00"))
        if end_dt <= start_dt:
            raise HTTPException(status_code=422, detail="ends_at must be later than starts_at.")
    if values.get("status") == "active" and repository.active_challenge(event_id) is None:
        raise HTTPException(status_code=409, detail="Upload a reference image before activating the event.")
    updated = repository.update_event(event_id, actor["id"], values)
    if updated is None:
        raise HTTPException(status_code=404, detail="Event not found.")
    return updated


@router.post("/admin/events/{event_id}/reference", status_code=201)
async def upload_reference(event_id: str, image: UploadFile = File(...), actor: dict = Depends(admin_access), repository: SupabaseCompetitionRepository = Depends(get_repository)):
    event = require_owned_event(repository, event_id, actor)
    if event["status"] == "active":
        raise HTTPException(status_code=409, detail="Pause the event before replacing its reference image.")
    raw, extension, mime = await _validated_upload(image)
    path = f"{event['id']}/{uuid4()}.{extension}"
    upload_job_id = repository.schedule_reference_upload(actor["id"], event_id, path)
    repository.upload_reference(path, raw, mime)
    try:
        challenge = repository.replace_challenge(event_id, actor["id"], upload_job_id, {
            "title": event["name"], "reference_image_path": path,
            "reference_image_hash": sha256(raw).hexdigest(), "scoring_version": "phase1-v1",
        })
    except CompetitionConflict as exc:
        try:
            repository.orphan_reference_upload(actor["id"], event_id, upload_job_id)
            repository.process_reference_cleanup(event_id)
        except Exception:
            pass
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception:
        try:
            repository.orphan_reference_upload(actor["id"], event_id, upload_job_id)
            repository.process_reference_cleanup(event_id)
        except Exception:
            pass
        raise
    try:
        repository.process_reference_cleanup(event_id)
    except DatabaseUnavailable:
        pass  # The durable cleanup job remains available to the background worker.
    return {"id": challenge["id"], "event_id": event_id, "title": challenge["title"]}


@router.delete("/admin/events/{event_id}/reference")
def delete_reference(event_id: str, actor: dict = Depends(admin_access), repository: SupabaseCompetitionRepository = Depends(get_repository)):
    event = require_owned_event(repository, event_id, actor)
    if event["status"] == "active":
        raise HTTPException(status_code=409, detail="Pause the event before removing its reference image.")
    if not repository.remove_reference(actor["id"], event_id):
        raise HTTPException(status_code=404, detail="No active reference image found.")
    try:
        repository.process_reference_cleanup(event_id)
    except DatabaseUnavailable:
        pass
    return {"removed": True}


@router.post("/admin/events/{event_id}/storage-cleanup")
def retry_storage_cleanup(event_id: str, actor: dict = Depends(admin_access), repository: SupabaseCompetitionRepository = Depends(get_repository)):
    require_owned_event(repository, event_id, actor)
    return {"deleted": repository.process_reference_cleanup(event_id)}


@router.post("/events/{event_id}/register", status_code=201)
def register_participant(event_id: str, payload: Registration, request: Request, repository: SupabaseCompetitionRepository = Depends(get_repository)):
    enforce_participant_limit(request, "registration", repository)
    event = _event_record(repository, event_id)
    challenge = repository.get_public_challenge(event_id)
    if not event_is_open(event) or not challenge:
        raise HTTPException(status_code=403, detail="This event is not accepting registrations.")
    raw_code = secrets.token_urlsafe(32)
    participant = repository.create_participant(event_id, payload.display_name.strip(), code_hash(raw_code))
    return {"display_name": participant["display_name"], "participant_code": raw_code, "message": "Save this code; it is shown only once."}


@router.post("/events/{event_id}/submit", status_code=201)
async def submit_image(
    event_id: str, request: Request, image: UploadFile = File(...),
    participant_code: str | None = Header(default=None, alias="X-Participant-Code"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    repository: SupabaseCompetitionRepository = Depends(get_repository),
):
    enforce_participant_limit(request, "submission", repository, participant_code)
    if not participant_code or not 32 <= len(participant_code) <= 128:
        raise HTTPException(status_code=401, detail="A valid participant code is required.")
    request_key_hash = idempotency_hash(idempotency_key)
    event = _event_record(repository, event_id)
    assert_event_open(event)
    participant = repository.find_participant(event_id, code_hash(participant_code))
    if participant is None:
        raise HTTPException(status_code=401, detail="Invalid participant code.")
    challenge = repository.active_challenge(event_id)
    if challenge is None:
        raise HTTPException(status_code=409, detail="The event has no active reference challenge.")
    candidate_bytes, _, _ = await _validated_upload(image)
    reference_bytes = repository.download_reference(challenge["reference_image_path"])
    try:
        reference_image = decode_image(reference_bytes, max_bytes=settings.max_upload_bytes, max_pixels=settings.max_pixels, max_dimension=settings.max_dimension)
        candidate_image = decode_image(candidate_bytes, max_bytes=settings.max_upload_bytes, max_pixels=settings.max_pixels, max_dimension=settings.max_dimension)
    except ImageValidationError as exc:
        raise HTTPException(status_code=500, detail="Stored or submitted image failed validation.") from exc
    result = compare_images(reference_image, candidate_image)
    try:
        submission_id = repository.record_submission({
            "p_event_id": event_id,
            "p_challenge_id": challenge["id"],
            "p_participant_id": participant["id"],
            "p_idempotency_key_hash": request_key_hash,
            "p_candidate_image_hash": sha256(candidate_bytes).hexdigest(),
            "p_similarity_score": result.score,
            "p_phash_score": result.metrics["perceptual_hash"],
            "p_ssim_score": result.metrics["structural_similarity"],
            "p_orb_score": result.metrics["orb_features"],
            "p_classification": result.classification,
            "p_scoring_version": "phase1-v1",
        })
    except CompetitionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except EventNotAccepting as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"submission_id": submission_id, "score": result.score, "classification": result.classification, "metrics": result.metrics, "status": "pending"}


@router.get("/events/{event_id}/me/submissions")
def participant_history(event_id: str, request: Request, participant_code: str | None = Header(default=None, alias="X-Participant-Code"), repository: SupabaseCompetitionRepository = Depends(get_repository)):
    enforce_participant_limit(request, "history", repository, participant_code)
    _event_record(repository, event_id)
    if not participant_code or not 32 <= len(participant_code) <= 128:
        raise HTTPException(status_code=401, detail="A valid participant code is required.")
    participant = repository.find_participant(event_id, code_hash(participant_code))
    if participant is None:
        raise HTTPException(status_code=401, detail="Invalid participant code.")
    return {"items": repository.participant_history(event_id, participant["id"])}


@router.get("/events/{event_id}/leaderboard")
def leaderboard(event_id: str, page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100), repository: SupabaseCompetitionRepository = Depends(get_repository)):
    _event_record(repository, event_id)
    items, total = repository.public_leaderboard(event_id, page, page_size)
    return {"items": items, "page": page, "page_size": page_size, "total": total}


@router.get("/admin/events/{event_id}/submissions")
def moderation_queue(
    event_id: str, status: Literal["pending", "verified", "rejected"] = "pending",
    page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
    actor: dict = Depends(admin_access), repository: SupabaseCompetitionRepository = Depends(get_repository),
):
    require_owned_event(repository, event_id, actor)
    items, total = repository.moderation_queue(event_id, status, page, page_size)
    return {"items": items, "page": page, "page_size": page_size, "total": total}


@router.patch("/admin/events/{event_id}/submissions/{submission_id}")
def moderate_submission(
    event_id: str, submission_id: str, payload: ModerationUpdate,
    actor: dict = Depends(admin_access), repository: SupabaseCompetitionRepository = Depends(get_repository),
):
    require_owned_event(repository, event_id, actor)
    updated = repository.moderate_submission(actor["id"], event_id, submission_id, payload.status)
    if updated is None:
        raise HTTPException(status_code=404, detail="Pending submission not found.")
    return updated
