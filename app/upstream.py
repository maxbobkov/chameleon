from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.config import AppConfig
from app.converters import map_stop_reason, new_message_id, openai_response_to_anthropic
from app.errors import anthropic_error
from app.models import MessagesRequest

MAX_RETRIES = 3
RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})


def sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _teardown_stream(stop_reason: str, text_block_index: int | None, started_tool_blocks: list[dict[str, Any]], next_block_index: int) -> str:
    parts: list[str] = []
    if text_block_index is not None:
        parts.append(sse("content_block_stop", {"type": "content_block_stop", "index": text_block_index}))
    for state in started_tool_blocks:
        parts.append(sse("content_block_stop", {"type": "content_block_stop", "index": state["block_index"]}))
    parts.append(sse("message_delta", {
        "type": "message_delta",
        "delta": {"stop_reason": stop_reason, "stop_sequence": None},
        "usage": {"output_tokens": 0},
    }))
    parts.append(sse("message_stop", {"type": "message_stop"}))
    parts.append("data: [DONE]\n\n")
    return "".join(parts)


class UpstreamClient:
    def __init__(self, config: AppConfig, client: httpx.AsyncClient) -> None:
        self.config = config
        self.client = client

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.config.upstream.api_key}",
            "Content-Type": "application/json",
            **self.config.upstream.headers,
        }

    def _url(self, path: str) -> str:
        return f"{str(self.config.upstream.base_url).rstrip('/')}/{path.lstrip('/')}"

    async def _post_with_retry(self, url: str, payload: dict[str, Any]) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(MAX_RETRIES + 1):
            try:
                response = await self.client.post(url, headers=self._headers(), json=payload)
                if response.status_code < 500 or response.status_code not in RETRYABLE_STATUSES:
                    return response
                if attempt == MAX_RETRIES:
                    return response
            except httpx.TransportError as exc:
                if attempt == MAX_RETRIES:
                    raise
                last_exc = exc
            backoff = (2 ** attempt) * 0.5
            await asyncio.sleep(backoff)
        raise last_exc  # type: ignore[misc]

    async def openai_complete(self, payload: dict[str, Any], visible_model: str) -> dict[str, Any]:
        response = await self._post_with_retry(self._url("/chat/completions"), payload)
        if response.status_code >= 400:
            raise anthropic_error(
                response.status_code,
                "api_error",
                f"Upstream returned {response.status_code}: {response.text[:1000]}",
            )
        return openai_response_to_anthropic(response.json(), visible_model)

    async def anthropic_complete(self, request: MessagesRequest) -> dict[str, Any]:
        mapping = self.config.models.get(request.model)
        if not mapping:
            raise anthropic_error(404, "not_found_error", f"Unknown model: {request.model}")
        payload = request.model_dump(exclude_none=True)
        visible_model = request.model
        payload["model"] = mapping.upstream_model
        response = await self._post_with_retry(self._url("/messages"), payload)
        if response.status_code >= 400:
            raise anthropic_error(
                response.status_code,
                "api_error",
                f"Upstream returned {response.status_code}: {response.text[:1000]}",
            )
        data = response.json()
        data["model"] = visible_model
        return data

    async def openai_stream(self, payload: dict[str, Any], visible_model: str) -> AsyncIterator[str]:
        payload = dict(payload)
        payload["stream"] = True
        yield sse(
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": new_message_id(),
                    "type": "message",
                    "role": "assistant",
                    "model": visible_model,
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 0, "output_tokens": 0},
                },
            },
        )

        block_started = False
        text_block_index: int | None = None
        next_block_index = 0
        tool_blocks: dict[int, dict[str, Any]] = {}
        stop_reason = "end_turn"
        error_occurred = False

        try:
            async with self.client.stream(
                "POST",
                self._url("/chat/completions"),
                headers=self._headers(),
                json=payload,
            ) as response:
                if response.status_code >= 400:
                    text = await response.aread()
                    yield sse(
                        "error",
                        {
                            "type": "error",
                            "error": {
                                "type": "api_error",
                                "message": f"Upstream returned {response.status_code}: {text.decode('utf-8', 'replace')[:1000]}",
                            },
                        },
                    )
                    error_occurred = True
                    return

                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    raw = line.removeprefix("data:").strip()
                    if raw == "[DONE]":
                        break
                    try:
                        chunk = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    choice = (chunk.get("choices") or [{}])[0]
                    finish_reason = choice.get("finish_reason")
                    if finish_reason:
                        stop_reason = map_stop_reason(finish_reason)
                    delta = choice.get("delta") or {}
                    text_delta = delta.get("content")
                    if text_delta:
                        if not block_started:
                            block_started = True
                            text_block_index = next_block_index
                            next_block_index += 1
                            yield sse(
                                "content_block_start",
                                {
                                    "type": "content_block_start",
                                    "index": text_block_index,
                                    "content_block": {"type": "text", "text": ""},
                                },
                            )
                        yield sse(
                            "content_block_delta",
                            {
                                "type": "content_block_delta",
                                "index": text_block_index,
                                "delta": {"type": "text_delta", "text": text_delta},
                            },
                        )
                    for tool_delta in delta.get("tool_calls") or []:
                        upstream_index = int(tool_delta.get("index") or 0)
                        state = tool_blocks.setdefault(
                            upstream_index,
                            {
                                "block_index": None,
                                "id": None,
                                "name": None,
                                "pending_json": "",
                                "started": False,
                            },
                        )
                        if tool_delta.get("id"):
                            state["id"] = tool_delta["id"]
                        function = tool_delta.get("function") or {}
                        if function.get("name"):
                            state["name"] = function["name"]
                        if function.get("arguments"):
                            state["pending_json"] += function["arguments"]

                        if not state["started"] and state["name"]:
                            state["block_index"] = next_block_index
                            next_block_index += 1
                            state["started"] = True
                            yield sse(
                                "content_block_start",
                                {
                                    "type": "content_block_start",
                                    "index": state["block_index"],
                                    "content_block": {
                                        "type": "tool_use",
                                        "id": state["id"] or f"toolu_{upstream_index}_{new_message_id()}",
                                        "name": state["name"],
                                        "input": {},
                                    },
                                },
                            )

                        if state["started"] and state["pending_json"]:
                            yield sse(
                                "content_block_delta",
                                {
                                    "type": "content_block_delta",
                                    "index": state["block_index"],
                                    "delta": {
                                        "type": "input_json_delta",
                                        "partial_json": state["pending_json"],
                                    },
                                },
                            )
                            state["pending_json"] = ""

        except Exception as exc:
            yield sse(
                "error",
                {
                    "type": "error",
                    "error": {"type": "api_error", "message": f"Proxy stream error: {exc}"},
                },
            )
            error_occurred = True

        if error_occurred:
            return

        started_tool_blocks = [state for _, state in sorted(tool_blocks.items()) if state["started"]]
        if not block_started and not started_tool_blocks:
            yield sse(
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": next_block_index,
                    "content_block": {"type": "text", "text": ""},
                },
            )
            text_block_index = next_block_index
            next_block_index += 1
        yield _teardown_stream(stop_reason, text_block_index, started_tool_blocks, next_block_index)

    async def anthropic_stream(self, request: MessagesRequest) -> AsyncIterator[bytes]:
        mapping = self.config.models.get(request.model)
        if not mapping:
            yield sse(
                "error",
                {
                    "type": "error",
                    "error": {"type": "not_found_error", "message": f"Unknown model: {request.model}"},
                },
            ).encode()
            return
        payload = request.model_dump(exclude_none=True)
        payload["model"] = mapping.upstream_model
        async with self.client.stream(
            "POST", self._url("/messages"), headers=self._headers(), json=payload
        ) as response:
            if response.status_code >= 400:
                text = await response.aread()
                yield sse(
                    "error",
                    {
                        "type": "error",
                        "error": {
                            "type": "api_error",
                            "message": f"Upstream returned {response.status_code}: {text.decode('utf-8', 'replace')[:1000]}",
                        },
                    },
                ).encode()
                return
            async for chunk in response.aiter_bytes():
                yield chunk
