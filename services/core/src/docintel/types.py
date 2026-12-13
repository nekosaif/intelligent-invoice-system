import re
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel

# x0, y0, x1, y1 in pixels of the stored page PNG, origin top-left.
BBox = tuple[float, float, float, float]


# C0 controls and DEL in page text (F5): a NUL or ESC from a hostile PDF never reaches the
# prompt, the database or a log line; each becomes a space so words stay apart.
_C0 = re.compile(r"[\x00-\x1f\x7f]")
CleanText = Annotated[str, AfterValidator(lambda t: _C0.sub(" ", t))]


class Span(BaseModel):
    text: CleanText
    bbox: BBox
    conf: float


class Line(BaseModel):
    id: str  # f"p{page_no}l{n}"
    text: str
    bbox: BBox
    spans: list[Span]


class PageText(BaseModel):
    page_no: int
    width: int
    height: int
    source: Literal["text_layer", "ocr", "sheet"]
    lines: list[Line]
