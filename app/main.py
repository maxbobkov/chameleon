from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.config import AppConfig, load_config
from app.converters import build_model_response, build_models_response, build_openai_payload, estimate_tokens
from app.errors import anthropic_error, http_exception_handler
from app.models import CountTokensRequest, MessagesRequest
from app.upstream import UpstreamClient


def default_config_path() -> str:
    configured = os.getenv("CONFIG_PATH")
    if configured:
        return configured
    if Path("config.yml").exists():
        return "config.yml"
    return "config.example.yml"


def create_app(config: AppConfig | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        limits = httpx.Limits(
            max_keepalive_connections=20,
            max_connections=50,
            keepalive_expiry=30,
        )
        app.state.http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(app.state.config.upstream.timeout_seconds, connect=15.0),
            limits=limits,
        )
        try:
            yield
        finally:
            await app.state.http_client.aclose()

    app = FastAPI(title="Claude Desktop Model Mask Proxy", version="0.2.0", lifespan=lifespan)
    app.state.config = config or load_config(default_config_path())
    app.add_exception_handler(HTTPException, http_exception_handler)

    def get_config() -> AppConfig:
        return app.state.config

    def get_upstream_client(
        cfg: AppConfig = Depends(get_config),
    ) -> UpstreamClient:
        return UpstreamClient(cfg, app.state.http_client)

    def require_client_key(
        cfg: AppConfig = Depends(get_config),
        authorization: str | None = Header(default=None),
        x_api_key: str | None = Header(default=None),
    ) -> None:
        accepted = cfg.client_api_keys
        if not accepted:
            return
        candidates = []
        if authorization:
            candidates.append(authorization.removeprefix("Bearer ").strip())
        if x_api_key:
            candidates.append(x_api_key.strip())
        if not any(candidate in accepted for candidate in candidates):
            raise anthropic_error(401, "authentication_error", "Invalid client API key")

    @app.api_route("/", methods=["GET", "HEAD"])
    async def root() -> dict[str, str]:
        return {"app": "claude-model-proxy", "version": "0.2.0"}

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/v1/models", dependencies=[Depends(require_client_key)])
    @app.get("/v1/models", dependencies=[Depends(require_client_key)])
    @app.get("/models", dependencies=[Depends(require_client_key)])
    async def list_models(cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
        return build_models_response(cfg)

    @app.get("/v1/v1/models/{model_id:path}", dependencies=[Depends(require_client_key)])
    @app.get("/v1/models/{model_id:path}", dependencies=[Depends(require_client_key)])
    @app.get("/models/{model_id:path}", dependencies=[Depends(require_client_key)])
    async def retrieve_model(model_id: str, cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
        if model_id not in cfg.models:
            raise anthropic_error(404, "not_found_error", f"Unknown model: {model_id}")
        return build_model_response(model_id)

    @app.post("/v1/v1/messages/count_tokens", dependencies=[Depends(require_client_key)])
    @app.post("/v1/messages/count_tokens", dependencies=[Depends(require_client_key)])
    @app.post("/messages/count_tokens", dependencies=[Depends(require_client_key)])
    async def count_tokens(
        request: CountTokensRequest,
        cfg: AppConfig = Depends(get_config),
    ) -> dict[str, Any]:
        if request.model not in cfg.models:
            raise anthropic_error(404, "not_found_error", f"Unknown model: {request.model}")
        input_tokens = estimate_tokens(
            messages=request.messages,
            system=request.system,
            tools=request.tools,
        )
        return {"input_tokens": input_tokens}

    @app.post("/v1/v1/messages", dependencies=[Depends(require_client_key)], response_model=None)
    @app.post("/v1/messages", dependencies=[Depends(require_client_key)], response_model=None)
    @app.post("/messages", dependencies=[Depends(require_client_key)], response_model=None)
    async def create_message(
        request: MessagesRequest,
        cfg: AppConfig = Depends(get_config),
        upstream: UpstreamClient = Depends(get_upstream_client),
    ) -> Response:
        if cfg.upstream.type == "anthropic_messages":
            if request.stream:
                return StreamingResponse(upstream.anthropic_stream(request), media_type="text/event-stream")
            return JSONResponse(await upstream.anthropic_complete(request))

        payload = build_openai_payload(request, cfg)
        if request.stream:
            return StreamingResponse(upstream.openai_stream(payload, request.model), media_type="text/event-stream")
        return JSONResponse(await upstream.openai_complete(payload, request.model))

    return app


app = create_app()
