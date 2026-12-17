import asyncio
from contextlib import asynccontextmanager
import logging
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from .config import get_settings
from .image_validation import ImageValidationError, decode_image
from .rate_limit import limiter
from .similarity import compare_images
from .events.repository import DatabaseUnavailable
from .events.router import router as events_router
from .events.repository import SupabaseCompetitionRepository
from .database import get_database
from .request_limits import RequestBodyLimitMiddleware

settings = get_settings()


async def _reference_cleanup_worker():
    while True:
        await asyncio.sleep(30)
        try:
            await asyncio.to_thread(lambda: SupabaseCompetitionRepository(get_database()).process_reference_cleanup())
        except Exception:
            logging.getLogger("imagematch.cleanup").warning("Reference cleanup pass failed; queued jobs will be retried.")


@asynccontextmanager
async def lifespan(_app):
    task = asyncio.create_task(_reference_cleanup_worker())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.add_middleware(RequestBodyLimitMiddleware, max_upload_bytes=settings.max_upload_bytes)
app.include_router(events_router)
app.add_middleware(CORSMiddleware, allow_origins=settings.allowed_origins, allow_credentials=False, allow_methods=["POST", "GET", "PATCH", "DELETE"], allow_headers=["Content-Type", "Authorization", "X-Participant-Code", "Idempotency-Key"])


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "imagematch-api"}


@app.exception_handler(ImageValidationError)
async def image_error_handler(_: Request, exc: ImageValidationError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(DatabaseUnavailable)
async def database_error_handler(_: Request, __: DatabaseUnavailable) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "Competition storage is temporarily unavailable."})


@app.post("/api/v1/compare")
async def compare(request: Request, first: UploadFile = File(...), second: UploadFile = File(...)) -> dict:
    client_key = request.client.host if request.client else "unknown"
    if not limiter.allow(client_key, settings.compare_rate_limit, settings.compare_rate_window_seconds):
        raise HTTPException(status_code=429, detail="Too many comparisons. Please try again shortly.")
    first_data = await first.read(settings.max_upload_bytes + 1); second_data = await second.read(settings.max_upload_bytes + 1)
    first_image = decode_image(first_data, max_bytes=settings.max_upload_bytes, max_pixels=settings.max_pixels, max_dimension=settings.max_dimension)
    second_image = decode_image(second_data, max_bytes=settings.max_upload_bytes, max_pixels=settings.max_pixels, max_dimension=settings.max_dimension)
    result = compare_images(first_image, second_image)
    return {"score": result.score, "classification": result.classification, "metrics": result.metrics, "difference_image": result.difference_image}

