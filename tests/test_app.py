from __future__ import annotations

from contextlib import contextmanager
from collections.abc import Iterator

import respx
from fastapi.testclient import TestClient
from httpx import Response

from app.config import AppConfig
from app.main import create_app


def make_config() -> AppConfig:
    return AppConfig.model_validate(
        {
            "auth": {"client_api_keys_env": "CLIENT_API_KEYS"},
            "defaults": {"unsupported_fields": "ignore"},
            "upstream": {
                "type": "openai_chat",
                "base_url": "https://example.test/v1",
                "api_key_env": "UPSTREAM_API_KEY",
            },
            "models": {"anthropic/claude-sonnet-4.6": {"upstream_model": "qwen/test"}},
        }
    )


@contextmanager
def _test_client() -> Iterator[TestClient]:
    app = create_app(make_config())
    with TestClient(app) as client:
        yield client


def test_health() -> None:
    with _test_client() as client:
        assert client.get("/health").json() == {"status": "ok"}


def test_models_without_client_auth_when_not_configured(monkeypatch) -> None:
    monkeypatch.delenv("CLIENT_API_KEYS", raising=False)
    with _test_client() as client:
        response = client.get("/v1/models")
        assert response.status_code == 200
        assert response.json()["data"][0]["id"] == "anthropic/claude-sonnet-4.6"


def test_retrieve_model_with_slash_in_id(monkeypatch) -> None:
    monkeypatch.delenv("CLIENT_API_KEYS", raising=False)
    with _test_client() as client:
        response = client.get("/v1/models/anthropic/claude-sonnet-4.6")
        assert response.status_code == 200
        assert response.json()["id"] == "anthropic/claude-sonnet-4.6"


def test_double_v1_models_alias_for_gateway_base_url(monkeypatch) -> None:
    monkeypatch.delenv("CLIENT_API_KEYS", raising=False)
    with _test_client() as client:
        response = client.get("/v1/v1/models")
        assert response.status_code == 200
        assert response.json()["data"][0]["id"] == "anthropic/claude-sonnet-4.6"


def test_models_rejects_invalid_client_key(monkeypatch) -> None:
    monkeypatch.setenv("CLIENT_API_KEYS", "local-secret")
    with _test_client() as client:
        response = client.get("/v1/models", headers={"Authorization": "Bearer wrong"})
        assert response.status_code == 401
        assert response.json()["error"]["type"] == "authentication_error"


def test_message_endpoint_forwards_to_openai_upstream(monkeypatch) -> None:
    monkeypatch.delenv("CLIENT_API_KEYS", raising=False)
    monkeypatch.setenv("UPSTREAM_API_KEY", "test-key")
    with _test_client() as client:
        with respx.mock(assert_all_called=True) as router:
            route = router.post("https://example.test/v1/chat/completions").mock(
                return_value=Response(
                    200,
                    json={
                        "choices": [{"finish_reason": "stop", "message": {"content": "Hello"}}],
                        "usage": {"prompt_tokens": 4, "completion_tokens": 2},
                    },
                )
            )

            response = client.post(
                "/v1/messages",
                json={
                    "model": "anthropic/claude-sonnet-4.6",
                    "max_tokens": 50,
                    "messages": [{"role": "user", "content": "Hi"}],
                },
            )

        assert response.status_code == 200
        assert route.calls.last.request.headers["authorization"] == "Bearer test-key"
        assert route.calls.last.request.content
        assert b'"model":"qwen/test"' in route.calls.last.request.content
        assert response.json()["model"] == "anthropic/claude-sonnet-4.6"
        assert response.json()["content"] == [{"type": "text", "text": "Hello"}]


def test_message_endpoint_accepts_thinking_without_forwarding_it(monkeypatch) -> None:
    monkeypatch.delenv("CLIENT_API_KEYS", raising=False)
    monkeypatch.setenv("UPSTREAM_API_KEY", "test-key")
    with _test_client() as client:
        with respx.mock(assert_all_called=True) as router:
            route = router.post("https://example.test/v1/chat/completions").mock(
                return_value=Response(
                    200,
                    json={
                        "choices": [{"finish_reason": "stop", "message": {"content": "Hello"}}],
                        "usage": {"prompt_tokens": 4, "completion_tokens": 2},
                    },
                )
            )

            response = client.post(
                "/v1/messages",
                json={
                    "model": "anthropic/claude-sonnet-4.6",
                    "max_tokens": 50,
                    "thinking": {"type": "enabled", "budget_tokens": 1024},
                    "messages": [{"role": "user", "content": "Hi"}],
                },
            )

        assert response.status_code == 200
        assert b'"thinking"' not in route.calls.last.request.content
        assert response.json()["content"] == [{"type": "text", "text": "Hello"}]


