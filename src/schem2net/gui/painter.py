"""Draws the part of a page in view as finely as it is shown, away from the window's thread."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from schem2net import pdf


class Painter(QObject):
    painted = Signal(int, list, bytes)  # page, the box in shares of the page, PNG

    def __init__(self, parent):
        super().__init__(parent)
        self.pool = ThreadPoolExecutor(1)  # pdfium is not to be used by two threads at once
        self.turn = 0
        self.file, self.state = None, None

    def show(self, file: Path | None):
        """Draw from this file from now on, for as long as it is as it is now."""
        self.turn += 1
        self.file, self.state = file, file and _state(file)

    def ask(self, wanted: list[tuple[int, tuple, tuple]]):
        """Draw these parts, as (page, its size in pixels, box in pixels), and no longer any
        asked for before."""
        if self.file is None:  # none open, or closing
            return
        self.turn += 1
        for page, size, box in wanted:
            self.pool.submit(self._paint, self.turn, self.file, self.state, page, size, box)

    def close(self):
        self.show(None)
        self.pool.shutdown(cancel_futures=True)

    def _paint(self, turn, file, state, page, size, box):
        if turn != self.turn:
            return
        try:
            if _state(file) != state:  # written anew since: no longer what was read
                return
            png = pdf.part_png(file, page, size, box)
        except (OSError, ValueError, pdf.pdfium.PdfiumError):
            return  # the coarser picture stays
        if turn == self.turn:
            (width, height), (x0, y0, x1, y1) = size, box
            self.painted.emit(page, [x0 / width, y0 / height, x1 / width, y1 / height], png)


def _state(file: Path) -> tuple[int, int] | None:
    try:
        stat = file.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size
