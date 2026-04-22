"""
Kimi CLI Proxy — OpenAI-compatible HTTP bridge for Kimi Code CLI.

Exposes your local `kimi` binary as an OpenAI-compatible chat-completion
endpoint so that any tool speaking the OpenAI wire protocol (Hermes, Open
WebUI, LobeChat, Continue.dev, etc.) can use your existing Kimi subscription
instead of paying for OpenRouter / third-party API keys.

Usage:
    python kimi_cli_proxy.py
    # or
    KIMI_BIN=/usr/local/bin/kimi python kimi_cli_proxy.py

Environment variables:
    KIMI_BIN        Path to the `kimi` executable (default: ~/.local/bin/kimi)
    KIMI_PROXY_PORT HTTP port to listen on (default: 8765)
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

__version__ = "0.1.0"

app = FastAPI(title="Kimi CLI Proxy", version=__version__)

KIMI_BIN = os.environ.get("KIMI_BIN", str(Path.home() / ".local" / "bin" / "kimi"))
DEFAULT_MODEL = "kimi-k2.6"


def _run_kimi(prompt: str, session_id: str | None = None, max_steps: int = 10) -> dict:
    """Invoke `kimi` CLI in non-interactive print mode and parse the JSON output."""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"

    cmd = [
        KIMI_BIN,
        "-p", prompt,
        "--print",
        "--output-format", "stream-json",
        "--max-steps-per-turn", str(max_steps),
    ]
    if session_id:
        cmd.extend(["-r", session_id])

    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=300,
    )

    out = proc.stdout if proc.stdout is not None else ""
    err = proc.stderr if proc.stderr is not None else ""

    # The first JSON-looking line is the assistant response.
    parsed: dict | None = None
    for line in out.splitlines():
        line = line.strip()
        if line.startswith('{"role"'):
            try:
                parsed = json.loads(line)
                break
            except json.JSONDecodeError:
                continue

    # Grab the session-id hint if present.
    new_session_id: str | None = None
    for line in (out + err).splitlines():
        if line.strip().startswith("To resume this session:"):
            parts = line.strip().split()
            if parts:
                new_session_id = parts[-1]

    if parsed is None:
        return {
            "error": True,
            "raw_stdout": out,
            "raw_stderr": err,
            "returncode": proc.returncode,
            "session_id": new_session_id,
        }

    text_parts = []
    for block in parsed.get("content", []):
        if block.get("type") == "text":
            text_parts.append(block.get("text", ""))

    return {
        "text": "\n".join(text_parts),
        "session_id": new_session_id,
        "raw": parsed,
    }


def _compress_messages(messages: list[dict], max_turns: int = 30) -> list[dict]:
    """Trim conversation history to avoid overwhelming the CLI context window.

    Keeps system prompts and the most recent `max_turns` messages.
    Drops older turns silently — Hermes already compresses upstream,
    this is a last-resort safety cap before the prompt hits Kimi.
    """
    if len(messages) <= max_turns:
        return messages

    system_msgs = [m for m in messages if m.get("role") == "system"]
    other_msgs = [m for m in messages if m.get("role") != "system"]

    # Keep only the latest max_turns non-system messages.
    trimmed = other_msgs[-max_turns:]

    # If we truncated, inject a tiny marker so the model knows context was cut.
    if len(other_msgs) > max_turns:
        trimmed.insert(
            0,
            {
                "role": "user",
                "content": f"[Earlier conversation ({len(other_msgs) - max_turns} turns) was truncated for brevity. Continue from here.]",
            },
        )

    return system_msgs + trimmed


def _messages_to_prompt(messages: list[dict]) -> str:
    """Flatten an OpenAI messages array into a single string for `kimi -p`."""
    parts = []
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        if isinstance(content, list):
            texts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    texts.append(block.get("text", ""))
            content = "\n".join(texts)
        parts.append(f"{role.upper()}: {content}")
    return "\n\n".join(parts)


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    try:
        body = await request.json()
    except Exception as exc:
        return JSONResponse(
            status_code=400,
            content={"error": {"message": f"Invalid JSON: {exc}", "type": "invalid_request_error"}},
        )

    messages = body.get("messages", [])
    stream = body.get("stream", False)
    model = body.get("model", DEFAULT_MODEL)

    messages = _compress_messages(messages)
    prompt = _messages_to_prompt(messages)
    result = await asyncio.to_thread(_run_kimi, prompt)

    if result.get("error"):
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "message": f"Kimi CLI failed: {result.get('raw_stderr', '')}",
                    "type": "kimi_cli_error",
                }
            },
        )

    if stream:
        def event_stream():
            text = result.get("text", "")
            chunk_id = f"kimi-cli-{int(time.time())}"
            created = int(time.time())
            words = text.split(" ")
            for i, word in enumerate(words):
                suffix = " " if i < len(words) - 1 else ""
                chunk = {
                    "id": chunk_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": word + suffix},
                            "finish_reason": None,
                        }
                    ],
                }
                yield f"data: {json.dumps(chunk)}\n\n"
            final_chunk = {
                "id": chunk_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [
                    {"index": 0, "delta": {}, "finish_reason": "stop"}
                ],
            }
            yield f"data: {json.dumps(final_chunk)}\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(event_stream(), media_type="text/event-stream")

    response = {
        "id": f"kimi-cli-{int(time.time())}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": result.get("text", ""),
                },
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        },
    }
    return JSONResponse(content=response)


@app.get("/v1/models")
async def list_models():
    return {
        "object": "list",
        "data": [
            {
                "id": DEFAULT_MODEL,
                "object": "model",
                "created": 0,
                "owned_by": "moonshot",
            }
        ],
    }


@app.get("/health")
async def health():
    return {"status": "ok", "kimi_bin": KIMI_BIN, "version": __version__}


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("KIMI_PROXY_PORT", "8765"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
