from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
from threading import Lock
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image

from app.events.repository import CompetitionConflict, DatabaseUnavailable
from app.events.router import admin_access, get_repository
from app.main import app
from app.rate_limit import limiter
import pytest


EVENT_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OWNER = {"id": "organizer-1", "role": "organizer", "display_name": "Organizer"}
OTHER = {"id": "organizer-2", "role": "organizer", "display_name": "Other"}
ADMIN = {"id": "admin-1", "role": "admin", "display_name": "Admin"}


def png(color="orange"):
    buffer = BytesIO()
    Image.new("RGB", (64, 64), color).save(buffer, format="PNG")
    return buffer.getvalue()


def new_event(**overrides):
    event = {
        "id": EVENT_ID, "name": "Match Day", "description": "Test event", "status": "active",
        "starts_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
        "ends_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "max_attempts": 1, "reference_visibility": "hidden", "created_by": OWNER["id"],
    }
    event.update(overrides)
    return event


class MemoryRepository:
    def __init__(self):
        self.events = {EVENT_ID: new_event()}
        self.challenge = {"id": "challenge-1", "event_id": EVENT_ID, "title": "Match Day", "is_active": True, "reference_image_path": f"{EVENT_ID}/{uuid4()}.png", "reference_image_hash": "a" * 64, "scoring_version": "phase1-v1"}
        self.participants = {}
        self.submissions = []
        self.public_rows = []
        self.challenges = {EVENT_ID: self.challenge}
        self.references = {self.challenge["reference_image_path"]: png()}
        self.audits = []
        self.uploaded = []
        self.cleanup_jobs = {}
        self.deleted_paths = []
        self.fail_upload = False
        self.fail_challenge_write = False
        self.shared_rate_counts = {}
        self.reference = png()
        self.lock = Lock()

    def consume_rate_limit(self, bucket, limit, window_seconds):
        count = self.shared_rate_counts.get(bucket, 0) + 1
        self.shared_rate_counts[bucket] = count
        if count > limit:
            from fastapi import HTTPException
            raise HTTPException(status_code=429, detail="Too many requests.")
        return True

    def list_public_events(self, page, page_size):
        rows = [e for e in self.events.values() if e["status"] == "active"]
        return rows[(page-1)*page_size:page*page_size], len(rows)

    def get_public_event(self, event_id):
        event = self.events.get(event_id)
        return event if event and event["status"] in {"active", "paused", "completed"} else None

    def get_public_challenge(self, event_id):
        challenge = self.challenges.get(event_id)
        if event_id in self.events and challenge:
            return {"id": challenge["id"], "event_id": event_id, "title": challenge["title"], "reference_revealed": self.events[event_id]["reference_visibility"] == "revealed"}
        return None

    def get_event(self, event_id): return self.events.get(event_id)
    def list_owned_events(self, actor): return [e for e in self.events.values() if actor["role"] == "admin" or e["created_by"] == actor["id"]]

    def create_event(self, values):
        row = {**values, "id": str(uuid4()), "created_at": datetime.now(timezone.utc).isoformat()}
        self.events[row["id"]] = row
        self.audits.append((values["created_by"], "event.created", "event", row["id"], {}))
        return row

    def update_event(self, event_id, actor_id, values):
        self.events[event_id].update(values)
        self.audits.append((actor_id, "event.updated", "event", event_id, {}))
        return self.events[event_id]

    def active_challenge(self, event_id): return self.challenges.get(event_id)

    def schedule_reference_upload(self, actor_id, event_id, path):
        job_id = str(uuid4())
        self.cleanup_jobs[job_id] = {"event_id": event_id, "path": path, "state": "staged"}
        return job_id

    def orphan_reference_upload(self, actor_id, event_id, job_id):
        self.cleanup_jobs[job_id]["state"] = "pending"

    def process_reference_cleanup(self, event_id=None):
        completed = 0
        for job in self.cleanup_jobs.values():
            if job["state"] == "pending" and (event_id is None or event_id == job["event_id"]):
                self.deleted_paths.append(job["path"])
                self.uploaded = [item for item in self.uploaded if item[0] != job["path"]]
                self.references.pop(job["path"], None)
                job["state"] = "completed"
                completed += 1
        return completed

    def replace_challenge(self, event_id, actor_id, job_id, values):
        if self.fail_challenge_write:
            raise DatabaseUnavailable("simulated write failure")
        old_challenge = self.challenges.get(event_id)
        old_path = old_challenge.get("reference_image_path") if old_challenge else None
        if old_path and old_path != values["reference_image_path"]:
            old_job = str(uuid4())
            self.cleanup_jobs[old_job] = {"event_id": event_id, "path": old_path, "state": "pending"}
        self.challenges[event_id] = {**values, "id": str(uuid4()), "event_id": event_id, "is_active": True}
        if event_id == EVENT_ID: self.challenge = self.challenges[event_id]
        self.references[values["reference_image_path"]] = self.uploaded[-1][1]
        self.cleanup_jobs[job_id]["state"] = "completed"
        self.audits.append((actor_id, "reference.replaced", "challenge", self.challenges[event_id]["id"], {}))
        return {k: self.challenges[event_id][k] for k in ("id", "event_id", "title", "is_active")}

    def find_participant(self, event_id, code_hash):
        return next((p for p in self.participants.values() if p["event_id"] == event_id and p["participant_code_hash"] == code_hash), None)

    def create_participant(self, event_id, display_name, code_hash):
        row = {"id": str(uuid4()), "event_id": event_id, "display_name": display_name, "participant_code_hash": code_hash, "created_at": datetime.now(timezone.utc).isoformat()}
        self.participants[row["id"]] = row
        return row

    def upload_reference(self, path, data, content_type):
        if self.fail_upload:
            raise DatabaseUnavailable("simulated storage failure")
        self.uploaded.append((path, data, content_type))
        self.references[path] = data
    def download_reference(self, path): return self.references[path]

    def record_submission(self, values):
        with self.lock:
            if any(s["p_event_id"] == values["p_event_id"] and s["p_participant_id"] == values["p_participant_id"] and (s["p_idempotency_key_hash"] == values["p_idempotency_key_hash"] or s["p_candidate_image_hash"] == values["p_candidate_image_hash"]) for s in self.submissions):
                raise CompetitionConflict("Duplicate or replayed submission.")
            event = self.events[values["p_event_id"]]
            attempts = sum(s["p_event_id"] == values["p_event_id"] and s["p_participant_id"] == values["p_participant_id"] for s in self.submissions)
            if attempts >= event["max_attempts"]:
                raise CompetitionConflict("Attempt limit reached.")
            submission_id = str(uuid4())
            row = {**values, "id": submission_id, "status": "pending", "submitted_at": datetime.now(timezone.utc).isoformat()}
            self.submissions.append(row)
            return submission_id

    def participant_history(self, event_id, participant_id):
        return [{"id": s["id"], "similarity_score": s["p_similarity_score"], "classification": s["p_classification"], "status": s["status"], "submitted_at": s["submitted_at"]} for s in self.submissions if s["p_event_id"] == event_id and s["p_participant_id"] == participant_id]

    def public_leaderboard(self, event_id, page, page_size):
        best = {}
        for row in self.submissions:
            if row["p_event_id"] == event_id and row["status"] == "verified":
                current = best.get(row["p_participant_id"])
                if current is None or row["p_similarity_score"] > current["p_similarity_score"]: best[row["p_participant_id"]] = row
        rows = [{"display_name": self.participants[pid]["display_name"], "similarity_score": row["p_similarity_score"], "classification": row["p_classification"], "submitted_at": row["submitted_at"], "_id": row["id"]} for pid, row in best.items()]
        rows.sort(key=lambda r: (-r["similarity_score"], r["submitted_at"], r["_id"]))
        public = [{"rank": i + 1, **{k: v for k, v in row.items() if k != "_id"}} for i, row in enumerate(rows)]
        start = (page - 1) * page_size
        return public[start:start + page_size], len(public)

    def moderation_queue(self, event_id, status, page, page_size):
        rows = []
        for row in self.submissions:
            if row["p_event_id"] == event_id and row["status"] == status:
                participant = self.participants[row["p_participant_id"]]
                rows.append({"id": row["id"], "event_id": event_id, "participant_id": participant["id"], "display_name": participant["display_name"], "similarity_score": row["p_similarity_score"], "phash_score": row["p_phash_score"], "ssim_score": row["p_ssim_score"], "orb_score": row["p_orb_score"], "classification": row["p_classification"], "status": row["status"], "submitted_at": row["submitted_at"]})
        return rows[(page-1)*page_size:page*page_size], len(rows)

    def moderate_submission(self, actor_id, event_id, submission_id, new_status):
        row = next((s for s in self.submissions if s["id"] == submission_id and s["p_event_id"] == event_id and s["status"] == "pending"), None)
        if row is None: return None
        row["status"] = new_status
        self.audits.append((actor_id, f"submission.{new_status}", "submission", submission_id, {}))
        return {"id": submission_id, "event_id": event_id, "status": new_status}
    def remove_reference(self, actor_id, event_id):
        if not self.challenge:
            return False
        challenge = self.challenges.pop(event_id, None)
        if not challenge: return False
        path = challenge["reference_image_path"]
        if event_id == EVENT_ID: self.challenge = None
        self.cleanup_jobs[str(uuid4())] = {"event_id": event_id, "path": path, "state": "pending"}
        self.audits.append((actor_id, "reference.removed", "event", event_id, {}))
        return True


