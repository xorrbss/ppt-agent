from utils.available_models import (
    _model_ids_from_openai_compatible_payload,
    is_together_api_base_url,
    normalize_openai_compatible_base_url,
)


def test_is_together_api_base_url():
    assert is_together_api_base_url("https://api.together.ai/v1")
    assert is_together_api_base_url("https://api.together.xyz")
    assert not is_together_api_base_url("https://api.fireworks.ai/inference/v1")


def test_model_ids_from_openai_compatible_payload_openai_shape():
    payload = {
        "data": [
            {"id": "meta-llama/Llama-3-8b-chat-hf"},
            {"name": "legacy-name"},
        ]
    }
    assert _model_ids_from_openai_compatible_payload(payload) == [
        "meta-llama/Llama-3-8b-chat-hf",
        "legacy-name",
    ]


def test_model_ids_from_openai_compatible_payload_top_level_list():
    payload = [
        {"id": "openai/gpt-oss-20b"},
        {"id": "meta-llama/Llama-3-8b-chat-hf"},
    ]
    assert _model_ids_from_openai_compatible_payload(payload) == [
        "openai/gpt-oss-20b",
        "meta-llama/Llama-3-8b-chat-hf",
    ]


def test_normalize_openai_compatible_base_url_appends_v1():
    assert (
        normalize_openai_compatible_base_url("https://api.together.ai")
        == "https://api.together.ai/v1"
    )


def test_select_openai_text_models_filters_and_sorts_newest_first():
    from utils.available_models import (
        is_official_openai_base_url,
        select_openai_text_models,
    )

    payload = {
        "data": [
            {"id": "tts-1", "created": 900},
            {"id": "whisper-1", "created": 900},
            {"id": "text-embedding-3-small", "created": 900},
            {"id": "gpt-image-1", "created": 900},
            {"id": "gpt-4o", "created": 100},
            {"id": "gpt-4o-2024-08-06", "created": 999},
            {"id": "gpt-5", "created": 300},
            {"id": "o3", "created": 200},
        ]
    }
    assert select_openai_text_models(payload) == [
        "gpt-5",
        "o3",
        "gpt-4o",
        "gpt-4o-2024-08-06",
    ]
    assert is_official_openai_base_url("https://api.openai.com")
    assert not is_official_openai_base_url("http://localhost:4000/v1")
