"""Output paths and temporary files must not destroy source inputs."""

import errno
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from schem2net import cli, files

from .conftest import KICAD_INK, resistor_page
from .test_outputs import DESIGN


def alias_of(source, kind):
    if kind == "same":
        return source
    if kind == "relative":
        folder = source.parent / "sub"
        folder.mkdir()
        return folder / ".." / source.name
    alias = source.with_name("alias.output")
    if kind == "symlink":
        alias.symlink_to(source)
    else:
        os.link(source, alias)
    return alias


def invoke(*args):
    return subprocess.run(
        [sys.executable, "-c", "from schem2net.cli import main; main()", *map(str, args)],
        text=True,
        capture_output=True,
        timeout=30,
    )


@pytest.mark.parametrize("command", ["extract", "export", "report", "draw"])
@pytest.mark.parametrize("kind", ["same", "relative", "symlink", "hardlink"])
def test_output_cannot_alias_the_source_pdf(tmp_path, command, kind):
    source = resistor_page(KICAD_INK).save(tmp_path / "board.pdf", creator="Eeschema (KiCad 8.0)")
    output = alias_of(source, kind)
    before = source.read_bytes()
    result = invoke(command, source, "-o", output)
    assert result.returncode == 1, result.stderr
    assert "overwrite input" in result.stderr and "Traceback" not in result.stderr
    assert source.read_bytes() == output.read_bytes() == before
    if kind == "symlink":
        assert output.is_symlink()


@pytest.mark.parametrize("kind", ["same", "relative", "symlink", "hardlink"])
def test_netlist_export_cannot_destroy_its_json_input(tmp_path, kind):
    source = tmp_path / "design.ir.json"
    DESIGN.save(source)
    output = alias_of(source, kind)
    before = source.read_bytes()
    result = invoke("export", source, "-o", output)
    assert result.returncode == 1, result.stderr
    assert "overwrite input" in result.stderr and "Traceback" not in result.stderr
    assert source.read_bytes() == output.read_bytes() == before


@pytest.mark.parametrize("command", ["extract", "export", "report", "draw"])
def test_distinct_existing_output_can_still_be_replaced(tmp_path, command):
    source = resistor_page(KICAD_INK).save(tmp_path / "board.pdf", creator="Eeschema (KiCad 8.0)")
    before = source.read_bytes()
    output = tmp_path / "existing.output"
    output.write_bytes(before)  # identical bytes do not make this the same file
    result = invoke(command, source, "-o", output)
    assert result.returncode == 0, result.stderr
    assert source.read_bytes() == before
    assert output.read_bytes() != before


def test_a_source_named_like_the_old_temporary_file_is_preserved(tmp_path):
    source = resistor_page(KICAD_INK).save(
        tmp_path / ".board.html.part", creator="Eeschema (KiCad 8.0)"
    )
    before = source.read_bytes()
    output = tmp_path / "board.html"
    result = invoke("report", source, "-o", output)
    assert result.returncode == 0, result.stderr
    assert source.read_bytes() == before
    assert "<html" in output.read_text()


def test_an_existing_temporary_symlink_cannot_redirect_a_write(tmp_path):
    source = tmp_path / "source.pdf"
    source.write_bytes(b"original input")
    output = tmp_path / "board.net"
    old_part = tmp_path / ".board.net.part"
    old_part.symlink_to(source)
    files.write_text(output, "netlist")
    assert source.read_bytes() == b"original input"
    assert old_part.is_symlink()
    assert output.read_text() == "netlist" and not output.is_symlink()


def test_concurrent_text_outputs_each_finish_with_a_complete_file(tmp_path, monkeypatch):
    output = tmp_path / "board.net"
    ready, replace = Barrier(2), os.replace

    def overlap(source, target):
        ready.wait(timeout=10)
        replace(source, target)

    monkeypatch.setattr(os, "replace", overlap)
    choices = ["first\n" * 100, "second\n" * 100]
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda text: files.write_text(output, text), choices))
    assert output.read_text() in choices
    assert set(tmp_path.iterdir()) == {output}


def test_failed_text_replacement_cleans_up_without_losing_the_old_output(tmp_path, monkeypatch):
    output = tmp_path / "board.html"
    output.write_text("earlier report")

    def fail(*args):
        raise OSError("replacement failed")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="replacement failed"):
        files.write_text(output, "new report")
    assert output.read_text() == "earlier report"
    assert set(tmp_path.iterdir()) == {output}


