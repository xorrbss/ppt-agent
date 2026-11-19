import openai

from utils.provider_idempotency import _clone_options, _clone_raw_client


def test_the_openai_sdk_clone_carries_the_idempotency_key_as_a_default_header():
    raw = openai.OpenAI(api_key="sk-test")
    clone = _clone_raw_client(
        raw,
        {"max_retries": 0, "extra_headers": {"Idempotency-Key": "key-1"}},
        provider_id="openai",
        timeout_seconds=30,
    )
    assert clone.default_headers["Idempotency-Key"] == "key-1"
    assert clone.max_retries == 0
    assert "Idempotency-Key" not in raw.default_headers


def test_a_transport_that_takes_extra_headers_keeps_them_unchanged():
    class Transport:
        def with_options(self, *, max_retries, extra_headers=None, default_headers=None):
            return (max_retries, extra_headers, default_headers)

    options = {"max_retries": 0, "extra_headers": {"Idempotency-Key": "key-2"}}
    assert _clone_options(Transport(), options) == options


def test_options_without_headers_are_returned_as_given():
    raw = openai.OpenAI(api_key="sk-test")
    assert _clone_options(raw, {"max_retries": 0}) == {"max_retries": 0}