repo = MemoryRepository()
app.dependency_overrides[get_repository] = lambda: repo
app.dependency_overrides[admin_access] = lambda: OWNER
client = TestClient(app)


@pytest.fixture(autouse=True)
def reset_rate_limit_buckets():
    global repo
    repo = MemoryRepository()
    with limiter._lock:
        limiter._requests.clear()
    repo.shared_rate_counts.clear()


def test_public_event_listing_and_details_are_available():
    listed = client.get("/api/v1/events")
    detail = client.get(f"/api/v1/events/{EVENT_ID}")
    assert listed.status_code == detail.status_code == 200
    assert listed.json()["items"][0]["name"] == "Match Day"
    assert detail.json()["challenge"]["reference_revealed"] is False
    assert "reference_image_path" not in detail.text


def test_admin_event_creation_uses_server_actor_and_hidden_draft_defaults():
    response = client.post("/api/v1/admin/events", json={"name": "New Event", "created_by": "attacker", "status": "active"})
    assert response.status_code == 422
    response = client.post("/api/v1/admin/events", json={"name": "New Event"})
    assert response.status_code == 201
    assert response.json()["created_by"] == OWNER["id"]
    assert response.json()["status"] == "draft"
    assert response.json()["reference_visibility"] == "hidden"
    naive_time = client.post("/api/v1/admin/events", json={"name": "Naive Window", "starts_at": "2027-01-01T12:00:00"})
    assert naive_time.status_code == 422


