# Kimi CLI Proxy

> Turn your local [Kimi Code CLI](https://github.com/MoonshotAI/kimi-cli) into an OpenAI-compatible HTTP endpoint — reuse your existing subscription instead of paying for OpenRouter API keys.

## What is this?

**Kimi CLI Proxy** is a tiny FastAPI bridge that wraps the `kimi` binary and exposes it as a standard `/v1/chat/completions` endpoint. Any tool that speaks the OpenAI wire protocol (Hermes, Open WebUI, LobeChat, Continue.dev, etc.) can now use your **Kimi Allegretto** subscription directly.

```
[Your App] ──OpenAI API──► [Kimi CLI Proxy :8765] ──stdio──► [kimi --print]
```

## Install

```bash
# 1. Clone
git clone https://github.com/erdenayyildiz/kimi-cli-proxy.git
cd kimi-cli-proxy

# 2. Install deps
pip install fastapi uvicorn

# 3. Make sure `kimi` is on your PATH
#    (install from https://github.com/MoonshotAI/kimi-cli)
```

## Usage

```bash
python kimi_cli_proxy.py
```

The server starts on `http://127.0.0.1:8765` by default.

### Environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `KIMI_BIN` | `~/.local/bin/kimi` | Path to the `kimi` executable |
| `KIMI_PROXY_PORT` | `8765` | HTTP port to listen on |

### Test it

```bash
curl http://localhost:8765/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "kimi-k2.6",
    "messages": [{"role": "user", "content": "Hello!"}]
  }'
```

## Hermes Integration Example

Add to your `~/.hermes/config.yaml`:

```yaml
model:
  name: moonshotai/kimi-k2.6
  provider: kimi-cli-proxy

providers:
  kimi-cli-proxy:
    name: "Kimi CLI Proxy"
    api: "http://127.0.0.1:8765/v1"
    key_env: "KIMI_DUMMY_KEY"
    transport: openai_chat
```

Restart Hermes gateway — it will now route all LLM calls through your local Kimi CLI.

## How it works

1. Receives an OpenAI-format `chat.completions` request.
2. Flattens the `messages` array into a single prompt string.
3. Runs `kimi -p "<prompt>" --print --output-format stream-json` in a background thread.
4. Parses the JSON response and returns it in standard OpenAI format.

Each request spins up a fresh `kimi` process (~5-10s cold-start). Session persistence is handled by Kimi's own `-r <session_id>` resume mechanism; the proxy extracts the session ID from stderr and could forward it on subsequent turns (future work).

## License

MIT
