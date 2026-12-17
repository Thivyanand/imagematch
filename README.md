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

## Docker

The frontend and backend each have a Dockerfile. Run them together with:

```bash
docker compose up --build
```

## Remaining product phases

Leaderboard persistence and verified participant identity, Supabase/Postgres adapter, admin authentication and moderation, richer results routing, rotation/crop-specific calibration fixtures, production distributed rate limiting, and deployment-specific CORS/observability remain for Phase 2.
