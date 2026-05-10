"""
FastAPI gateway — the single public entrypoint for the chat UI.

The frontend POSTs `{messages: [...]}` here; this service translates that into
an OpenAI-style `/chat/completions` call against LiteLLM, asking specifically
for the `game-recommender` "model". LiteLLM then routes that call to the
game-recommender agent container (see litellm/litellm_config.yaml).

Keeping the frontend pointed at one stable URL means we can rearrange agents,
swap LiteLLM out, or change auth without touching the UI.
"""

import os
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

LITELLM_BASE_URL = os.environ.get("LITELLM_BASE_URL", "http://litellm:4000")
LITELLM_API_KEY = os.environ.get("LITELLM_API_KEY", "")

# The agent that kicks off the A2A chain. game-recommender produces game
# picks, then internally calls deal-finder before returning a combined reply.
ENTRY_AGENT = "game-recommender"

app = FastAPI(title="ai-chat-stack backend")

# Permissive CORS — fine for a local demo, tighten for any real deployment.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    messages: list[ChatMessage]


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/chat/completions")
async def chat_completions(req: ChatRequest) -> dict[str, Any]:
    # Build an OpenAI-compatible request and let LiteLLM route by model name.
    payload = {
        "model": ENTRY_AGENT,
        "messages": [m.model_dump() for m in req.messages],
    }
    headers = {"Authorization": f"Bearer {LITELLM_API_KEY}"} if LITELLM_API_KEY else {}

    async with httpx.AsyncClient(timeout=120.0) as client:
        try:
            resp = await client.post(
                f"{LITELLM_BASE_URL}/chat/completions",
                json=payload,
                headers=headers,
            )
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"LiteLLM unreachable: {e}")

    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=resp.text)

    # Flatten the OpenAI-shaped response into the simpler `{reply, raw}` shape
    # the frontend expects. `raw` is kept so the UI can show debug info.
    data = resp.json()
    reply = data["choices"][0]["message"]["content"]
    return {"reply": reply, "raw": data}
