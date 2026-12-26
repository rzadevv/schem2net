"""Vector primitives read from a PDF page.

Coordinates are millimetres with the origin at the top-left corner of the page
as it is displayed, y pointing down.
"""

from dataclasses import dataclass, field

Point = tuple[float, float]
BBox = tuple[float, float, float, float]
Color = tuple[int, int, int]


@dataclass(slots=True)
class Path:
    id: int
    subpaths: list[list[Point]]
    width: float
    stroke: Color | None
    fill: Color | None
    curved: bool = False
    seq: int = 0  # position in the page's drawing order
    dashed: bool = False  # stroked with a dash pattern, as notes and frames are
    # Worked out when first asked for; replace() leaves it out, so new points get a new one.
    _bbox: BBox | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def bbox(self) -> BBox:
        if self._bbox is None:
            xs = [x for sub in self.subpaths for x, _ in sub]
            ys = [y for sub in self.subpaths for _, y in sub]
            self._bbox = min(xs), min(ys), max(xs), max(ys)
        return self._bbox


@dataclass(slots=True)
class Text:
    id: int
    text: str
    bbox: BBox
    size: float
    angle: float
    color: Color | None
    seq: int = 0
    visible: bool = True  # False for text drawn in invisible mode, such as search layers
    # How much shorter the text is drawn than it would be at full size: subscripts are
    # drawn small, but a generator places text by its width at full size.
    shrink: float = 0.0


@dataclass(slots=True)
class Page:
    number: int
    width: float
    height: float
    paths: list[Path] = field(default_factory=list)
    texts: list[Text] = field(default_factory=list)
    images: int = 0
    too_large: bool = False  # left unread: more drawing objects than a schematic page has
    read_error: str | None = None  # ingestion failed; later stages must not read a partial page
    to_mm: tuple[float, ...] | None = None  # the matrix from the file's points; unread: None
    # The designator and box of each symbol, where the file's bookmarks give them.
    marks: list[tuple[str, BBox]] = field(default_factory=list)
    lettered: bool = False  # its texts were spelt from bare strokes, not read from the file
    block: str | None = None  # the hierarchical block it is of, where bookmarks name one


@dataclass(slots=True)
class Document:
    pages: list[Page]
    metadata: dict[str, str]
