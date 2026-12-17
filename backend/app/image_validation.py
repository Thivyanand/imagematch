from io import BytesIO
from PIL import Image, UnidentifiedImageError

ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}


class ImageValidationError(ValueError):
    pass


def decode_image(data: bytes, *, max_bytes: int, max_pixels: int, max_dimension: int) -> Image.Image:
    if not data or len(data) > max_bytes:
        raise ImageValidationError("Each image must be non-empty and no larger than 10 MB.")
    try:
        with Image.open(BytesIO(data)) as candidate:
            if candidate.format not in ALLOWED_FORMATS:
                raise ImageValidationError("Only JPG, JPEG, PNG and WEBP images are supported.")
            candidate.verify()
        image = Image.open(BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ImageValidationError("The uploaded file is not a valid, readable image.") from exc
    if image.width > max_dimension or image.height > max_dimension or image.width * image.height > max_pixels:
        raise ImageValidationError("Image dimensions exceed the safe processing limit.")
    return image.convert("RGB")