@pytest.mark.parametrize("command", ["extract", "export", "report", "draw"])
@pytest.mark.parametrize("problem", ["directory", "parent_file"])
def test_invalid_output_paths_name_the_requested_output(tmp_path, command, problem):
    source = resistor_page(KICAD_INK).save(tmp_path / "board.pdf", creator="Eeschema (KiCad 8.0)")
    before = source.read_bytes()
    target = tmp_path / "existing"
    if problem == "directory":
        target.mkdir()
        marker = target / "keep.txt"
        marker.write_text("keep me")
        output, error = target, errno.EISDIR
    else:
        target.write_text("keep me")
        marker = target
        output, error = target / "board.output", errno.ENOTDIR
    result = invoke(command, source, "-o", output)
    assert result.returncode == 1, result.stderr
    assert str(output) in result.stderr
    assert os.strerror(error) in result.stderr
    assert "Traceback" not in result.stderr and ".schem2net-" not in result.stderr
    assert source.read_bytes() == before and marker.read_text() == "keep me"
    assert not list(tmp_path.rglob("*.part"))


@pytest.mark.parametrize("error", [errno.EACCES, errno.ENOSPC])
def test_cli_explains_failed_writes_and_preserves_output(tmp_path, monkeypatch, capsys, error):
    source, output = tmp_path / "board.ir.json", tmp_path / "board.net"
    DESIGN.save(source)
    before = source.read_bytes()
    output.write_text("earlier netlist")

    def fail(part, target):
        raise OSError(error, os.strerror(error), str(part))

    monkeypatch.setattr(os, "replace", fail)
    monkeypatch.setattr(sys, "argv", ["schem2net", "export", str(source), "-o", str(output)])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 1
    message = capsys.readouterr().err
    assert str(output) in message and os.strerror(error) in message
    assert ".schem2net-" not in message
    assert output.read_text() == "earlier netlist" and source.read_bytes() == before
    assert set(tmp_path.iterdir()) == {source, output}


def test_cli_explains_unreadable_json_input(tmp_path, monkeypatch, capsys):
    source, output = tmp_path / "board.ir.json", tmp_path / "board.net"
    DESIGN.save(source)
    output.write_text("earlier netlist")
    read_text = type(source).read_text

    def denied(path, *args, **kwargs):
        if path == source:
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(type(source), "read_text", denied)
    monkeypatch.setattr(sys, "argv", ["schem2net", "export", str(source), "-o", str(output)])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 1
    message = capsys.readouterr().err
    assert str(source) in message and os.strerror(errno.EACCES) in message
    assert output.read_text() == "earlier netlist"


@pytest.mark.parametrize("data", ["new output", b"new output"])
def test_write_errors_keep_errno_and_name_the_output(tmp_path, monkeypatch, data):
    output = tmp_path / "existing.output"
    output.write_bytes(b"old output")

    def fail(part, target):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(part))

    monkeypatch.setattr(os, "replace", fail)
    write = files.write_bytes if isinstance(data, bytes) else files.write_text
    with pytest.raises(files.OutputError) as failed:
        write(output, data)
    assert failed.value.errno == errno.ENOSPC
    assert failed.value.filename == str(output)
    assert output.read_bytes() == b"old output"
    assert set(tmp_path.iterdir()) == {output}


def test_cli_draw_refuses_invalid_page_and_failed_pages_without_clobbering_output(
    tmp_path, monkeypatch, capsys
):
    from schem2net import pdf

    source = resistor_page(KICAD_INK).save(tmp_path / "board.pdf", creator="Eeschema (KiCad 8.0)")
    output = tmp_path / "existing.svg"
    output.write_text("earlier svg")

    monkeypatch.setattr(
        pdf, "read", lambda *a, **k: pytest.fail("invalid --page should fail before reading PDF")
    )
    monkeypatch.setattr(
        sys, "argv", ["schem2net", "draw", str(source), "--page", "0", "-o", str(output)]
    )
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 2
    assert output.read_text() == "earlier svg"

    monkeypatch.undo()
    monkeypatch.setattr(pdf, "MAX_OBJECTS", 2)
    monkeypatch.setattr(
        sys, "argv", ["schem2net", "draw", str(source), "--page", "1", "-o", str(output)]
    )
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 1
    assert "drawing objects" in capsys.readouterr().err
    assert output.read_text() == "earlier svg"
