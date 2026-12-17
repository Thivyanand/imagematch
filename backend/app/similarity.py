from dataclasses import dataclass
from io import BytesIO
import base64
import cv2
import imagehash
import numpy as np
from PIL import Image, ImageChops, ImageEnhance
from skimage.metrics import structural_similarity


@dataclass
class ComparisonResult:
    score: float
    classification: str
    metrics: dict[str, float]
    difference_image: str


def _normalized_hash_score(first: Image.Image, second: Image.Image) -> float:
    distance = imagehash.phash(first, hash_size=16) - imagehash.phash(second, hash_size=16)
    raw = max(0.0, 1.0 - distance / 256)
    return round((raw ** 2.2) * 100, 2)


def _ssim_score(first: Image.Image, second: Image.Image) -> float:
    first_gray = np.asarray(first.resize((512, 512)).convert("L"), dtype=np.float32) / 255
    second_gray = np.asarray(second.resize((512, 512)).convert("L"), dtype=np.float32) / 255
    value = structural_similarity(first_gray, second_gray, data_range=1.0)
    return round(max(0.0, min(1.0, float(value))) * 100, 2)


def _orb_score(first: Image.Image, second: Image.Image) -> float:
    detector = cv2.ORB_create(nfeatures=1000)
    first_gray = cv2.cvtColor(np.asarray(first), cv2.COLOR_RGB2GRAY)
    second_gray = cv2.cvtColor(np.asarray(second), cv2.COLOR_RGB2GRAY)
    keypoints_a, descriptors_a = detector.detectAndCompute(first_gray, None)
    keypoints_b, descriptors_b = detector.detectAndCompute(second_gray, None)
    if descriptors_a is None or descriptors_b is None or not keypoints_a or not keypoints_b:
        return 0.0
    matches = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(descriptors_a, descriptors_b, k=2)
    good = [a for a, b in matches if a.distance < 0.74 * b.distance]
    coverage = len(good) / max(12.0, min(len(keypoints_a), len(keypoints_b)) * 0.18)
    return round(min(100.0, 100.0 * (1 - np.exp(-coverage))), 2)


def _difference_data_url(first: Image.Image, second: Image.Image) -> str:
    size = (640, 420)
    a = first.resize(size); b = second.resize(size)
    canvas = ImageEnhance.Contrast(ImageChops.difference(a, b)).enhance(2.4)
    output = BytesIO(); canvas.save(output, format="JPEG", quality=78)
    return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii")


def compare_images(first: Image.Image, second: Image.Image) -> ComparisonResult:
    metrics = {"perceptual_hash": _normalized_hash_score(first, second), "structural_similarity": _ssim_score(first, second), "orb_features": _orb_score(first, second)}
    anchor = 0.58 * metrics["structural_similarity"] + 0.27 * metrics["perceptual_hash"] + 0.15 * metrics["orb_features"]
    if metrics["structural_similarity"] < 35:
        anchor *= 0.55
    score = round(max(0.0, min(100.0, anchor)), 1)
    classification = "Very similar" if score >= 88 else "Similar" if score >= 70 else "Possibly related" if score >= 45 else "Not similar"
    return ComparisonResult(score, classification, metrics, _difference_data_url(first, second))

