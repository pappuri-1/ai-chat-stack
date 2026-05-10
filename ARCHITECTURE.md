# Architecture

This document covers the *why* behind the layout in this repo: the role each service plays, the design tradeoffs, and how to extend the stack.

For a high-level diagram and the user-facing setup, see [`README.md`](./README.md).

## Service responsibilities

| Service              | Stack                | Talks to                                  | Purpose                                                                                |
| -------------------- | -------------------- | ----------------------------------------- | -------------------------------------------------------------------------------------- |
| **frontend**         | React + Vite, nginx  | backend                                   | Renders the chat UI. Knows nothing about LLMs or agents.                               |
| **backend**          | FastAPI              | LiteLLM                                   | Single public API. Authenticates / shapes requests. Hides everything below it.         |
| **litellm**          | LiteLLM proxy        | game-recommender, deal-finder             | Maps "model" names to internal agent containers using the OpenAI API surface.          |
| **game-recommender** | FastAPI + Anthropic  | Anthropic API, deal-finder (direct HTTP)  | Picks games for the user. Initiates the A2A handoff.                                   |
| **deal-finder**      | FastAPI + Anthropic  | Anthropic API                             | Produces pricing / sale guidance. Leaf node — does not call any other agent.           |

All services share one Docker network (`ai-chat-net`). Only the frontend, backend, and LiteLLM ports are mapped to the host; the agents are unreachable from outside the compose network, which is what we want.

## Why LiteLLM as a gateway

We could have had the backend call each agent directly over HTTP. We use LiteLLM because:

1. **Uniform model surface.** The backend always speaks one API (`/chat/completions`) and just changes the `model` field. The agents look like OpenAI-compatible models from the outside, so the backend doesn't care that they're FastAPI services running Claude under the hood.
2. **Cheap to swap or scale.** Replacing an agent (e.g. swapping deal-finder for one that hits a real pricing API) is one line of YAML — no backend code change. Same for adding a real third-party model alongside the custom agents.
3. **Free observability.** LiteLLM provides per-model logging, rate limiting, retry, and master-key auth with no extra code.
4. **Production smoothing.** When you eventually add a real OpenAI/Bedrock model into the mix, it slots into the same `model_list` with no other changes.

The trade-off is one extra hop and one more container to operate. For a chat app that's already crossing a network for the LLM call, that overhead is negligible.

## How A2A works in this project

A2A here means **agent-to-agent over HTTP**, with no shared state.

```
backend ──▶ LiteLLM ──▶ game-recommender ──▶ deal-finder
                              │  Anthropic         │  Anthropic
                              ▼                    ▼
                          (Claude)              (Claude)
```

Concretely:

1. The backend asks LiteLLM for the model `game-recommender`.
2. LiteLLM forwards that to the game-recommender container (`http://game-recommender:8000/chat/completions`).
3. game-recommender:
   - calls Claude to produce three game picks,
   - then opens its own `httpx.AsyncClient` and POSTs `http://ai-chat-deal-finder:8000/chat/completions` directly to deal-finder, passing along the user's original message + its picks,
   - waits for the deal-finder reply,
   - concatenates the two pieces of Markdown and returns one combined response.
4. That response bubbles back through LiteLLM → backend → frontend.

The second hop **does not go back through LiteLLM**. game-recommender talks to deal-finder peer-to-peer on the docker network. This keeps the call path short, avoids LiteLLM seeing internal traffic, and makes it obvious that the agents own their own routing decisions.

### Why this pattern

- **Isolation.** Each agent has its own container, its own dependencies, its own prompt, its own scaling profile. Failures stay local — if deal-finder dies, game-recommender returns its picks with a "deals unavailable" note instead of erroring.
- **Composable.** Any agent can call any other agent the same way. There's no special framework — just HTTP and an OpenAI-shaped JSON body.
- **Replaceable.** Each agent is a black box behind a stable URL contract. Rewriting deal-finder in Go, or pointing it at a real pricing API, requires no changes anywhere else.

### What we deliberately don't do

- **No shared database or cache.** State that needs to cross agents goes in the request body.
- **No agent goes back through LiteLLM to call another agent.** The chain is explicit and direct, which makes it easy to follow in logs.
- **No retries / circuit breakers between agents** in this demo. Add them when an agent's failure starts mattering.

## Adding a third agent

Worked example: add a `review-summarizer` agent that game-recommender calls *before* deal-finder, to enrich each pick with a one-sentence critic-consensus summary.

1. **Scaffold the new agent** under `agents/review-summarizer/` with the same three files the existing agents have:
   - `Dockerfile` (copy from `agents/deal-finder/Dockerfile`, no edits needed)
   - `requirements.txt` (copy from `agents/deal-finder/requirements.txt` — pin `httpx==0.27.2` if it'll use httpx)
   - `main.py` exposing `POST /chat/completions` with the OpenAI shape. The simplest path is to copy `agents/deal-finder/main.py` and replace `SYSTEM_PROMPT` with one tailored to your task.

2. **Register the container** in `docker-compose.yml`:

   ```yaml
   review-summarizer:
     build: ./agents/review-summarizer
     container_name: ai-chat-review-summarizer
     ports:
       - "8003:8000"          # pick the next free host port
     environment:
       ANTHROPIC_API_KEY: ${ANTHROPIC_API_KEY}
       ANTHROPIC_MODEL: ${ANTHROPIC_MODEL:-claude-opus-4-7}
     networks:
       - ai-chat-net
   ```

   Add it to LiteLLM's `depends_on:` list too, alongside the existing agents.

3. **Expose it through LiteLLM** by appending an entry to `litellm/litellm_config.yaml`:

   ```yaml
     - model_name: review-summarizer
       litellm_params:
         model: openai/review-summarizer
         api_base: http://review-summarizer:8000
         api_key: dummy
   ```

4. **Wire it into the chain.** In `agents/game-recommender/main.py`:
   - add `REVIEW_SUMMARIZER_URL` next to `DEAL_FINDER_URL`,
   - inject the URL via `docker-compose.yml`'s `environment:` block (use the container name, e.g. `http://ai-chat-review-summarizer:8000`),
   - add a helper like `_fetch_summaries(...)` that mirrors `_fetch_deals` and POSTs to `{REVIEW_SUMMARIZER_URL}/chat/completions`,
   - call it between `_recommend(...)` and `_fetch_deals(...)`, and fold its output into the final reply.

5. **Rebuild and restart:** `make build && make start`. No backend or frontend changes required — the new agent is reachable internally and (if you ever need it) standalone via `model: "review-summarizer"` through the existing backend.

Two extension shapes worth noting:

- **Linear chain** (the worked example above): `recommender → summarizer → deal-finder`. Each agent calls the next.
- **Fan-out + merge**: `recommender` calls `summarizer` and `deal-finder` in parallel (`asyncio.gather`), then merges both replies. Use this when the second-hop agents don't depend on each other — it cuts wall time roughly in half.

Either way the underlying pattern is the same: HTTP, OpenAI-shaped JSON, no shared state.
