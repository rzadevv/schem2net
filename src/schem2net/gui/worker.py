"""Extraction for the desktop application, run in a process of its own so that it can be
stopped at any point. It writes only into the folder it is given:

    python -m schem2net.gui.worker [--design-only] FILE FOLDER [LIBRARY]

design.ir.json, report.html (as `schem2net report` writes it), review.json (the
report's review queue), sheets.json (what the drawing calls its pages, by number),
extraction.pickle (what the report was drawn from, to draw it again once corrected; the
pictures of the pages are only in report.html).
LIBRARY is a folder written by `schem2net index-library`. With --design-only it writes the
design alone, for one to compare with.
It imports no Qt.
"""

import gc
import json
import os
import pickle
import shutil
import sys
import threading
import time
from pathlib import Path

from schem2net import pdf, pipeline, report
from schem2net.library import InputError as LibraryInputError


def run(file: Path, folder: Path, library: Path | None = None, only: bool = False) -> None:
    extraction = pipeline.run(file, library_dir=library, workers=pipeline.WORKERS)
    design = extraction.design
    if only:
        design.save(folder / "design.ir.json")
        return
    pictures = report.pictures(file, extraction)
    (folder / "report.html").write_text(report.render(extraction, pictures), encoding="utf-8")
    (folder / "extraction.pickle").write_bytes(pickle.dumps(extraction))
    (folder / "review.json").write_text(
        json.dumps(report.review(design, extraction)), encoding="utf-8"
    )
    sheets = {r.page.number: r.scene.path for r in extraction.pages if r.scene and r.scene.path}
    (folder / "sheets.json").write_text(json.dumps(sheets), encoding="utf-8")
    design.save(folder / "design.ir.json")  # last: its presence marks a finished run


def _orphaned(parent: int, folder: Path) -> None:
    """Stop, removing what was written, once the application that started this has gone
    without stopping it, as when it is killed."""
    while os.getppid() == parent:
        time.sleep(1)
    shutil.rmtree(folder, ignore_errors=True)
    os._exit(1)


MEMORY_FLOOR = 2 << 30  # the largest designs benched take 0.75 GiB with the KiCad library


def _cap_memory(room: int | None = None) -> None:
    """Keep a hostile PDF from taking all of the machine's memory: a process that reads,
    this one or one for its pages, gets a share of it, past which a page is left unread or
    the file is refused.
    Linux holds to this; macOS does not, and Windows has no such limit."""
    try:
        import resource

        if room is None:
            total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
            room = max(total // (pipeline.WORKERS + 1), MEMORY_FLOOR)
        # On top of what is reserved already: the numeric libraries reserve memory for
        # every core before anything is read, over 1 GiB on twelve.
        status = Path("/proc/self/status").read_text()
        cap = int(status.split("VmData:")[1].split()[0]) * 1024 + room
        soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
        if soft != resource.RLIM_INFINITY:
            cap = min(cap, soft)
        resource.setrlimit(resource.RLIMIT_DATA, (cap, hard))
    except (ImportError, OSError, ValueError):
        pass


def main() -> None:
    _cap_memory()
    gc.set_threshold(*pipeline.GC_THRESHOLD)
    words = [word for word in sys.argv[1:] if word != "--design-only"]
    only = len(words) < len(sys.argv) - 1
    file, folder = Path(words[0]), Path(words[1])
    library = Path(words[2]) if len(words) > 2 else None
    threading.Thread(target=_orphaned, args=(os.getppid(), folder), daemon=True).start()
    try:
        run(file, folder, library, only)
    except (pdf.InputError, LibraryInputError) as e:
        sys.exit(str(e))
    except MemoryError:
        sys.exit(f"{file}: reading it takes more memory than one process is allowed")
    except FileNotFoundError as e:
        sys.exit(f"{e.filename or e}: no such file")
    except OSError as e:
        sys.exit(f"{e.filename or file}: {e.strerror or e}")


if __name__ == "__main__":
    main()
