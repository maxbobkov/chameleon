# Claude Desktop Model Mask Proxy

Lightweight Docker proxy that exposes an Anthropic-compatible API to Claude Desktop while forwarding requests to a configurable external provider.

The proxy advertises only the configured visible model IDs, for example:

- `anthropic/claude-haiku-4.5`
- `anthropic/claude-sonnet-4.6`
- `anthropic/claude-fable-5`
- `anthropic/claude-opus-4.8`
- `anthropic/claude-sonnet-5`

Internally each visible model maps to an upstream model in `config.yml`.

## Quick Start

```bash
cp .env.example .env
cp config.example.yml config.yml
```

Edit `.env`:

```bash
UPSTREAM_API_KEY=rusgpt-YOUR_API_KEY
CLIENT_API_KEYS=
```

Run:

```bash
docker compose up --build
```

Point Claude Desktop custom endpoint at:

```text
http://localhost:8080
```

The proxy also accepts `http://localhost:8080/v1` for clients that do not append `/v1` automatically.

## Smoke Test

```bash
curl http://localhost:8080/v1/models
```

Non-streaming message:

```bash
curl http://localhost:8080/v1/messages \
  -H "Content-Type: application/json" \
  -d '{
    "model": "anthropic/claude-sonnet-4.6",
    "max_tokens": 256,
    "messages": [{"role": "user", "content": "Say hello"}]
  }'
```

Streaming message:

```bash
curl -N http://localhost:8080/v1/messages \
  -H "Content-Type: application/json" \
  -d '{
    "model": "anthropic/claude-sonnet-4.6",
    "max_tokens": 256,
    "stream": true,
    "messages": [{"role": "user", "content": "Count to five"}]
  }'
```

## Configuration

`config.yml` controls the upstream provider and model mask:

```yaml
upstream:
  type: openai_chat
  base_url: https://rus-gpt.com/api/v1
  api_key_env: UPSTREAM_API_KEY

models:
  anthropic/claude-sonnet-4.6:
    upstream_model: qwen/qwen3-30b-a3b-instruct-2507

defaults:
  max_tokens: 4096
  unsupported_fields: ignore
  system_prompt_mode: user_message
  tool_call_mode: forward
```

The default upstream mode is `openai_chat`, which sends requests to `/chat/completions`.

`unsupported_fields: ignore` is important for Claude Desktop compatibility. Claude Desktop may send Anthropic-specific fields such as `thinking`; OpenAI-compatible upstreams do not accept them, so the proxy drops those fields before forwarding the request.

`system_prompt_mode: user_message` is useful for OpenAI-compatible upstreams that reject `{"role":"system"}` messages. Claude Desktop can still send Anthropic's top-level `system` field; the proxy folds it into the first user message before forwarding.

`tool_call_mode: forward` forwards Claude Desktop tools to upstream providers as OpenAI-compatible function tools. Use `disable` only as a fallback for providers that do not support function calling.

`anthropic_messages` is also supported for providers that accept Anthropic-style `POST /messages`; in that mode the proxy mainly rewrites the model name and preserves the visible model name in responses.

## Updating Existing Configs

If you created `config.yml` before this compatibility behavior was added, make sure it contains:

```yaml
defaults:
  max_tokens: 4096
  unsupported_fields: ignore
  system_prompt_mode: user_message
  tool_call_mode: forward
```

## Client Authentication

By default `CLIENT_API_KEYS` is empty, so local Claude Desktop requests are accepted without checking the client key.

To require a key:

```bash
CLIENT_API_KEYS=local-secret
```

Then Claude Desktop must send either:

- `Authorization: Bearer local-secret`
- `x-api-key: local-secret`

## Development

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
pytest
```
