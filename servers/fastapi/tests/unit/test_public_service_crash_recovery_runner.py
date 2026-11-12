import importlib.util
import os
from pathlib import Path
import socket
import time
from urllib.error import URLError

import pytest

REPO = Path(__file__).resolve().parents[4]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = _load("crash_recovery_runner", REPO / "scripts" / "public-service-crash-recovery.py")


def test_console_output_never_raises_on_non_utf8_bytes():
    # 0xb0 0xa1 is a valid cp949 pair and invalid UTF-8.
    assert isinstance(runner.decode_console_output(b"\xb0\xa1 \xff\xfe"), str)
    assert runner.decode_console_output(None) == ""
    assert runner.decode_console_output(b"SUCCESS: sent") == "SUCCESS: sent"


@pytest.mark.skipif(os.name != "nt", reason="OEM code page decoding is Windows-only")
def test_console_output_uses_oem_code_page():
    import ctypes

    oem = f"cp{ctypes.windll.kernel32.GetOEMCP()}"
    text = "프로세스"
    try:
        data = text.encode(oem)
    except UnicodeEncodeError:
        pytest.skip("Hangul is not representable in this OEM code page")
    assert runner.decode_console_output(data) == text


def test_failed_job_description_names_job_and_reason():
    message = runner.describe_failed_job(
        {"id": "job-1", "state": "failed", "current_stage": "outline", "last_error": '{"code": "x"}'}
    )
    assert "job-1" in message and "failed" in message and "outline" in message and '"code": "x"' in message


def test_wait_stops_promptly_when_job_fails():
    def predicate():
        raise RuntimeError(runner.describe_failed_job({"id": "j", "state": "failed"}))

    started = time.monotonic()
    with pytest.raises(RuntimeError, match="terminal state"):
        runner.wait_until(predicate, 600, "checkpoint")
    assert time.monotonic() - started < 5


def _manifest():
    return {"baseUrl": "http://x", "deck": {"content": "c"}, "admissionTimeoutSeconds": 10}


def test_admission_passes_timeout_and_idempotency_key(monkeypatch):
    seen = []

    def fake(method, url, body, timeout, token, extra=None):
        seen.append((timeout, extra))
        return {"id": "t", "operation_id": "o"}

    monkeypatch.setattr(runner, "http_json", fake)
    runner.admit_generation({**_manifest(), "admissionTimeoutSeconds": 123}, "tok")
    assert seen[0][0] == 123 and seen[0][1]["Idempotency-Key"].startswith("crash-recovery-")


def test_admission_timeout_cancels_orphan_and_names_job(monkeypatch):
    calls = []

    def fake(method, url, body, timeout, token, extra=None):
        calls.append((method, url, extra))
        if len(calls) == 1:
            raise URLError(socket.timeout("timed out"))
        return {"id": "orphan-9"}

    monkeypatch.setattr(runner, "http_json", fake)
    with pytest.raises(RuntimeError, match="orphan-9.*cancelled"):
        runner.admit_generation(_manifest(), "tok")
    assert calls[1][2] == calls[0][2]
    assert calls[2][1].endswith("/status/orphan-9/cancel")


def test_admission_timeout_without_replay_names_key(monkeypatch):
    def fake(method, url, body, timeout, token, extra=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(runner, "http_json", fake)
    with pytest.raises(RuntimeError, match="Idempotency-Key crash-recovery-"):
        runner.admit_generation(_manifest(), "tok")


def test_admission_http_error_is_not_swallowed(monkeypatch):
    def fake(method, url, body, timeout, token, extra=None):
        raise RuntimeError("HTTP 422")

    monkeypatch.setattr(runner, "http_json", fake)
    with pytest.raises(RuntimeError, match="HTTP 422"):
        runner.admit_generation(_manifest(), "tok")


def test_fake_outline_leaves_pipeline_owned_fields_to_the_pipeline():
    harness = _load("fake_llm_backend_under_test", Path(__file__).resolve().parents[2] / "scripts" / "fake_llm_e2e" / "fake_llm_backend.py")
    from models.presentation_outline_model import PresentationOutlineModel

    outline = harness._outline(PresentationOutlineModel.model_json_schema(), "3 slides")
    for slide in outline["slides"]:
        for owned in ("title_source_digest", "common_header", "page_id", "chapter"):
            assert owned not in slide
