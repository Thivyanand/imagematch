from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from .config import get_settings
from .image_validation import ImageValidationError, decode_image
from .rate_limit import limiter
from .similarity import compare_images

settings = get_settings()
app = FastAPI(title=settings.app_name, version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=settings.allowed_origins, allow_credentials=False, allow_methods=["POST", "GET"], allow_headers=["Content-Type"])


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "imagematch-api"}


@app.exception_handler(ImageValidationError)
async def image_error_handler(_: Request, exc: ImageValidationError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.post("/api/v1/compare")
async def compare(request: Request, first: UploadFile = File(...), second: UploadFile = File(...)) -> dict:
    client_key = request.client.host if request.client else "unknown"
    if not limiter.allow(client_key, settings.compare_rate_limit, settings.compare_rate_window_seconds):
        raise HTTPException(status_code=429, detail="Too many comparisons. Please try again shortly.")
    first_data = await first.read(); second_data = await second.read()
    first_image = decode_image(first_data, max_bytes=settings.max_upload_bytes, max_pixels=settings.max_pixels, max_dimension=settings.max_dimension)
    second_image = decode_image(second_data, max_bytes=settings.max_upload_bytes, max_pixels=settings.max_pixels, max_dimension=settings.max_dimension)
    result = compare_images(first_image, second_image)
    return {"score": result.score, "classification": result.classification, "metrics": result.metrics, "difference_image": result.difference_image}

