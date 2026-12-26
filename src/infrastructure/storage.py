"""Photos on this computer. They are served at /media, see main.py."""
import hashlib
import io
import os
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from domain.exceptions import InvalidInputError

FOLDER = Path(os.getenv("BROCCO_HOME") or Path(__file__).parent.parent.parent) / "media"
MAX_BYTES = 20_000_000
MAX_SIDE = 1600


def save_photo(content: bytes) -> str:
    """Shrinks the photo, removes hidden data such as the place it was taken, and returns its address."""
    if len(content) > MAX_BYTES:
        raise InvalidInputError("The photo is larger than 20 MB.")
    try:
        image = ImageOps.exif_transpose(Image.open(io.BytesIO(content))).convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise InvalidInputError("This file is not a photo.") from None
    if min(image.size) < 400:
        raise InvalidInputError("The photo is too small. It needs at least 400 pixels on each side.")
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    image.save(out, "WEBP", quality=82)
    # Named after its content, so the same photo is only stored once.
    name = f"{hashlib.sha256(out.getvalue()).hexdigest()[:24]}.webp"
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / name).write_bytes(out.getvalue())
    return f"/media/{name}"
