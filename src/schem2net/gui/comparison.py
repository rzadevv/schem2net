"""What the open design is compared with: a netlist, a board or another PDF of it, the
reading of that PDF, and where the two disagree."""

import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, Qt, QTemporaryDir, Signal
from PySide6.QtWidgets import QApplication

from schem2net import compare
from schem2net.ir import Design


class Comparison(QObject):
    made = Signal(Path)  # `other` has been read, from this file
    failed = Signal(str)
    ended = Signal()  # the reading of a PDF is over, however it went

    def __init__(self, worker: Callable, why: Callable, parent: QObject):
        """`worker(file, folder, *options)` gives the extractor ready to start, and
        `why(process, code)` says why one failed."""
        super().__init__(parent)
        self._worker, self._why = worker, why
        # The reading of another PDF, the folder it writes into, its file and the open one
        self.reading: tuple[QProcess, QTemporaryDir, Path, Path] | None = None
        self.other: Design | None = None  # what is compared with, by its file's name
        self.disagreed: list[dict] = []  # where the two disagree

    def start(self, file: Path, opened: Path) -> bool:
        """Read what the open file is compared with. A PDF is read in a process of its own:
        True while that is under way."""
        self.drop()
        if file.suffix.lower() == ".pdf":
            file = file.absolute()  # the worker runs in a folder of its own
            folder = QTemporaryDir()
            process = self._worker(file, folder.path(), "--design-only")
            process.finished.connect(self._read)  # a method, which Qt lets go of with this
            process.errorOccurred.connect(self._failed_to_start)
            self.reading = process, folder, file, opened
            process.start()
            return self.reading is not None  # it may have failed to start already
        other = None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)  # a big board takes seconds
        try:
            other = compare.read(file)
        except OSError as e:
            why = f"{file}: {e.strerror}"
        except ValueError as e:
            why = str(e)
        finally:
            QApplication.restoreOverrideCursor()
        if other is None:
            self.failed.emit(why)
        else:
            self._take(other, file, opened)
        return False

    def drop(self) -> bool:
        """Give up the reading of another PDF, finished or not; whether there was one."""
        if not self.reading:
            return False
        (process, folder, *_), self.reading = self.reading, None
        process.finished.disconnect()
        process.errorOccurred.disconnect()
        process.kill()
        process.waitForFinished(3000)
        process.deleteLater()
        folder.remove()
        self.ended.emit()
        return True

    def end(self):
        self.drop()  # one still being read would bring the list back
        self.other, self.disagreed = None, []

    def against(self, design: Design) -> list[dict]:
        """Where this design and the other disagree, as the design now is."""
        self.disagreed = compare.differences(design, self.other) if self.other else []
        return self.disagreed

    def _failed_to_start(self, error):
        if error == QProcess.ProcessError.FailedToStart and self.reading:
            why = f"{sys.executable}: {self.reading[0].errorString()}"
            self.drop()
            self.failed.emit(why)

    def _read(self, code, status):
        if not self.reading:
            return
        process, folder, file, opened = self.reading
        other = None
        written = Path(folder.path()) / "design.ir.json"
        if status == QProcess.ExitStatus.NormalExit and code == 0 and written.is_file():
            other = Design.load(written)
            if not other.components or any(i.kind == "no_profile" for i in other.issues):
                other, why = None, f"Nothing could be read from {file.name}."
        else:
            why = self._why(process, code)
        self.drop()
        if other is None:
            self.failed.emit(why)
        else:
            self._take(other, file, opened)

    def _take(self, other: Design, file: Path, opened: Path):
        # Revisions often have one name in two folders: the folder then tells them apart
        same = file.name == opened.name and file.parent != opened.parent
        other.source.file = f"{file.parent.name}/{file.name}" if same else file.name
        self.other = other
        self.made.emit(file)
