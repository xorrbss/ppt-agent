"""The LibreOffice locator finds the standard Windows install without PATH."""
import os
import shutil

import pytest

from services.svg_templates import source_review


@pytest.mark.skipif(os.name != "nt", reason="Windows install locations only")
def test_windows_standard_install_is_found_without_path(monkeypatch, tmp_path):
    executable = tmp_path / "LibreOffice" / "program" / "soffice.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    assert source_review._libreoffice_executable() == str(executable)


@pytest.mark.skipif(os.name != "nt", reason="Windows install locations only")
def test_missing_install_is_reported_as_absent(monkeypatch, tmp_path):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    assert source_review._libreoffice_executable() is None


def test_path_lookup_still_wins(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: "/opt/soffice" if name == "soffice" else None)
    assert source_review._libreoffice_executable() == "/opt/soffice"
