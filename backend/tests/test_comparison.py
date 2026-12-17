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

