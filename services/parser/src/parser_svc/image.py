"""Image page decoding. Runs only inside pages_child (killable process)."""
from pathlib import Path

from PIL import Image

from .limits import Limits, Reject, as_reject
from .pdf import MAX_SIDE_PX
from .sniff import IMAGE_FORMATS

TARGET_SIDE_PX = 1000  # small images are upscaled by the smallest integer factor reaching this
_T = Image.Transpose
_TURN = {2: _T.FLIP_LEFT_RIGHT, 3: _T.ROTATE_180, 4: _T.FLIP_TOP_BOTTOM, 5: _T.TRANSPOSE, 6: _T.ROTATE_270,
         7: _T.TRANSVERSE, 8: _T.ROTATE_90}  # EXIF orientation -> transform, as in ImageOps.exif_transpose
_ALPHA = ("RGBA", "LA", "PA", "RGBa", "La")


def page_count(im: Image.Image, limits: Limits) -> int:
    """Only TIFF frames are pages. Animation frames (GIF, WebP, APNG) and an MPO's extra views are not:
    those are one page, the first frame. Walks at most MAX_PDF_PAGES + 1 TIFF directories, one at a time
    (seek reads only the directory, no pixels). Not n_frames: after a failed seek Pillow reports the seek
    target + 1 there, so every multi-page TIFF counted as MAX_PDF_PAGES + 1."""
    if im.format != "TIFF":
        return 1
    for n in range(1, limits.max_pdf_pages + 1):
        try:
            im.seek(n)  # frame n + 1 (0-based n)
        except EOFError:
            im.seek(0)
            return n
    raise Reject("too_many_pages")  # frame max + 1 exists


def render_pages(path: Path, start: int, end: int, out: Path, limits: Limits) -> list[dict]:
    result = []
    try:
        with Image.open(path, formats=IMAGE_FORMATS) as im:
            if end > page_count(im, limits):
                raise Reject("bad_range")
            for no in range(start, end + 1):
                im.seek(no - 1)
                if im.width * im.height > limits.max_image_pixels:
                    raise Reject("pixel_bomb")
                # Scale first, then turn and composite: only one full-size buffer besides the decoded frame,
                # so a 100 MP RGBA image fits the child's RLIMIT_AS.
                turn = _TURN.get(im.getexif().get(0x0112))
                alpha = im.mode in _ALPHA or "transparency" in im.info
                want = "RGBA" if alpha else "RGB"
                frame = im if im.mode == want else im.convert(want)
                side = max(frame.size)
                if side < TARGET_SIDE_PX:
                    k = -(-TARGET_SIDE_PX // side)
                    frame = frame.resize((frame.width * k, frame.height * k), Image.Resampling.LANCZOS)
                elif side > MAX_SIDE_PX:
                    k = MAX_SIDE_PX / side
                    frame = frame.resize((max(1, round(frame.width * k)), max(1, round(frame.height * k))),
                                         Image.Resampling.LANCZOS)
                if turn is not None:
                    frame = frame.transpose(turn)
                if alpha:  # transparent pixels become white, not their hidden colour
                    frame = Image.alpha_composite(Image.new("RGBA", frame.size, "white"), frame).convert("RGB")
                frame = frame.copy() if frame is im else frame
                frame.info.clear()  # no ICC profile, EXIF or text chunks carried into the sanitised PNG
                frame.save(out / f"{no}.png", "PNG")
                result.append({"page_no": no, "width": frame.width, "height": frame.height, "spans": [],
                               "needs_ocr": True, "reason": "no_text", "char_count": 0, "bad_char_ratio": 0.0,
                               "hidden_text": False, "image_coverage": 1.0, "truncated_spans": False})
    except Image.DecompressionBombError:
        raise Reject("pixel_bomb") from None
    except Reject:
        raise
    except Exception as e:
        raise as_reject(e) from None
    return result
