"""Runs in a throwaway child process (see app.run_child): decodes pages of untrusted PDFs and images.

Usage: python -m parser_svc.pages_child <path> <pdf|image> <start> <end> <dpi> <outdir>
Writes <outdir>/<page_no>.png and prints one JSON manifest line (no PNG bytes on stdout).
"""
import sys
from pathlib import Path

from PIL import Image

from . import image, pdf
from .limits import Limits, child_main


def _main(limits: Limits) -> dict:
    path, kind, start, end, dpi, out = sys.argv[1:7]
    Image.MAX_IMAGE_PIXELS = limits.max_image_pixels
    a = (Path(path), int(start), int(end))
    return {"pages": pdf.render_pages(*a, int(dpi), Path(out), limits) if kind == "pdf"
            else image.render_pages(*a, Path(out), limits)}


if __name__ == "__main__":
    child_main(_main)
