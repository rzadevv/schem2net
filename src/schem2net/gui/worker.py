"""Extraction for the desktop application, run in a process of its own so that it can be
stopped at any point. It writes only into the folder it is given:

    python -m schem2net.gui.worker FILE FOLDER [LIBRARY]

design.ir.json, report.html (as `schem2net report` writes it), review.json (the
report's review queue), sheets.json (what the drawing calls its pages, by number),
extraction.pickle (what the report was drawn from, to draw it again once corrected).
LIBRARY is a folder written by `schem2net index-library`.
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


def run(file: Path, folder: Path, library: Path | None = None) -> None:
    extraction = pipeline.run(file, library_dir=library, workers=pipeline.WORKERS)
    design = extraction.design
    pictures = report.pictures(file, extraction)
    (folder / "report.html").write_text(report.render(extraction, pictures), encoding="utf-8")
    (folder / "extraction.pickle").write_bytes(pickle.dumps((extraction, pictures)))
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


def main() -> None:
    gc.set_threshold(*pipeline.GC_THRESHOLD)
    file, folder = Path(sys.argv[1]), Path(sys.argv[2])
    library = Path(sys.argv[3]) if len(sys.argv) > 3 else None
    threading.Thread(target=_orphaned, args=(os.getppid(), folder), daemon=True).start()
    try:
        run(file, folder, library)
    except (pdf.InputError, LibraryInputError) as e:
        sys.exit(str(e))
    except FileNotFoundError as e:
        sys.exit(f"{e.filename or e}: no such file")
    except OSError as e:
        sys.exit(f"{e.filename or file}: {e.strerror or e}")


if __name__ == "__main__":
    main()
