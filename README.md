# ImageMatch

ImageMatch is a public image similarity comparison platform. Phase 1 includes a polished comparison homepage and a working FastAPI comparison service. Uploaded images are decoded and compared in memory, then discarded.

## Run locally

Prerequisites: Node.js 20+, Python 3.12+, and a virtual environment tool.

```bash
cp backend/.env.example backend/.env
python3 -m venv backend/.venv
source backend/.venv/bin/activate
pip install -r backend/requirements.txt
uvicorn app.main:app --reload --app-dir backend
```

In another terminal:

```bash
cp frontend/.env.example frontend/.env.local
cd frontend
npm install
npm run dev
```

Open http://localhost:3000. API health is available at http://localhost:8000/health.

## Verification

```bash
PYTHONPATH=backend pytest backend/tests -q
cd frontend && npm test && npm run build
```

## Architecture notes

- `frontend/` is a Next.js App Router TypeScript application with Tailwind CSS.
- `backend/` is a FastAPI service. The current development adapter is intentionally in-memory and requires no Supabase credentials.
- The comparison score is a calibrated 0–100 signal, not a probability. It uses a structural-similarity anchor, perceptual-hash resilience to recompression, and ORB local-feature confirmation. A low structural match caps the ensemble to reduce false positives.
- Upload validation checks file decoding and signatures through Pillow, supported formats, byte size, dimensions, and decompressed pixel count. The API also includes a process-local rate limiter.
- The visual result currently returns an in-memory difference image as a data URL for the browser. No upload is persisted.

## Phase 2 database foundation

Phase 2 migrations are in `migrations/`. Apply them manually to a Supabase project only after reviewing the SQL. No live project is configured or contacted by the repository tests. The migration creates a private `reference-images` Storage bucket, denies browser access to base tables, and exposes only narrow public views for event listings, challenge details, and verified leaderboard rows. The submission RPC serializes attempts per participant and enforces event windows and attempt limits inside the database transaction.

Set `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` only in the backend environment. The service-role key bypasses RLS and must never be placed in frontend configuration or exposed to browsers. Organizer API dependencies verify bearer tokens through Supabase Auth and then read the server-managed profile role. Organizer profiles must be provisioned by a trusted operator. Database integration is considered unconfigured until these migrations have been applied and tested against a Supabase project.

The backend event API includes `GET /api/v1/events`, event details and revealed-reference delivery, organizer event management under `/api/v1/admin/events`, reference uploads, participant registration/submission/history, public paginated leaderboards, and pending-submission moderation. Submission requests require `X-Participant-Code` and a fresh `Idempotency-Key`; the key and candidate byte hash are stored only as SHA-256 hashes. New submissions enter `pending` moderation and appear on public rankings only after verification.

For multi-worker deployment, apply migration `003_backend_hardening.sql`: registration, submissions, history, and admin requests then consume atomic shared database quotas. The original `/api/v1/compare` limiter remains process-local; run that endpoint with one worker or enforce its quota at a shared edge gateway. Behind a reverse proxy, configure Uvicorn proxy headers with only the actual trusted proxy addresses in `--forwarded-allow-ips` so request IP quotas cannot be forged by arbitrary `X-Forwarded-For` headers. Wildcard CORS origins are rejected.

## Docker

The frontend and backend each have a Dockerfile. Run them together with:

```bash
docker compose up --build
```

## Remaining product phases

Leaderboard persistence and verified participant identity, Supabase/Postgres adapter, admin authentication and moderation, richer results routing, rotation/crop-specific calibration fixtures, production distributed rate limiting, and deployment-specific CORS/observability remain for Phase 2.
