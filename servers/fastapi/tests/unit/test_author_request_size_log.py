import json
import logging
from types import SimpleNamespace

from services.generation_core.authoring import author_call_runtime as runtime


class SystemMessage(SimpleNamespace):
    pass


class UserMessage(SimpleNamespace):
    pass


def _text(text):
    return SimpleNamespace(text=text)


def test_the_size_log_counts_parts_and_never_prints_content(caplog):
    secret = "원문 비밀 문장"
    body = json.dumps({"role": "content", "source_content": {"text": secret * 50}, "visual_intent": {"a": 1}},
                      ensure_ascii=False)
    tail = "\n\nDESIGN EXAMPLE EVIDENCE\n" + secret
    messages = [
        SystemMessage(content=[_text("rules" * 10)]),
        UserMessage(content=[_text(body + tail), SimpleNamespace(data=b"x" * 2048)]),
    ]
    with caplog.at_level(logging.INFO, logger=runtime.__name__):
        runtime.log_author_request_sizes(messages, role="content", index=3)
    line = next(r.getMessage() for r in caplog.records if "author_request" in r.getMessage())
    assert "role=content index=3 system_chars=50" in line
    assert "user_text_chars=%d" % (len(body) + len(tail)) in line
    assert "user_parts=[%d, %d]" % (len(body), len(tail)) in line
    assert "images=1 image_bytes=2048" in line
    assert "'source_content'" in line and secret not in line


def test_a_malformed_request_never_breaks_the_call():
    runtime.log_author_request_sizes([object()], role="content", index=0)
    runtime.log_author_request_sizes(None, role="content", index=0)