def test_admin_can_read_owned_draft_event_without_storage_path():
    draft = repo.create_event({"name": "Private Draft", "description": "", "created_by": OWNER["id"], "status": "draft", "reference_visibility": "hidden", "max_attempts": 1, "starts_at": None, "ends_at": None})
    response = client.get(f"/api/v1/admin/events/{draft['id']}")
    assert response.status_code == 200
    assert response.json()["event"]["name"] == "Private Draft"
    assert "reference_image_path" not in response.text


def test_admin_authentication_and_event_ownership():
    app.dependency_overrides.pop(admin_access, None)
    no_auth = client.get("/api/v1/admin/events")
    app.dependency_overrides[admin_access] = lambda: OTHER
    forbidden = client.patch(f"/api/v1/admin/events/{EVENT_ID}", json={"name": "Taken"})
    app.dependency_overrides[admin_access] = lambda: OWNER
    owned = client.patch(f"/api/v1/admin/events/{EVENT_ID}", json={"name": "Updated"})
    assert no_auth.status_code == 401
    assert forbidden.status_code == 404
    assert owned.status_code == 200
    app.dependency_overrides[admin_access] = lambda: ADMIN
    admin_update = client.patch(f"/api/v1/admin/events/{EVENT_ID}", json={"description": "Admin can manage any event"})
    assert admin_update.status_code == 200
    app.dependency_overrides[admin_access] = lambda: OWNER


