from io import BytesIO
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from app.main import app


def image_bytes(transform: str = "base") -> bytes:
    image = Image.new("RGB", (420, 300), "#273449")
    draw = ImageDraw.Draw(image); draw.rectangle((80, 70, 340, 230), fill="#e86f51"); draw.ellipse((150, 100, 250, 200), fill="#f4d35e")
    if transform == "resize": image = image.resize((700, 500))
    buf = BytesIO(); image.save(buf, "PNG"); return buf.getvalue()


client = TestClient(app)


def test_health() -> None:
    assert client.get("/health").json()["status"] == "ok"


def test_similar_generated_transform_scores_high() -> None:
    response = client.post("/api/v1/compare", files={"first": ("a.png", image_bytes(), "image/png"), "second": ("b.png", image_bytes("resize"), "image/png")})
    assert response.status_code == 200
    body = response.json(); assert body["score"] >= 70; assert set(body["metrics"]) == {"perceptual_hash", "structural_similarity", "orb_features"}


def test_rejects_non_image() -> None:
    response = client.post("/api/v1/compare", files={"first": ("a.png", b"not an image", "image/png"), "second": ("b.png", image_bytes(), "image/png")})
    assert response.status_code == 400


def test_original_compare_contract_and_required_multipart_names(monkeypatch) -> None:
    from app import main
    from app.similarity import ComparisonResult
    monkeypatch.setattr(main.limiter, "allow", lambda *args, **kwargs: True)
    monkeypatch.setattr(main, "compare_images", lambda *_: ComparisonResult(88.0, "Very similar", {"perceptual_hash": 90.0, "structural_similarity": 85.0, "orb_features": 89.0}, "data:image/png;base64,AA=="))
    response = client.post("/api/v1/compare", files={"first": ("one.png", image_bytes(), "image/png"), "second": ("two.png", image_bytes(), "image/png")})
    assert response.status_code == 200
    assert set(response.json()) == {"score", "classification", "metrics", "difference_image"}
    assert response.json()["difference_image"] == "data:image/png;base64,AA=="
    wrong_fields = client.post("/api/v1/compare", files={"image1": ("one.png", image_bytes(), "image/png"), "image2": ("two.png", image_bytes(), "image/png")})
    assert wrong_fields.status_code == 422


def test_original_compare_rate_limit_still_rejects_excess_requests(monkeypatch) -> None:
    from app import main
    monkeypatch.setattr(main.limiter, "allow", lambda *args, **kwargs: False)
    response = client.post("/api/v1/compare", files={"first": ("one.png", image_bytes(), "image/png"), "second": ("two.png", image_bytes(), "image/png")})
    assert response.status_code == 429

