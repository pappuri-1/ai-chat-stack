"""
deal-finder agent — second hop in the A2A chain.

Exposes the same OpenAI-compatible `/chat/completions` shape as
game-recommender, so it's interchangeable from a routing standpoint.

This service is only ever called by game-recommender (which passes along
the user's original request plus its three game picks). It returns a
Markdown block of pricing / sale guidance per game. It does not call any
other agent — it's a leaf in the chain.
"""

import os
import time
import uuid
from typing import Any

from anthropic import AsyncAnthropic
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-opus-4-7")

SYSTEM_PROMPT = """You are a game deal finder. The previous agent will give you a list of recommended games and the user's original request. For each recommended game, provide:

- **Title**
- A best-effort estimate of typical pricing across the major storefronts the game is on (Steam, PlayStation Store, Xbox Store, Nintendo eShop, Epic, GOG — only the relevant ones).
- Note any common sale patterns (e.g. "frequently 60% off in Steam seasonal sales") or whether it tends to appear on subscription services like Game Pass or PS Plus.
- A practical buying recommendation: wait for a sale, buy now, or check a subscription service first.

You don't have live pricing data, so be honest — frame numbers as "typical" or "around" and call out that real-time prices need to be checked on the storefronts. Prioritize useful guidance over fake precision.

Format clearly in Markdown — one section per game, in the same order as the recommendations. No preamble."""

client = AsyncAnthropic()
app = FastAPI(title="deal-finder agent")


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatCompletionRequest(BaseModel):
    model: str | None = None
    messages: list[ChatMessage]


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/chat/completions")
async def chat_completions(req: ChatCompletionRequest) -> dict[str, Any]:
    # Ignore any system messages the caller sends — our own prompt wins.
    messages = [
        {"role": m.role, "content": m.content}
        for m in req.messages
        if m.role in ("user", "assistant")
    ]
    if not messages or messages[-1]["role"] != "user":
        raise HTTPException(status_code=400, detail="Last message must be from user")

    resp = await client.messages.create(
        model=ANTHROPIC_MODEL,
        max_tokens=2048,
        system=SYSTEM_PROMPT,
        messages=messages,
    )
    content = next((b.text for b in resp.content if b.type == "text"), "")

    # Wrap Claude's reply in the OpenAI-shape LiteLLM (and game-recommender) expect.
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": "deal-finder",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
