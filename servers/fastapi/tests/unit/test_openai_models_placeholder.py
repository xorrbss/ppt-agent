import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from api.v1.ppt.endpoints import openai as endpoint
from services.provider_settings import REDACTED_SECRET_PLACEHOLDER

ADMIN = SimpleNamespace(is_superuser=True)
MEMBER = SimpleNamespace(is_superuser=False)


@pytest.fixture
def listing(monkeypatch):
    calls = []

    async def fake_list(url, api_key):
        calls.append((url, api_key))
        return ["gpt-x"]

    async def fake_settings(_session):
        return {
            "OPENAI_API_KEY": "sk-stored",
            "CUSTOM_LLM_URL": "https://llm.example.test/v1",
            "CUSTOM_LLM_API_KEY": "stored-custom",
        }

    monkeypatch.setattr(endpoint, "list_available_openai_compatible_models", fake_list)
    monkeypatch.setattr(endpoint, "get_provider_settings", fake_settings)
    monkeypatch.setattr(endpoint, "is_disable_auth_enabled", lambda: False)
    monkeypatch.setattr(
        endpoint, "resolve_provider_secret", lambda _credential, value: value
    )
    return calls


def _call(url, api_key, user):
    return asyncio.run(
        endpoint.get_available_openai_models(url, api_key, user=user, session=None)
    )


def test_placeholder_uses_the_stored_openai_key_for_the_default_endpoint(listing):
    assert _call("https://api.openai.com/v1", REDACTED_SECRET_PLACEHOLDER, ADMIN) == [
        "gpt-x"
    ]
    assert listing == [("https://api.openai.com/v1", "sk-stored")]


def test_a_typed_key_is_used_as_given(listing):
    _call("https://api.openai.com/v1", "sk-typed", MEMBER)
    assert listing == [("https://api.openai.com/v1", "sk-typed")]


def test_placeholder_never_sends_a_stored_key_to_another_endpoint(listing):
    with pytest.raises(HTTPException) as error:
        _call("https://attacker.example.test/v1", REDACTED_SECRET_PLACEHOLDER, ADMIN)
    assert error.value.status_code == 422
    assert listing == []


def test_placeholder_requires_an_admin(listing):
    for user in (None, MEMBER):
        with pytest.raises(HTTPException) as error:
            _call("https://api.openai.com/v1", REDACTED_SECRET_PLACEHOLDER, user)
        assert error.value.status_code == 403
    assert listing == []
