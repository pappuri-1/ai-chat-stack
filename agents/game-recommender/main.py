"""
game-recommender agent — first hop in the A2A chain.

Exposes an OpenAI-compatible `/chat/completions` endpoint so LiteLLM can talk
to it like any other model. On each request it:

  1. Asks Claude to pick three games that fit the user's described mood.
  2. Forwards those picks to the deal-finder agent over plain HTTP (the A2A
     handoff). deal-finder is reached via its container hostname on the
     shared docker network — this service does not go back through LiteLLM
     for that second hop.
  3. Concatenates `recommendations + deals` and returns one combined reply.

Failures from deal-finder degrade gracefully: the user still sees the game
recommendations with a small note that the deals lookup didn't succeed.
"""

import os
import time
import uuid
from typing import Any

import httpx
from anthropic import AsyncAnthropic
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-opus-4-7")

# URL of the deal-finder agent on the shared docker network. Set via
# DEAL_FINDER_URL in docker-compose.yml so the value is config, not code.
DEAL_FINDER_URL = os.environ.get("DEAL_FINDER_URL", "http://deal-finder:8000")

SYSTEM_PROMPT = """You are a game recommendation specialist. The user describes the kind of game they're in the mood for. Your job is to:

1. Identify the user's preferences from what they say (genre, mood, player count, platform, length, similar games they like, etc.). If anything important is missing, make a reasonable assumption — do not ask follow-up questions.
2. Recommend 3 specific games that fit. For each, include:
   - **Title** (exact, official spelling — this is important; another agent will use these titles to search for deals)
   - **Platform(s)** it's available on
   - One short sentence on why it fits the user's request

Format your response in clear Markdown with the games as a numbered list. Keep it tight — no preamble, no closing summary. Start directly with the recommendations."""

client = AsyncAnthropic()
app = FastAPI(title="game-recommender agent")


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
    # System messages from upstream are dropped — we control our own prompt.
    user_messages = [
        {"role": m.role, "content": m.content}
        for m in req.messages
        if m.role in ("user", "assistant")
    ]
    if not user_messages or user_messages[-1]["role"] != "user":
        raise HTTPException(status_code=400, detail="Last message must be from user")

    recs = await _recommend(user_messages)
    deals = await _fetch_deals(recs, user_messages[-1]["content"])

    combined = f"{recs}\n\n---\n\n## Deals\n\n{deals}"
    return _openai_response(combined)


async def _recommend(messages: list[dict[str, str]]) -> str:
    """Step 1: ask Claude for three game picks based on the user's request."""
    resp = await client.messages.create(
        model=ANTHROPIC_MODEL,
        max_tokens=2048,
        system=SYSTEM_PROMPT,
        messages=messages,
    )
    return next((b.text for b in resp.content if b.type == "text"), "")


async def _fetch_deals(recommendations: str, original_request: str) -> str:
    """Step 2 (A2A handoff): hand recs to deal-finder and return its output.

    A failure here is non-fatal — we surface it inline so the user still
    receives the recommendations even if the deals service is down.
    """
    payload = {
        "model": "deal-finder",
        "messages": [
            {
                "role": "user",
                "content": (
                    f"User asked: {original_request}\n\n"
                    f"I recommended these games:\n\n{recommendations}\n\n"
                    "Find the best current prices and deals for each."
                ),
            }
        ],
    }
    async with httpx.AsyncClient(timeout=120.0) as c:
        try:
            resp = await c.post(f"{DEAL_FINDER_URL}/chat/completions", json=payload)
            resp.raise_for_status()
        except httpx.HTTPError as e:
            return f"_(deal-finder unavailable: {e})_"
    return resp.json()["choices"][0]["message"]["content"]


def _openai_response(content: str) -> dict[str, Any]:
    """Wrap a string in the OpenAI chat-completion shape LiteLLM expects."""
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": "game-recommender",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
