from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, HttpUrl, field_validator


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8080
    log_level: str = "info"


class AuthConfig(BaseModel):
    client_api_keys_env: str = "CLIENT_API_KEYS"


class UpstreamConfig(BaseModel):
    type: Literal["openai_chat", "anthropic_messages"] = "openai_chat"
    base_url: HttpUrl
    api_key_env: str = "UPSTREAM_API_KEY"
    timeout_seconds: float = 120
    headers: dict[str, str] = Field(default_factory=dict)

    @property
    def api_key(self) -> str:
        value = os.getenv(self.api_key_env, "")
        if not value:
            raise RuntimeError(f"Missing upstream API key env var: {self.api_key_env}")
        return value


class ModelMapping(BaseModel):
    upstream_model: str


class DefaultsConfig(BaseModel):
    max_tokens: int = 4096
    unsupported_fields: Literal["error", "ignore"] = "error"
    system_prompt_mode: Literal["system_message", "user_message"] = "system_message"
    tool_call_mode: Literal["forward", "disable"] = "forward"


class AppConfig(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    upstream: UpstreamConfig
    models: dict[str, ModelMapping]
    defaults: DefaultsConfig = Field(default_factory=DefaultsConfig)

    @field_validator("models")
    @classmethod
    def validate_models(cls, value: dict[str, ModelMapping]) -> dict[str, ModelMapping]:
        if not value:
            raise ValueError("At least one visible model must be configured")
        return value

    @property
    def client_api_keys(self) -> set[str]:
        raw = os.getenv(self.auth.client_api_keys_env, "")
        return {part.strip() for part in raw.split(",") if part.strip()}


def load_config(path: str | os.PathLike[str]) -> AppConfig:
    config_path = Path(path)
    with config_path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    return AppConfig.model_validate(raw)