def test_reference_upload_validates_image_before_storage_write():
    repo.events[EVENT_ID]["status"] = "draft"
    response = client.post(f"/api/v1/admin/events/{EVENT_ID}/reference", files={"image": ("bad.png", b"not an image", "image/png")})
    assert response.status_code == 400
    assert not repo.uploaded
    repo.events[EVENT_ID]["status"] = "active"


def test_reference_upload_enforces_byte_and_pixel_limits(monkeypatch):
    from app.events import router as event_router
    repo.events[EVENT_ID]["status"] = "draft"
    monkeypatch.setattr(event_router.settings, "max_upload_bytes", 20)
    too_large = client.post(f"/api/v1/admin/events/{EVENT_ID}/reference", files={"image": ("large.png", png(), "image/png")})
    assert too_large.status_code == 400
    monkeypatch.setattr(event_router.settings, "max_upload_bytes", 10 * 1024 * 1024)
    monkeypatch.setattr(event_router.settings, "max_pixels", 100)
    too_many_pixels = client.post(f"/api/v1/admin/events/{EVENT_ID}/reference", files={"image": ("pixels.png", png(), "image/png")})
    assert too_many_pixels.status_code == 400
    assert not repo.uploaded
    monkeypatch.setattr(event_router.settings, "max_pixels", 25_000_000)
    repo.events[EVENT_ID]["status"] = "active"


def test_reference_upload_uses_private_server_generated_path():
    repo.events[EVENT_ID]["status"] = "draft"
    response = client.post(f"/api/v1/admin/events/{EVENT_ID}/reference", files={"image": ("ref.png", png(), "image/png")})
    assert response.status_code == 201
    path, data, mime = repo.uploaded[-1]
    assert path.startswith(f"{EVENT_ID}/") and path.endswith(".png")
    assert data == png() and mime == "image/png"
    repo.events[EVENT_ID]["status"] = "active"


def test_reference_format_is_detected_from_image_bytes_not_mime_header():
    repo.events[EVENT_ID]["status"] = "draft"
    response = client.post(f"/api/v1/admin/events/{EVENT_ID}/reference", files={"image": ("spoofed.jpg", png(), "image/jpeg")})
    assert response.status_code == 201
    path, _, mime = repo.uploaded[-1]
    assert path.endswith(".png")
    assert path.startswith(f"{EVENT_ID}/")
    assert mime == "image/png"
    repo.events[EVENT_ID]["status"] = "active"


def test_failed_storage_upload_leaves_durable_cleanup_intent_without_audit():
    repo.events[EVENT_ID]["status"] = "draft"
    repo.fail_upload = True
    audits_before = len(repo.audits)
    response = client.post(f"/api/v1/admin/events/{EVENT_ID}/reference", files={"image": ("ref.png", png(), "image/png")})
    assert response.status_code == 503
    staged = [job for job in repo.cleanup_jobs.values() if job["state"] == "staged"]
    assert len(staged) == 1
    assert len(repo.audits) == audits_before
    repo.fail_upload = False
    repo.events[EVENT_ID]["status"] = "active"


