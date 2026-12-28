import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from schem2net import pdf
from schem2net.gui import worker
from schem2net.ir import Design, Source


def _argv(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["worker", *map(str, args)])
    monkeypatch.setattr(worker, "_cap_memory", lambda: None)  # it would hold pytest to it


def test_run_writes_design_last(tmp_path, monkeypatch):
    written = []

    def save(design, path):
        written.append(("design", sorted(p.name for p in tmp_path.iterdir())))
        path.write_text("{}")

    monkeypatch.setattr(Design, "save", save)
    pages = [
        SimpleNamespace(page=SimpleNamespace(number=n), scene=scene)
        for n, scene in enumerate((SimpleNamespace(path="/io/"), SimpleNamespace(path=""), None), 1)
    ]
    extraction = SimpleNamespace(design=Design(source=Source(file="in.pdf")), pages=pages)
    monkeypatch.setattr(worker.pipeline, "run", lambda file, **options: extraction)
    monkeypatch.setattr(worker.report, "pictures", lambda file, e: [])
    monkeypatch.setattr(worker.report, "render", lambda e, pictures: "<html/>")
    monkeypatch.setattr(worker.report, "review", lambda d, e: ["a"])

    worker.run(tmp_path / "in.pdf", tmp_path)

    assert (tmp_path / "report.html").read_text() == "<html/>"
    assert json.loads((tmp_path / "review.json").read_text()) == ["a"]
    assert json.loads((tmp_path / "sheets.json").read_text()) == {"1": "/io/"}
    # design.ir.json marks a finished run, so the others exist before it is saved
    others = ["extraction.pickle", "report.html", "review.json", "sheets.json"]
    assert written == [("design", others)]
    assert (tmp_path / "design.ir.json").exists()


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (pdf.InputError("bad pdf"), "bad pdf"),
        (MemoryError(), "x.pdf: reading it takes more memory than one process is allowed"),
        (FileNotFoundError(2, "No such file", "x.pdf"), "x.pdf: no such file"),
        (PermissionError(13, "Permission denied", "x.pdf"), "x.pdf: Permission denied"),
    ],
)
def test_main_exits_with_the_message(tmp_path, monkeypatch, error, message):
    def fail(*args):
        raise error

    monkeypatch.setattr(worker, "run", fail)
    _argv(monkeypatch, "x.pdf", tmp_path)

    with pytest.raises(SystemExit) as raised:
        worker.main()

    assert raised.value.code == message


def test_main_passes_the_library(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(worker, "run", lambda *args: seen.append(args))
    _argv(monkeypatch, "x.pdf", tmp_path, "lib")

    worker.main()

    assert [(a[0].name, a[2].name) for a in seen] == [("x.pdf", "lib")]


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux holds a process to it")
def test_the_reader_is_held_to_a_share_of_memory():
    script = (
        "from schem2net.gui import worker\n"
        "worker._cap_memory(1 << 30)\n"
        "try:\n    bytearray(2 << 30)\n"
        "except MemoryError:\n    print('held')\n"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert done.stdout == "held\n", done.stderr
