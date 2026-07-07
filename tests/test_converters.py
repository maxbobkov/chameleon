from __future__ import annotations

from app.config import AppConfig
from app.converters import build_models_response, build_openai_payload, openai_response_to_anthropic
from app.models import MessagesRequest


def make_config() -> AppConfig:
    return AppConfig.model_validate(
        {
            "upstream": {
                "type": "openai_chat",
                "base_url": "https://example.test/v1",
                "api_key_env": "UPSTREAM_API_KEY",
            },
            "models": {
                "anthropic/claude-sonnet-4.6": {"upstream_model": "qwen/test"},
                "anthropic/claude-haiku-4.5": {"upstream_model": "glm/test"},
            },
        }
    )


def test_models_response_exposes_visible_models_only() -> None:
    response = build_models_response(make_config())

    assert [model["id"] for model in response["data"]] == [
        "anthropic/claude-sonnet-4.6",
        "anthropic/claude-haiku-4.5",
    ]
    assert response["has_more"] is False


def test_build_openai_payload_maps_model_and_messages() -> None:
    request = MessagesRequest.model_validate(
        {
            "model": "anthropic/claude-sonnet-4.6",
            "system": "You are concise.",
            "max_tokens": 123,
            "temperature": 0.2,
            "messages": [{"role": "user", "content": "Hello"}],
        }
    )

    payload = build_openai_payload(request, make_config())

    assert payload["model"] == "qwen/test"
    assert payload["max_tokens"] == 123
    assert payload["messages"] == [
        {"role": "system", "content": "You are concise."},
        {"role": "user", "content": "Hello"},
    ]
    assert payload["temperature"] == 0.2


def test_build_openai_payload_can_fold_system_into_user_message() -> None:
    request = MessagesRequest.model_validate(
        {
            "model": "anthropic/claude-sonnet-4.6",
            "system": "You are concise.",
            "messages": [{"role": "user", "content": "Hello"}],
        }
    )
    config = AppConfig.model_validate(
        {
            "defaults": {"system_prompt_mode": "user_message"},
            "upstream": {
                "type": "openai_chat",
                "base_url": "https://example.test/v1",
                "api_key_env": "UPSTREAM_API_KEY",
            },
            "models": {"anthropic/claude-sonnet-4.6": {"upstream_model": "qwen/test"}},
        }
    )

    payload = build_openai_payload(request, config)

    assert [message["role"] for message in payload["messages"]] == ["user"]
    assert payload["messages"][0]["content"] == (
        "System instructions:\nYou are concise.\n\nUser message:\nHello"
    )


def test_build_openai_payload_accepts_system_role_when_folding_system() -> None:
    request = MessagesRequest.model_validate(
        {
            "model": "anthropic/claude-sonnet-4.6",
            "messages": [
                {"role": "system", "content": "You are concise."},
                {"role": "user", "content": "Hello"},
            ],
        }
    )
    config = AppConfig.model_validate(
        {
            "defaults": {"system_prompt_mode": "user_message"},
            "upstream": {
                "type": "openai_chat",
                "base_url": "https://example.test/v1",
                "api_key_env": "UPSTREAM_API_KEY",
            },
            "models": {"anthropic/claude-sonnet-4.6": {"upstream_model": "qwen/test"}},
        }
    )

    payload = build_openai_payload(request, config)

    assert [message["role"] for message in payload["messages"]] == ["user"]
    assert payload["messages"][0]["content"] == (
        "System instructions:\nYou are concise.\n\nUser message:\nHello"
    )


def test_build_openai_payload_ignores_thinking_by_default() -> None:
    request = MessagesRequest.model_validate(
        {
            "model": "anthropic/claude-sonnet-4.6",
            "thinking": {"type": "enabled", "budget_tokens": 1024},
            "messages": [{"role": "user", "content": "Hello"}],
        }
    )
    config = AppConfig.model_validate(
        {
            "defaults": {"unsupported_fields": "ignore"},
            "upstream": {
                "type": "openai_chat",
                "base_url": "https://example.test/v1",
                "api_key_env": "UPSTREAM_API_KEY",
            },
            "models": {"anthropic/claude-sonnet-4.6": {"upstream_model": "qwen/test"}},
        }
    )

    payload = build_openai_payload(request, config)

    assert payload["model"] == "qwen/test"
    assert "thinking" not in payload


def test_openai_response_maps_back_to_visible_model() -> None:
    response = openai_response_to_anthropic(
        {
            "choices": [{"finish_reason": "stop", "message": {"content": "Hi"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3},
        },
        "anthropic/claude-sonnet-4.6",
    )

    assert response["model"] == "anthropic/claude-sonnet-4.6"
    assert response["content"] == [{"type": "text", "text": "Hi"}]
    assert response["stop_reason"] == "end_turn"
    assert response["usage"] == {"input_tokens": 10, "output_tokens": 3}


def test_tool_use_round_trip_payload_shape() -> None:
    request = MessagesRequest.model_validate(
        {
            "model": "anthropic/claude-sonnet-4.6",
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_1",
                            "name": "lookup",
                            "input": {"query": "x"},
                        }
                    ],
                }
            ],
        }
    )

    payload = build_openai_payload(request, make_config())

    assert payload["messages"][0]["tool_calls"][0]["function"]["name"] == "lookup"
    assert payload["messages"][0]["tool_calls"][0]["function"]["arguments"] == '{"query": "x"}'


def test_build_openai_payload_can_disable_tool_forwarding() -> None:
    request = MessagesRequest.model_validate(
        {
            "model": "anthropic/claude-sonnet-4.6",
            "messages": [{"role": "user", "content": "Hello"}],
            "tools": [
                {
                    "name": "lookup",
                    "description": "Lookup data",
                    "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}},
                }
            ],
            "tool_choice": {"type": "auto"},
        }
    )
    config = AppConfig.model_validate(
        {
            "defaults": {"tool_call_mode": "disable"},
            "upstream": {
                "type": "openai_chat",
                "base_url": "https://example.test/v1",
                "api_key_env": "UPSTREAM_API_KEY",
            },
            "models": {"anthropic/claude-sonnet-4.6": {"upstream_model": "qwen/test"}},
        }
    )

    payload = build_openai_payload(request, config)

    assert "tools" not in payload
    assert "tool_choice" not in payload
