import pytest

from enums.llm_provider import LLMProvider
from services.generation_core.authoring import author_call_runtime as runtime
from utils import get_env_programme
from utils.llm_calls import author_slide_effort


@pytest.fixture
def openai_selected(monkeypatch):
    def select(effort, provider=LLMProvider.OPENAI, codex_effort=None):
        monkeypatch.setattr(author_slide_effort, "_selected_llm_provider", lambda: provider)
        monkeypatch.setattr(runtime, "get_llm_provider", lambda *a, **k: provider)
        monkeypatch.setattr(runtime, "is_codex_selected", lambda *a, **k: provider == LLMProvider.CODEX)
        monkeypatch.setattr(get_env_programme, "get_openai_reasoning_effort_env", lambda *a, **k: effort)
        if codex_effort is not None:
            from utils.env_settings import authored_runtime

            monkeypatch.setattr(authored_runtime, "get_codex_reasoning_effort", lambda *a, **k: codex_effort)

    return select


@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_the_openai_setting_is_sent_as_the_flat_field(openai_selected, effort):
    openai_selected(effort)
    assert runtime._authoring_extra_body(None, model="gpt-6.1-sol") == {"reasoning_effort": effort}


def test_an_unset_openai_setting_defaults_to_medium(openai_selected):
    openai_selected(None)
    assert runtime._authoring_extra_body(None, model="gpt-6.1-sol") == {"reasoning_effort": "medium"}


def test_the_codex_setting_never_steers_the_openai_provider(openai_selected):
    openai_selected("low", codex_effort="high")
    assert runtime._authoring_extra_body(None, model="gpt-6.1-sol") == {"reasoning_effort": "low"}


def test_models_without_reasoning_support_get_no_field(openai_selected):
    openai_selected("high")
    for model in ("gpt-4.1", "gpt-4o-mini"):
        assert runtime._authoring_extra_body(None, model=model) is None


def test_other_providers_are_unchanged(openai_selected):
    openai_selected("high", provider=LLMProvider.GOOGLE)
    assert runtime._authoring_extra_body(None, model="gemini") is None
