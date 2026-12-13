"""Scan-like degradation: skew up to 3 degrees, blur, JPEG compression, speckle.

Augraphy supplies one extra ink/photocopy layer when it imports and runs; the OpenCV
chain below is always applied and is the documented fallback.
"""
import random

import cv2
import numpy as np
from PIL import Image


def _augraphy(a: np.ndarray) -> np.ndarray:
    try:
        from augraphy import InkBleed, SubtleNoise

        # augmentations called directly: AugraphyPipeline writes an augraphy_cache/ dir into the cwd
        for aug in (InkBleed(p=0.6), SubtleNoise(p=1.0)):
            r = aug(a)  # InkBleed returns None when it skips itself
            a = a if r is None else r
        return a
    except Exception:  # ponytail: fall back to the OpenCV chain alone
        return a


def degrade(img: Image.Image, rng: random.Random) -> Image.Image:
    a = np.asarray(img.convert("L"))
    random.seed(rng.random())  # augraphy draws from the global generators
    np.random.seed(rng.randrange(2**32))
    h, w = a.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), rng.uniform(-3, 3), 1.0)
    a = cv2.warpAffine(a, m, (w, h), flags=cv2.INTER_LINEAR, borderValue=255)
    a = _augraphy(a)
    a = cv2.GaussianBlur(a, (0, 0), rng.uniform(0.4, 1.2))
    gen = np.random.default_rng(rng.randrange(2**32))
    a = np.clip(a.astype(np.int16) + gen.normal(0, rng.uniform(2, 8), a.shape), 0, 255).astype(np.uint8)
    spk = gen.random(a.shape) < rng.uniform(0.0005, 0.003)  # speckle
    a[spk] = gen.choice([0, 255], spk.sum())
    ok, buf = cv2.imencode(".jpg", a, [cv2.IMWRITE_JPEG_QUALITY, rng.randint(30, 70)])
    return Image.fromarray(cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE))