def test_failed_challenge_insert_queues_and_cleans_orphaned_upload_without_audit():
    repo.events[EVENT_ID]["status"] = "draft"
    repo.fail_challenge_write = True
    audits_before = len(repo.audits)
    uploads_before = len(repo.uploaded)
    response = client.post(f"/api/v1/admin/events/{EVENT_ID}/reference", files={"image": ("ref.png", png(), "image/png")})
    assert response.status_code == 503
    assert len(repo.uploaded) == uploads_before
    assert repo.deleted_paths[-1].startswith(f"{EVENT_ID}/")
    assert len(repo.audits) == audits_before
    repo.fail_challenge_write = False
    repo.events[EVENT_ID]["status"] = "active"


def test_registration_returns_one_time_code_and_stores_hash_only():
    response = client.post(f"/api/v1/events/{EVENT_ID}/register", json={"display_name": "  Ada  "})
    assert response.status_code == 201
    code = response.json()["participant_code"]
    assert len(code) >= 32
    stored = next(iter(repo.participants.values()))
    assert stored["display_name"] == "Ada"
    assert stored["participant_code_hash"] != code
    assert "participant_code_hash" not in response.text


def test_complete_mocked_competition_lifecycle():
    created = client.post("/api/v1/admin/events", json={"name": "Lifecycle Cup", "description": "Match the reference", "max_attempts": 2})
    assert created.status_code == 201
    event_id = created.json()["id"]
    uploaded = client.post(f"/api/v1/admin/events/{event_id}/reference", files={"image": ("reference.png", png("orange"), "image/png")})
    assert uploaded.status_code == 201
    activated = client.patch(f"/api/v1/admin/events/{event_id}", json={"status": "active"})
    assert activated.status_code == 200

    registered = client.post(f"/api/v1/events/{event_id}/register", json={"display_name": "Ada"})
    assert registered.status_code == 201
    participant_code = registered.json()["participant_code"]
    submitted = client.post(f"/api/v1/events/{event_id}/submit", headers={"X-Participant-Code": participant_code, "Idempotency-Key": "lifecycle-entry-0001"}, files={"image": ("candidate.png", png("orange"), "image/png")})
    assert submitted.status_code == 201
    assert 0 <= submitted.json()["score"] <= 100
    assert submitted.json()["status"] == "pending"

    history = client.get(f"/api/v1/events/{event_id}/me/submissions", headers={"X-Participant-Code": participant_code})
    assert history.status_code == 200 and len(history.json()["items"]) == 1
    assert "participant_code" not in history.text and "participant_id" not in history.text
    leaderboard_before = client.get(f"/api/v1/events/{event_id}/leaderboard")
    assert leaderboard_before.status_code == 200 and leaderboard_before.json()["items"] == []

    pending = client.get(f"/api/v1/admin/events/{event_id}/submissions")
    assert pending.status_code == 200 and pending.json()["items"][0]["display_name"] == "Ada"
    submission_id = pending.json()["items"][0]["id"]
    approved = client.patch(f"/api/v1/admin/events/{event_id}/submissions/{submission_id}", json={"status": "verified"})
    assert approved.status_code == 200
    leaderboard_after = client.get(f"/api/v1/events/{event_id}/leaderboard")
    assert leaderboard_after.status_code == 200
    assert leaderboard_after.json()["items"][0]["display_name"] == "Ada"
    assert set(leaderboard_after.json()["items"][0]) == {"rank", "display_name", "similarity_score", "classification", "submitted_at"}

    rejected_participant = client.post(f"/api/v1/events/{event_id}/register", json={"display_name": "Lin"}).json()
    rejected_submit = client.post(f"/api/v1/events/{event_id}/submit", headers={"X-Participant-Code": rejected_participant["participant_code"], "Idempotency-Key": "lifecycle-entry-0002"}, files={"image": ("different.png", png("blue"), "image/png")})
    assert rejected_submit.status_code == 201
    rejected_queue = client.get(f"/api/v1/admin/events/{event_id}/submissions")
    rejected_id = rejected_queue.json()["items"][0]["id"]
    rejected = client.patch(f"/api/v1/admin/events/{event_id}/submissions/{rejected_id}", json={"status": "rejected"})
    assert rejected.status_code == 200
    assert client.get(f"/api/v1/events/{event_id}/leaderboard").json()["items"][0]["display_name"] == "Ada"


