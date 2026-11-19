"""The LibreOffice locator finds the standard Windows install without PATH."""
import os
import shutil

import pytest

from services.svg_templates import source_review


@pytest.mark.skipif(os.name != "nt", reason="Windows install locations only")
def test_windows_standard_install_is_found_without_path(monkeypatch, tmp_path):
    program = tmp_path / "LibreOffice" / "program"
    program.mkdir(parents=True)
    (program / "soffice.exe").write_bytes(b"")
    (program / "soffice.com").write_bytes(b"")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    # The console launcher is preferred over the GUI one.
    assert source_review._libreoffice_executable() == str(program / "soffice.com")
    (program / "soffice.com").unlink()
    assert source_review._libreoffice_executable() == str(program / "soffice.exe")


@pytest.mark.skipif(os.name != "nt", reason="Windows install locations only")
def test_missing_install_is_reported_as_absent(monkeypatch, tmp_path):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    assert source_review._libreoffice_executable() is None


def test_path_lookup_still_wins(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: "/opt/soffice" if name == "soffice" else None)
    assert source_review._libreoffice_executable() == "/opt/soffice"
