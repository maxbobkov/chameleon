from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from functools import lru_cache
from typing import Any

import tiktoken
from tiktoken import Encoding

from app.config import AppConfig
from app.errors import anthropic_error
from app.models import MessagesRequest


@lru_cache(maxsize=1)
def _get_encoding() -> Encoding | None:
    try:
        return tiktoken.get_encoding("cl100k_base")
    except Exception:
        return None


UNSUPPORTED_REQUEST_FIELDS = {
    "thinking",
    "container",
    "context_management",
    "mcp_servers",
    "service_tier",
}


def new_message_id() -> str:
    return f"msg_{uuid.uuid4().hex[:24]}"


def build_models_response(config: AppConfig) -> dict[str, Any]:
    model_ids = list(config.models.keys())
    return {
        "data": [build_model_response(mid) for mid in model_ids],
        "has_more": False,
        "first_id": model_ids[0] if model_ids else None,
        "last_id": model_ids[-1] if model_ids else None,
    }


def build_model_response(model_id: str) -> dict[str, Any]:
    return {
        "type": "model",
        "id": model_id,
        "display_name": model_id.removeprefix("anthropic/"),
        "created_at": "2026-01-01T00:00:00Z",
    }


def normalize_text_content(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
            elif isinstance(block, dict) and block.get("type") == "tool_result":
                tool_content = block.get("content", "")
                parts.append(normalize_text_content(tool_content))
            else:
                raise ValueError(f"Unsupported content block: {block!r}")
        return "\n".join(part for part in parts if part)
    raise ValueError(f"Unsupported content type: {type(content).__name__}")


def _collect_system_parts(system: str | list[dict[str, Any]] | None, messages: list[dict[str, Any]]) -> tuple[list[str], list[dict[str, Any]]]:
    parts: list[str] = []
    if system is not None:
        text = normalize_text_content(system)
        if text:
            parts.append(text)

    non_system: list[dict[str, Any]] = []
    for message in messages:
        if message.get("role") == "system":
            text = normalize_text_content(message.get("content"))
            if text:
                parts.append(text)
        else:
            non_system.append(message)
    return parts, non_system


def anthropic_system_to_openai(system: str | list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if system is None:
        return []
    return [{"role": "system", "content": normalize_text_content(system)}]


def merge_system_into_user_message(
    system: str | list[dict[str, Any]] | None,
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    system_parts, non_system = _collect_system_parts(system, messages)
    if not system_parts:
        return non_system

    system_text = "\n\n".join(system_parts)
    prefix = f"System instructions:\n{system_text}"

    merged = [dict(message) for message in non_system]

    for idx, message in enumerate(merged):
        if message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, str):
                merged[idx] = {**message, "content": f"{prefix}\n\nUser message:\n{content}"}
            elif isinstance(content, list):
                merged[idx] = {**message, "content": [{"type": "text", "text": prefix}, *content]}
            else:
                merged[idx] = {**message, "content": f"{prefix}\n\nUser message:\n{normalize_text_content(content)}"}
            return merged

    merged.insert(0, {"role": "user", "content": prefix})
    return merged


def anthropic_messages_to_openai(messages: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        content = message.get("content")
        if role not in {"user", "assistant"}:
            raise ValueError(f"Unsupported message role: {role!r}")

        if isinstance(content, list) and any(
            isinstance(block, dict) and block.get("type") == "tool_result" for block in content
        ):
            text_blocks: list[Any] = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    tool_use_id = block.get("tool_use_id") or f"toolu_{uuid.uuid4().hex[:18]}"
                    converted.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_use_id,
                            "content": normalize_text_content(block.get("content", "")),
                        }
                    )
                else:
                    text_blocks.append(block)
            if text_blocks:
                converted.append({"role": role, "content": normalize_text_content(text_blocks)})
            continue

        if isinstance(content, list):
            text_blocks: list[Any] = []
            tool_calls: list[dict[str, Any]] = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    tool_calls.append(
                        {
                            "id": block.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                            "type": "function",
                            "function": {
                                "name": block.get("name", ""),
                                "arguments": json.dumps(block.get("input", {})),
                            },
                        }
                    )
                else:
                    text_blocks.append(block)
            openai_message: dict[str, Any] = {
                "role": role,
                "content": normalize_text_content(text_blocks) if text_blocks else None,
            }
            if tool_calls:
                openai_message["tool_calls"] = tool_calls
        else:
            openai_message = {"role": role, "content": normalize_text_content(content)}
        converted.append(openai_message)
    return converted


def anthropic_tools_to_openai(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    if not tools:
        return None
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool.get("description", ""),
                "parameters": tool.get("input_schema", {"type": "object", "properties": {}}),
            },
        }
        for tool in tools
    ]


