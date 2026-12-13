import io

import cv2
import numpy as np
from PIL import Image

from .engines import Engine, Span


class BadImage(Exception):
    pass


def load_png(data: bytes, max_pixels: int) -> Image.Image:
    """Decode with Pillow restricted to PNG; the size check runs on the header before any pixel decode."""
    try:
        img = Image.open(io.BytesIO(data), formats=["PNG"])
        if img.width * img.height > max_pixels:
            raise BadImage("too_many_pixels")
        img.load()
    except BadImage:
        raise
    except Exception as e:  # unidentified, truncated or bomb: all the same to the caller
        raise BadImage("not_a_png") from e
    if "A" in img.getbands():  # flatten transparency onto white
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, "white")
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return img.convert("RGB")


def quality(img: Image.Image, spans: list[Span]) -> dict[str, float]:
    gray = cv2.cvtColor(np.asarray(img.convert("RGB")), cv2.COLOR_RGB2GRAY)
    return {
        "blur": float(cv2.Laplacian(gray, cv2.CV_64F).var()),
        "mean_conf": float(np.mean([s.conf for s in spans])) if spans else 0.0,
    }


def _mean(spans: list[Span]) -> float:
    return float(np.mean([s.conf for s in spans])) if spans else 0.0


def _vertical(spans: list[Span], line_level: bool) -> float:
    """Share of multi-character spans much taller than wide: a sideways page. Only meaningful for line-level engines;
    block-level ones legitimately return tall boxes (both current engines are line-level)."""
    long = [s for s in spans if len(s.text) >= 3]
    if not line_level or not long:
        return 0.0
    return sum(1 for s in long if (s.bbox[3] - s.bbox[1]) > 1.5 * (s.bbox[2] - s.bbox[0])) / len(long)


# Retry trigger. With the angle classifier off, an upside-down page was measured at mean_conf 0.57-0.65 (upright
# pages score > 0.95), so the brief's 0.5 would miss it. 0.8 catches it; poor but upright scans (0.5-0.8) also trigger
# the extra reads, which cost time only: a rotated candidate must beat 0 degrees by ROTATION_MARGIN to replace it.
RETRY_BELOW = 0.8
ROTATION_MARGIN = 0.15  # relative: candidate score must exceed upright score * (1 + margin)


def _score(spans: list[Span], line_level: bool) -> float:
    """Confidence-weighted recognised characters (sum of conf * len(text)), zeroed for sideways line layouts. Unlike a
    plain mean, a few spurious high-confidence spans from a garbage read cannot outscore a fuller correct read."""
    return sum(s.conf * len(s.text) for s in spans) * (1.0 - _vertical(spans, line_level))


def fix_rotation(img: Image.Image, engine: Engine, rotate: bool = True) -> tuple[Image.Image, int, list[Span]]:
    """Read at 0 degrees; if mean_conf < RETRY_BELOW or most lines run vertically, try 90/180/270 (PIL counter-clockwise)
    and keep the best by _score, but only if it beats the 0-degree score by ROTATION_MARGIN. rotate=False: one read
    only (contracts §7: stacked evidence crops).
    Returns the image the boxes refer to, which is `img` itself unless an engine supplied its own corrected frame."""
    def read(im: Image.Image) -> tuple[Image.Image, list[Span], float]:
        spans, frame = engine.read(im)
        return (frame if frame is not None else im), spans, _score(spans, engine.line_level)

    frame, spans, score = read(img)
    if not rotate or (_mean(spans) >= RETRY_BELOW and _vertical(spans, engine.line_level) <= 0.5):
        return frame, 0, spans
    best = None
    for angle in (90, 180, 270):
        f, s, sc = read(img.rotate(angle, expand=True))
        if sc > score * (1 + ROTATION_MARGIN) and (best is None or sc > best[3]):
            best = (f, angle, s, sc)
    return best[:3] if best else (frame, 0, spans)