def test_blank_display_names_are_rejected():
    response = client.post(f"/api/v1/events/{EVENT_ID}/register", json={"display_name": "   "})
    assert response.status_code == 422


def registered_code():
    result = client.post(f"/api/v1/events/{EVENT_ID}/register", json={"display_name": "Pat"})
    return result.json()["participant_code"]


def test_invalid_participant_code_is_rejected():
    response = client.post(f"/api/v1/events/{EVENT_ID}/submit", headers={"X-Participant-Code": "x" * 40, "Idempotency-Key": "request-1234567890"}, files={"image": ("candidate.png", png(), "image/png")})
    assert response.status_code == 401
    assert not repo.submissions


def test_invalid_idempotency_key_is_rejected():
    code = registered_code()
    response = client.post(f"/api/v1/events/{EVENT_ID}/submit", headers={"X-Participant-Code": code, "Idempotency-Key": "short"}, files={"image": ("candidate.png", png(), "image/png")})
    assert response.status_code == 400
    assert not repo.submissions


def test_registration_and_submission_enforce_event_window():
    repo.events[EVENT_ID]["starts_at"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    registration = client.post(f"/api/v1/events/{EVENT_ID}/register", json={"display_name": "Future"})
    assert registration.status_code == 403
    repo.events[EVENT_ID]["starts_at"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    repo.events[EVENT_ID]["ends_at"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    code = registered_code()
    repo.events[EVENT_ID]["ends_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    submission = client.post(f"/api/v1/events/{EVENT_ID}/submit", headers={"X-Participant-Code": code, "Idempotency-Key": "request-window-1234"}, files={"image": ("candidate.png", png(), "image/png")})
    assert submission.status_code == 403
    repo.events[EVENT_ID]["ends_at"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()


def test_submission_is_server_scored_and_client_score_is_ignored(monkeypatch):
    from app.events import router as event_router
    from app.similarity import ComparisonResult

    seen = {}
    def fake_compare(first, second):
        seen["images"] = (first, second)
        return ComparisonResult(98.5, "Very similar", {"perceptual_hash": 97.0, "structural_similarity": 99.0, "orb_features": 100.0}, "not-public")

    monkeypatch.setattr(event_router, "compare_images", fake_compare)
    code = registered_code()
    response = client.post(f"/api/v1/events/{EVENT_ID}/submit?score=0", headers={"X-Participant-Code": code, "Idempotency-Key": "request-scored-12345"}, files={"image": ("candidate.png", png(), "image/png"), "score": (None, "0")})
    assert response.status_code == 201
    assert response.json()["score"] == 98.5
    assert response.json()["status"] == "pending"
    recorded = repo.submissions[-1]
    assert recorded["p_similarity_score"] == 98.5
    assert "difference_image" not in response.json()
    assert seen["images"][0].size == seen["images"][1].size


def test_attempt_limit_and_replay_are_rejected():
    code = registered_code()
    headers = {"X-Participant-Code": code, "Idempotency-Key": "request-once-123456"}
    first = client.post(f"/api/v1/events/{EVENT_ID}/submit", headers=headers, files={"image": ("one.png", png(), "image/png")})
    replay = client.post(f"/api/v1/events/{EVENT_ID}/submit", headers=headers, files={"image": ("one.png", png(), "image/png")})
    assert first.status_code == 201
    assert replay.status_code == 409


def test_concurrent_submission_attempts_cannot_exceed_limit():
    code = registered_code()
    def send(n):
        return client.post(f"/api/v1/events/{EVENT_ID}/submit", headers={"X-Participant-Code": code, "Idempotency-Key": f"parallel-request-{n:02d}"}, files={"image": ("candidate.png", png("blue" if n else "orange"), "image/png")})
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(send, [0, 1]))
    assert sorted(response.status_code for response in responses) == [201, 409]


def test_duplicate_image_with_new_key_is_rejected():
    code = registered_code()
    first = client.post(f"/api/v1/events/{EVENT_ID}/submit", headers={"X-Participant-Code": code, "Idempotency-Key": "duplicate-first-1234"}, files={"image": ("candidate.png", png(), "image/png")})
    repo.events[EVENT_ID]["max_attempts"] = 2
    second = client.post(f"/api/v1/events/{EVENT_ID}/submit", headers={"X-Participant-Code": code, "Idempotency-Key": "duplicate-second-123"}, files={"image": ("candidate.png", png(), "image/png")})
    assert first.status_code == 201
    assert second.status_code == 409
    repo.events[EVENT_ID]["max_attempts"] = 1


def test_leaderboard_exposes_only_public_fields():
    response = client.get(f"/api/v1/events/{EVENT_ID}/leaderboard")
    participant_code = registered_code()
    participant = repo.find_participant(EVENT_ID, __import__("app.events.service", fromlist=["code_hash"]).code_hash(participant_code))
    repo.submissions.append({"id":"verified-1", "p_event_id":EVENT_ID, "p_participant_id":participant["id"], "p_similarity_score":91.2, "p_classification":"Very similar", "status":"verified", "submitted_at":"2026-01-01T00:00:00Z"})
    response = client.get(f"/api/v1/events/{EVENT_ID}/leaderboard")
    assert response.status_code == 200
    assert set(response.json()["items"][0]) == {"rank", "display_name", "similarity_score", "classification", "submitted_at"}
    assert "participant_id" not in response.text
    assert "participant_code" not in response.text


def test_participant_history_requires_code_and_returns_only_own_public_result_fields():
    missing = client.get(f"/api/v1/events/{EVENT_ID}/me/submissions")
    code = registered_code()
    valid = client.get(f"/api/v1/events/{EVENT_ID}/me/submissions", headers={"X-Participant-Code": code})
    assert missing.status_code == 401
    assert valid.status_code == 200
    assert "participant_code_hash" not in valid.text


def test_missing_supabase_configuration_returns_safe_503(monkeypatch):
    from app.events import router as event_router
    app.dependency_overrides.pop(get_repository, None)
    def missing_database():
        raise event_router.SupabaseNotConfigured("missing")
    monkeypatch.setattr(event_router, "get_database", missing_database)
    response = client.get("/api/v1/events")
    assert response.status_code == 503
    assert response.json() == {"detail": "Competition service is not configured."}
    app.dependency_overrides[get_repository] = lambda: repo


def test_cors_allows_event_auth_headers_and_admin_patch():
    response = client.options("/api/v1/admin/events", headers={
        "Origin": "http://localhost:3000", "Access-Control-Request-Method": "PATCH",
        "Access-Control-Request-Headers": "authorization,x-participant-code,idempotency-key",
    })
    assert response.status_code == 200
    assert "PATCH" in response.headers["access-control-allow-methods"]
    assert "authorization" in response.headers["access-control-allow-headers"].lower()


def test_moderation_is_owner_checked_and_audited():
    participant = repo.create_participant(EVENT_ID, "Participant", "a" * 64)
    repo.submissions.append({"id": "sub-1", "p_event_id": EVENT_ID, "p_participant_id": participant["id"], "status": "pending"})
    response = client.patch(f"/api/v1/admin/events/{EVENT_ID}/submissions/sub-1", json={"status": "verified"})
    assert response.status_code == 200
    assert repo.audits[-1][1] == "submission.verified"
    invalid = client.patch(f"/api/v1/admin/events/{EVENT_ID}/submissions/sub-1", json={"status": "pending"})
    assert invalid.status_code == 422