def anthropic_tool_choice_to_openai(tool_choice: dict[str, Any] | str | None) -> Any:
    if tool_choice is None:
        return None
    if isinstance(tool_choice, str):
        if tool_choice == "any":
            return "required"
        if tool_choice == "auto":
            return "auto"
        return None
    choice_type = tool_choice.get("type")
    if choice_type == "auto":
        return "auto"
    if choice_type == "any":
        return "required"
    if choice_type == "tool":
        return {"type": "function", "function": {"name": tool_choice.get("name", "")}}
    return None


def build_openai_payload(request: MessagesRequest, config: AppConfig) -> dict[str, Any]:
    unknown = UNSUPPORTED_REQUEST_FIELDS.intersection(request.model_extra or {})
    if unknown and config.defaults.unsupported_fields == "error":
        fields = ", ".join(sorted(unknown))
        raise anthropic_error(400, "invalid_request_error", f"Unsupported request fields: {fields}")

    mapping = config.models.get(request.model)
    if not mapping:
        raise anthropic_error(404, "not_found_error", f"Unknown model: {request.model}")

    try:
        if config.defaults.system_prompt_mode == "user_message":
            merged_messages = merge_system_into_user_message(request.system, request.messages)
            messages = anthropic_messages_to_openai(merged_messages)
        else:
            messages = anthropic_system_to_openai(request.system)
            messages.extend(anthropic_messages_to_openai(request.messages))
    except ValueError as exc:
        raise anthropic_error(400, "invalid_request_error", str(exc)) from exc

    payload: dict[str, Any] = {
        "model": mapping.upstream_model,
        "messages": messages,
        "max_tokens": request.max_tokens or config.defaults.max_tokens,
        "stream": request.stream,
    }
    for source, target in (
        (request.temperature, "temperature"),
        (request.top_p, "top_p"),
        (request.stop_sequences, "stop"),
    ):
        if source is not None:
            payload[target] = source

    if config.defaults.tool_call_mode == "forward":
        tools = anthropic_tools_to_openai(request.tools)
        if tools:
            payload["tools"] = tools
        tool_choice = anthropic_tool_choice_to_openai(request.tool_choice)
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice

    return payload


def map_stop_reason(reason: str | None) -> str:
    return {
        "stop": "end_turn",
        "length": "max_tokens",
        "tool_calls": "tool_use",
        "content_filter": "stop_sequence",
    }.get(reason or "", "end_turn")


def usage_from_openai(payload: dict[str, Any]) -> dict[str, int]:
    usage = payload.get("usage") or {}
    return {
        "input_tokens": int(usage.get("prompt_tokens") or 0),
        "output_tokens": int(usage.get("completion_tokens") or 0),
    }


def openai_response_to_anthropic(payload: dict[str, Any], visible_model: str) -> dict[str, Any]:
    choice = (payload.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    content: list[dict[str, Any]] = []
    text = message.get("content")
    if text:
        content.append({"type": "text", "text": text})

    for tool_call in message.get("tool_calls") or []:
        function = tool_call.get("function") or {}
        raw_args = function.get("arguments") or "{}"
        try:
            parsed_args = json.loads(raw_args)
        except json.JSONDecodeError:
            parsed_args = {"arguments": raw_args}
        content.append(
            {
                "type": "tool_use",
                "id": tool_call.get("id") or f"toolu_{uuid.uuid4().hex[:18]}",
                "name": function.get("name", ""),
                "input": parsed_args,
            }
        )

    if not content:
        content.append({"type": "text", "text": ""})

    return {
        "id": new_message_id(),
        "type": "message",
        "role": "assistant",
        "model": visible_model,
        "content": content,
        "stop_reason": map_stop_reason(choice.get("finish_reason")),
        "stop_sequence": None,
        "usage": usage_from_openai(payload),
    }


def estimate_tokens(
    messages: list[dict[str, Any]],
    system: str | list[dict[str, Any]] | None = None,
    tools: list[dict[str, Any]] | None = None,
) -> int:
    text_parts: list[str] = []

    if system is not None:
        text_parts.append(normalize_text_content(system))

    if tools:
        for tool in tools:
            text_parts.append(json.dumps(tool, ensure_ascii=False))

    for message in messages:
        content = message.get("content")
        role = message.get("role", "")
        text_parts.append(role)
        if isinstance(content, str):
            text_parts.append(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, str):
                    text_parts.append(block)
                elif isinstance(block, dict):
                    text_parts.append(json.dumps(block, ensure_ascii=False))

    combined = "\n".join(text_parts)
    encoding = _get_encoding()
    if encoding is not None:
        return len(encoding.encode(combined))
    return len(combined) // 4
