import logging
from types import SimpleNamespace

from services.generation_core.quality import vision_advisory_prompt as prompt


def _text(role, text):
    return SimpleNamespace(role=role, content=[SimpleNamespace(text=text)])


def test_the_size_log_counts_parts_and_never_prints_content(caplog):
    secret = "원문 비밀 문장"
    messages = [
        _text("system", "rules" * 10),
        SimpleNamespace(role="user", content=[
            SimpleNamespace(text=secret * 100),
            type("ImageContentPart", (), {"data": b"x" * 2048, "text": None})(),
        ]),
    ]
    context = {"reviewScope": "local", "pages": [{"text": secret}], "examples": [object()],
               "binding": {"jobId": "x"}, "priorCandidates": {}}
    with caplog.at_level(logging.INFO, logger=prompt.LOGGER.name):
        prompt._log_review_request(messages, context)
    line = next(record.getMessage() for record in caplog.records if "review_request" in record.getMessage())
    assert "scope=local" in line and "system_chars=50" in line
    assert "user_text_chars=%d" % len(secret * 100) in line
    assert "images=1" in line and "image_bytes=2048" in line and "examples=1" in line
    assert secret not in line


def test_a_malformed_request_never_breaks_the_review():
    prompt._log_review_request([object()], {"reviewScope": "local"})
