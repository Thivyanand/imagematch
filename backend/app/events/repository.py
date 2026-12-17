"""Supabase persistence for event competition workflows."""

from typing import Any
from hashlib import sha256

from postgrest.exceptions import APIError
from supabase import Client


class DatabaseUnavailable(RuntimeError):
    pass


class CompetitionConflict(RuntimeError):
    pass


class EventNotAccepting(RuntimeError):
    pass


def _execute(query):
    try:
        return query.execute()
    except Exception as exc:
        raise DatabaseUnavailable("Competition storage is temporarily unavailable.") from exc


class SupabaseCompetitionRepository:
    def __init__(self, client: Client):
        self.client = client

    def consume_rate_limit(self, bucket: str, limit: int, window_seconds: int):
        result = _execute(self.client.rpc("consume_rate_limit", {
            "p_bucket_hash": sha256(bucket.encode("utf-8")).hexdigest(),
            "p_limit": limit,
            "p_window_seconds": window_seconds,
        }))
        if result.data is not True:
            from fastapi import HTTPException
            raise HTTPException(status_code=429, detail="Too many requests. Please try again shortly.")
        return True

    def schedule_reference_upload(self, actor_id: str, event_id: str, object_path: str) -> str:
        result = _execute(self.client.rpc("schedule_reference_upload", {
            "p_actor_id": actor_id, "p_event_id": event_id, "p_object_path": object_path,
        }))
        return str(result.data)

    def orphan_reference_upload(self, actor_id: str, event_id: str, job_id: str):
        _execute(self.client.rpc("orphan_reference_upload", {
            "p_actor_id": actor_id, "p_event_id": event_id, "p_job_id": job_id,
        }))

    def cancel_reference_upload(self, actor_id: str, event_id: str, job_id: str):
        _execute(self.client.rpc("cancel_reference_upload", {
            "p_actor_id": actor_id, "p_event_id": event_id, "p_job_id": job_id,
        }))

    def process_reference_cleanup(self, event_id: str | None = None, batch_size: int = 20) -> int:
        result = _execute(self.client.rpc("claim_reference_cleanup", {
            "p_event_id": event_id, "p_batch_size": batch_size,
        }))
        completed = 0
        for job in result.data or []:
            path = job["object_path"]
            if not self._belongs_to_event(job["event_id"], path):
                continue
            try:
                self.delete_reference(job["event_id"], path)
                _execute(self.client.rpc("complete_reference_cleanup", {"p_job_id": job["id"]}))
                completed += 1
            except Exception:
                # The lease expires and the durable job is retried by a later worker pass.
                continue
        return completed

    @staticmethod
    def _belongs_to_event(event_id: str, object_path: str) -> bool:
        from pathlib import PurePosixPath
        from re import fullmatch
        parts = PurePosixPath(object_path).parts
        return len(parts) == 2 and parts[0] == str(event_id) and fullmatch(r"[0-9a-f-]{36}\.(jpg|png|webp)", parts[1]) is not None

    def list_public_events(self, page: int, page_size: int):
        start = (page - 1) * page_size
        result = _execute(self.client.table("public_events").select("*", count="exact").eq("status", "active").order("created_at", desc=True).range(start, start + page_size - 1))
        return result.data or [], result.count or 0

    def get_public_event(self, event_id: str):
        result = _execute(self.client.table("public_events").select("*").eq("id", event_id).maybe_single())
        return result.data if result else None

    def get_public_challenge(self, event_id: str):
        result = _execute(self.client.table("public_challenges").select("id,event_id,title,reference_revealed").eq("event_id", event_id).maybe_single())
        return result.data if result else None

    def get_event(self, event_id: str):
        result = _execute(self.client.table("events").select("*").eq("id", event_id).maybe_single())
        return result.data if result else None

    def list_owned_events(self, actor: dict[str, Any]):
        query = self.client.table("events").select("*").order("created_at", desc=True)
        if actor["role"] != "admin":
            query = query.eq("created_by", actor["id"])
        return _execute(query).data or []

    def create_event(self, values: dict[str, Any]):
        result = _execute(self.client.rpc("create_event_with_audit", {
            "p_actor_id": values["created_by"], "p_name": values["name"],
            "p_description": values["description"], "p_starts_at": values["starts_at"],
            "p_ends_at": values["ends_at"], "p_max_attempts": values["max_attempts"],
        }))
        return result.data

    def update_event(self, event_id: str, actor_id: str, values: dict[str, Any]):
        result = _execute(self.client.rpc("update_event_with_audit", {
            "p_actor_id": actor_id, "p_event_id": event_id, "p_changes": values,
        }))
        return result.data

    def active_challenge(self, event_id: str):
        result = _execute(self.client.table("challenges").select("*").eq("event_id", event_id).eq("is_active", True).maybe_single())
        return result.data if result else None

    def replace_challenge(self, event_id: str, actor_id: str, upload_job_id: str, values: dict[str, Any]):
        try:
            result = self.client.rpc("replace_event_challenge", {
                "p_actor_id": actor_id,
                "p_event_id": event_id,
                "p_upload_job_id": upload_job_id,
                "p_title": values["title"],
                "p_reference_image_path": values["reference_image_path"],
                "p_reference_image_hash": values["reference_image_hash"],
                "p_scoring_version": values["scoring_version"],
            }).execute()
            if isinstance(result.data, dict):
                return result.data
            return {"id": str(result.data), "event_id": event_id, "title": values["title"]}
        except APIError as exc:
            if "active_event_reference_locked" in str(exc).lower():
                raise CompetitionConflict("Pause the event before replacing its reference image.") from exc
            raise DatabaseUnavailable("Reference challenge could not be updated.") from exc
        except Exception as exc:
            raise DatabaseUnavailable("Reference challenge could not be updated.") from exc

    def find_participant(self, event_id: str, code_hash: str):
        result = _execute(self.client.table("participants").select("id,event_id,display_name,created_at").eq("event_id", event_id).eq("participant_code_hash", code_hash).maybe_single())
        return result.data if result else None

    def create_participant(self, event_id: str, display_name: str, code_hash: str):
        result = _execute(self.client.table("participants").insert({"event_id": event_id, "display_name": display_name, "participant_code_hash": code_hash}))
        row = result.data[0] if isinstance(result.data, list) and result.data else result.data
        if not isinstance(row, dict):
            raise DatabaseUnavailable("Participant registration could not be completed.")
        return {key: row[key] for key in ("id", "event_id", "display_name", "created_at") if key in row}

    def upload_reference(self, path: str, data: bytes, content_type: str):
        try:
            return self.client.storage.from_("reference-images").upload(path, data, {"content-type": content_type, "upsert": False})
        except Exception as exc:
            raise DatabaseUnavailable("Reference image storage is temporarily unavailable.") from exc

    def delete_reference(self, event_id: str, path: str):
        if not self._belongs_to_event(event_id, path):
            raise ValueError("Reference cleanup path does not belong to this event.")
        try:
            self.client.storage.from_("reference-images").remove([path])
        except Exception as exc:
            raise DatabaseUnavailable("Reference image cleanup is temporarily unavailable.") from exc

    def download_reference(self, path: str) -> bytes:
        try:
            return self.client.storage.from_("reference-images").download(path)
        except Exception as exc:
            raise DatabaseUnavailable("Reference image storage is temporarily unavailable.") from exc

    def record_submission(self, values: dict[str, Any]) -> str:
        try:
            result = self.client.rpc("record_competition_submission", values).execute()
            return str(result.data)
        except APIError as exc:
            message = str(exc).lower()
            if any(reason in message for reason in ("attempt_limit_reached", "duplicate_submission_replay", "duplicate_submission_image", "23505")):
                raise CompetitionConflict("Attempt limit reached or submission request already used.") from exc
            if "event_not_accepting_submissions" in message:
                raise EventNotAccepting("This event is not accepting submissions.") from exc
            if "invalid_submission_context" in message:
                raise CompetitionConflict("Participant or challenge is not eligible for this event.") from exc
            raise DatabaseUnavailable("Submission could not be recorded.") from exc
        except (CompetitionConflict, EventNotAccepting, DatabaseUnavailable):
            raise
        except Exception as exc:
            raise DatabaseUnavailable("Submission could not be recorded.") from exc

    def participant_history(self, event_id: str, participant_id: str):
        result = _execute(self.client.table("submissions").select("id,similarity_score,classification,status,submitted_at").eq("event_id", event_id).eq("participant_id", participant_id).order("submitted_at", desc=True))
        return result.data or []

    def public_leaderboard(self, event_id: str, page: int, page_size: int):
        start = (page - 1) * page_size
        result = _execute(self.client.table("public_leaderboard").select("rank,display_name,similarity_score,classification,submitted_at", count="exact").eq("event_id", event_id).order("rank").range(start, start + page_size - 1))
        return result.data or [], result.count or 0

    def moderation_queue(self, event_id: str, status: str, page: int, page_size: int):
        start = (page - 1) * page_size
        result = _execute(self.client.table("submissions").select("id,event_id,participant_id,similarity_score,phash_score,ssim_score,orb_score,classification,status,scoring_version,submitted_at", count="exact").eq("event_id", event_id).eq("status", status).order("submitted_at").range(start, start + page_size - 1))
        submissions = result.data or []
        ids = list({row["participant_id"] for row in submissions})
        names = {}
        if ids:
            rows = _execute(self.client.table("participants").select("id,display_name").in_("id", ids)).data or []
            names = {row["id"]: row["display_name"] for row in rows}
        return [{**row, "display_name": names.get(row["participant_id"], "Participant")} for row in submissions], result.count or 0

    def moderate_submission(self, actor_id: str, event_id: str, submission_id: str, new_status: str):
        try:
            result = self.client.rpc("moderate_submission_with_audit", {
                "p_actor_id": actor_id, "p_event_id": event_id,
                "p_submission_id": submission_id, "p_status": new_status,
            }).execute()
            return result.data
        except APIError as exc:
            if "pending_submission_not_found" in str(exc).lower():
                return None
            raise DatabaseUnavailable("Submission moderation failed.") from exc
        except Exception as exc:
            raise DatabaseUnavailable("Submission moderation failed.") from exc

    def remove_reference(self, actor_id: str, event_id: str) -> bool:
        result = _execute(self.client.rpc("remove_event_reference", {"p_actor_id": actor_id, "p_event_id": event_id}))
        return result.data is True