def test_double_v1_messages_alias_accepts_thinking(monkeypatch) -> None:
    monkeypatch.delenv("CLIENT_API_KEYS", raising=False)
    monkeypatch.setenv("UPSTREAM_API_KEY", "test-key")
    with _test_client() as client:
        with respx.mock(assert_all_called=True) as router:
            router.post("https://example.test/v1/chat/completions").mock(
                return_value=Response(
                    200,
                    json={
                        "choices": [{"finish_reason": "stop", "message": {"content": "Hello"}}],
                        "usage": {"prompt_tokens": 4, "completion_tokens": 2},
                    },
                )
            )

            response = client.post(
                "/v1/v1/messages",
                json={
                    "model": "anthropic/claude-sonnet-4.6",
                    "max_tokens": 50,
                    "thinking": {"type": "enabled", "budget_tokens": 1024},
                    "messages": [{"role": "user", "content": "Hi"}],
                },
            )

        assert response.status_code == 200
        assert response.json()["content"] == [{"type": "text", "text": "Hello"}]


def test_count_tokens_returns_input_tokens(monkeypatch) -> None:
    monkeypatch.delenv("CLIENT_API_KEYS", raising=False)
    with _test_client() as client:
        response = client.post(
            "/v1/messages/count_tokens",
            json={
                "model": "anthropic/claude-sonnet-4.6",
                "messages": [{"role": "user", "content": "Hello, world!"}],
            },
        )

    assert response.status_code == 200
    data = response.json()
    assert "input_tokens" in data
    assert isinstance(data["input_tokens"], int)
    assert data["input_tokens"] > 0


def test_count_tokens_includes_system_prompt(monkeypatch) -> None:
    monkeypatch.delenv("CLIENT_API_KEYS", raising=False)
    with _test_client() as client:
        with_system = client.post(
            "/v1/messages/count_tokens",
            json={
                "model": "anthropic/claude-sonnet-4.6",
                "messages": [{"role": "user", "content": "Hi"}],
                "system": "You are a helpful assistant.",
            },
        )
        without_system = client.post(
            "/v1/messages/count_tokens",
            json={
                "model": "anthropic/claude-sonnet-4.6",
                "messages": [{"role": "user", "content": "Hi"}],
            },
        )

    assert with_system.status_code == 200
    assert without_system.status_code == 200
    assert with_system.json()["input_tokens"] != without_system.json()["input_tokens"]


def test_count_tokens_rejects_unknown_model(monkeypatch) -> None:
    monkeypatch.delenv("CLIENT_API_KEYS", raising=False)
    with _test_client() as client:
        response = client.post(
            "/v1/messages/count_tokens",
            json={
                "model": "unknown/model",
                "messages": [{"role": "user", "content": "Hi"}],
            },
        )

    assert response.status_code == 404


def test_streaming_tool_call_maps_to_anthropic_sse(monkeypatch) -> None:
    monkeypatch.delenv("CLIENT_API_KEYS", raising=False)
    monkeypatch.setenv("UPSTREAM_API_KEY", "test-key")
    upstream_body = "\n".join(
        [
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1","type":"function","function":{"name":"lookup","arguments":"{\\"query\\""}}]}}]}',
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":":\\"x\\"}"}}]}}]}',
            'data: {"choices":[{"finish_reason":"tool_calls","delta":{}}]}',
            "data: [DONE]",
            "",
        ]
    )

    with _test_client() as client:
        with respx.mock(assert_all_called=True) as router:
            router.post("https://example.test/v1/chat/completions").mock(
                return_value=Response(200, content=upstream_body, headers={"content-type": "text/event-stream"})
            )

            response = client.post(
                "/v1/messages",
                json={
                    "model": "anthropic/claude-sonnet-4.6",
                    "max_tokens": 50,
                    "stream": True,
                    "messages": [{"role": "user", "content": "Hi"}],
                    "tools": [
                        {
                            "name": "lookup",
                            "description": "Lookup data",
                            "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}},
                        }
                    ],
                },
            )

    assert response.status_code == 200
    assert '"type": "tool_use"' in response.text
    assert '"id": "call_1"' in response.text
    assert '"name": "lookup"' in response.text
    assert '"type": "input_json_delta"' in response.text
    assert '"stop_reason": "tool_use"' in response.text
