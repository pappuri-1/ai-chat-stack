# ai-game-recommender

A multi-service AI chat application demonstrating an **A2A (agent-to-agent) workflow**: one agent recommends games based on the user's mood and preferences, then hands its output to a second agent that finds the best prices and deals. Both agents run as isolated containers and communicate over HTTP.

## What this stack does

You type something like *"I want a co-op horror game on PC"* into the chat UI. Behind the scenes:

1. The **game-recommender** agent uses Claude to interpret your request and pick three specific games.
2. It then forwards those recommendations to the **deal-finder** agent over an HTTP call.
3. The deal-finder agent looks at each recommended game and produces typical pricing, sale patterns, and a buy/wait recommendation.
4. The combined response (recommendations + deals) flows back to your browser as one message.

The agents never share memory or volumes — everything between them is HTTP. That's the A2A pattern this project exists to demonstrate.

## Architecture

```
                                ┌──────────────────────┐
                                │   User's browser     │
                                │   localhost:3000     │
                                └──────────┬───────────┘
                                           │  HTTP (REST)
                                           ▼
                                ┌──────────────────────┐
                                │  Frontend (React)    │
                                │  Container: nginx    │
                                └──────────┬───────────┘
                                           │  POST /chat/completions
                                           ▼
                                ┌──────────────────────┐
                                │  FastAPI Backend     │
                                │  Port 8000           │
                                │  (single entrypoint) │
                                └──────────┬───────────┘
                                           │  OpenAI-compatible call
                                           │  model: "game-recommender"
                                           ▼
                                ┌──────────────────────┐
                                │   LiteLLM Proxy      │
                                │   Port 4000          │
                                │   (model router)     │
                                └──────────┬───────────┘
                                           │  routes by model name
                                           ▼
                                ┌──────────────────────┐
                                │  Game Recommender    │           ┌──────────────────┐
                                │  Agent · Port 8001   │──────────▶│  Anthropic API   │
                                │  (FastAPI + Claude)  │  Claude   │  api.anthropic   │
                                └──────────┬───────────┘  call     └──────────────────┘
                                           │
                                           │  A2A: HTTP POST
                                           │  /chat/completions
                                           ▼
                                ┌──────────────────────┐
                                │   Deal Finder        │           ┌──────────────────┐
                                │   Agent · Port 8002  │──────────▶│  Anthropic API   │
                                │   (FastAPI + Claude) │  Claude   │  api.anthropic   │
                                └──────────────────────┘  call     └──────────────────┘
```

All five containers share a single Docker network (`ai-chat-net`). The frontend is the only service exposed to the user; everything else communicates internally.

| Service            | Internal port | Host port | Role                                                       |
| ------------------ | ------------- | --------- | ---------------------------------------------------------- |
| `frontend`         | 80            | 3000      | React chat UI                                              |
| `backend`          | 8000          | 8000      | FastAPI gateway; only entrypoint the frontend talks to     |
| `litellm`          | 4000          | 4000      | LiteLLM proxy; routes named "models" to agent containers   |
| `game-recommender` | 8000          | 8001      | Agent 1: recommends games, then calls deal-finder via HTTP |
| `deal-finder`      | 8000          | 8002      | Agent 2: finds best prices/deals for recommended games     |

## Prerequisites

- **Docker** + **Docker Compose** (Docker Desktop on macOS/Windows, or Docker Engine + the compose plugin on Linux)
- **Make** (preinstalled on macOS/Linux; on Windows use Git Bash, WSL, or `choco install make`)
- An **Anthropic API key** — get one at <https://console.anthropic.com/>

## Setup

```bash
# 1. Clone the repo
git clone <your-fork-url> ai-chat-stack
cd ai-chat-stack

# 2. Create your local env file from the template
cp .env.example .env
# then open .env and paste your real ANTHROPIC_API_KEY

# 3. Build all images
make build

# 4. Start the stack (detached)
make start

# 5. Open the chat UI
#    http://localhost:3000
```

When you're done: `make stop` to stop containers, `make kill` to remove them and any volumes.

## How to use it

Open <http://localhost:3000> and try prompts like:

- `I want a co-op horror game on PC`
- `Recommend a relaxing single-player game I can play on Switch in short sessions`
- `Something like Hades but I've already played Hades 1 and 2`
- `A 4-player party game for non-gamers visiting this weekend`
- `A deep RPG I can sink 100+ hours into on PS5`

Each response will contain a recommendation block (3 games) followed by a `## Deals` block with pricing guidance for each.

## Makefile commands

| Target         | What it does                                                  |
| -------------- | ------------------------------------------------------------- |
| `make build`   | Build all service images                                      |
| `make start`   | Start the stack in detached mode                              |
| `make stop`    | Stop containers (preserves state, lets you `make start` again) |
| `make kill`    | Stop and remove containers + volumes (full reset)             |
| `make logs`    | Tail logs from all services                                   |
| `make restart` | Restart all services                                          |

## How the two agents communicate (A2A)

Each agent is a self-contained FastAPI service exposing an OpenAI-compatible `POST /chat/completions` endpoint. They don't share filesystems, databases, or in-process state — only HTTP.

The flow:

1. The backend asks LiteLLM for completion from the model named `game-recommender`.
2. LiteLLM forwards that request to the **game-recommender** container.
3. game-recommender produces its recommendation, then opens its own HTTP client and calls `http://ai-chat-deal-finder:8000/chat/completions` directly (it does not go back through LiteLLM).
4. deal-finder responds with deal info; game-recommender concatenates both pieces into a single response and returns it up the chain.

This direct HTTP call is the A2A handoff. Either agent could be replaced, scaled, or moved to a different host without the other knowing — the contract between them is just the HTTP API.

See [`ARCHITECTURE.md`](./ARCHITECTURE.md) for design rationale and how to add a third agent.

## Project layout

```
ai-chat-stack/
├── docker-compose.yml          # Orchestrates all 5 services + shared network
├── Makefile                    # Convenience wrappers around docker compose
├── .env.example                # Template for required environment variables
├── ARCHITECTURE.md             # Design rationale and extension guide
├── frontend/                   # React + Vite chat UI (served by nginx)
├── backend/                    # FastAPI gateway — single public entrypoint
├── litellm/                    # LiteLLM proxy config (model → container map)
└── agents/
    ├── game-recommender/       # Agent 1: extracts intent, picks games
    └── deal-finder/            # Agent 2: pricing and deal guidance
```
