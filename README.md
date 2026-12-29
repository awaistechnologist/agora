# 🏛️ Agora

> Many voices. Better decisions.

**Note:** This project is currently compatible with **macOS** and **Linux** environments. Windows support is not yet implemented.

Agora is a **neuro-symbolic council system** that leverages multiple LLM personas to deliberate on complex topics. It uses a structured debate format where specialized agents (Councillors) discuss a statement, critique each other, and reach a synthesized verdict.

## What is "Neuro-Symbolic"?
Agora combines the best of two worlds:
-   **Neuro (The Neural Networks / LLMs):** The raw intelligence and creativity of models like GPT-4, Claude, and DeepSeek.
-   **Symbolic (The Structured Logic):** Rigid code and specifications (`engine/`, `spec/`) that force the models to follow a strict debate procedure.

Result: **Structured, consistent reasoning** that outperforms unstructured chat.

---

## 🎨 User Interface

### The Chamber
Watch the debate unfold in real-time as agents take turns arguing, critiquing, and voting.
![The Chamber](docs/images/chamber.png)

### Council Management
Create custom councils with unique personas (e.g., "The Pessimist", "The Data Scientist").
![Councils](docs/images/councils.png)

### Dashboard
Track all deliberations, costs, and token usage at a glance.
![Dashboard](docs/images/dashboard.png)

---

## Features

-   **Multi-Agent Deliberation**: Different personas argue from unique perspectives.
-   **Multi-Round Debates**: Choose 1–5 rounds per run (up to 10 via API/MCP). From round 2, every councillor reads the previous round and rebuts, concedes or updates; the coordinator synthesises the whole debate.
-   **Claude Subscription Models**: Councillors can use `claude/sonnet`, `claude/opus` or `claude/haiku` through llm-sidecar's Claude provider, with no OpenRouter key needed.
-   **OpenRouter Integration**: Access hundreds of LLMs via a single API.
-   **Free and Local Models**: free OpenRouter models, local Ollama models, or a mix per councillor.
-   **Local Privacy**: Custom council configurations and chat history are stored locally in SQLite (`data/agora.db`).
-   **Web Search**: Equip your council with real-time web search — free local search (DuckDuckGo, or SearXNG when available) or OpenRouter's online models.
-   **Claim Verification**: Fact-check statements against live web evidence, with sources.
-   **Cost Tracking**: Monitor token usage and costs per session.
-   **Powered by [llm-sidecar](https://github.com/awaistechnologist/llm-sidecar)**: every model call, search and fact-check goes through llm-sidecar, installed automatically as a Python dependency (no daemon needed).

## Requirements

-   **macOS or Linux** (Windows isn't supported yet).
-   **Python 3.12+**. [uv](https://docs.astral.sh/uv/) is recommended: setup then installs the exact versions in `uv.lock`. Without uv it falls back to pip and `requirements.txt` (exported from the same lock).
-   **Node.js 20.19+** for building the frontend (`frontend/.nvmrc` says 22).
-   **At least one source of models**, any of:
    -   an [OpenRouter](https://openrouter.ai) API key (many models are free);
    -   [Ollama](https://ollama.com) with a model pulled, for fully local councils;
    -   the Claude subscription through llm-sidecar's `claude/` provider.

## Setup

```bash
git clone https://github.com/awaistechnologist/agora.git
cd agora
make setup        # or ./install.sh
make doctor       # checks what's installed and how to fix anything missing
```

`make setup` creates `./venv`, installs the Python dependencies (including [llm-sidecar](https://github.com/awaistechnologist/llm-sidecar)), and installs and builds the React frontend.

Your OpenRouter key, if you use one, goes in the **Settings** page or in `.env` (copy `.env.example`; every value is optional). If llm-sidecar already has a key on this machine, Agora uses it when it has none of its own.

> Upgrading? `git pull` then `make dev`: it re-installs the Python dependencies whenever `uv.lock` has changed.

## Run

```bash
make dev          # or ./start.sh
```

Then open **http://localhost:3610**. 3610 is Agora's default port; set `AGORA_PORT` in `.env` to change it. If the port is already taken, Agora says so and exits rather than stopping whatever holds it.

## Test

```bash
make test
```

## Data and licences

Nothing is downloaded at setup beyond the Python and npm packages. The default councils ship in `defaults/` (MIT, like the rest of the repo). Your councils, history and encrypted key stay in `data/` (gitignored). Statements you submit are sent to whichever model a councillor uses: your own machine for `ollama/` and `local/` models, OpenRouter or Anthropic otherwise.

## Models and llm-sidecar

Every model call, web search and claim check goes through llm-sidecar, used in-process as a library (`engine/llm.py`). Integrated against **llm-sidecar 0.16**. After upgrading it, check what changed with `whats_new(since="0.16.0")` and act on anything under `action_required`.

-   **Choosing models.** Settings has three slots: fast, balanced and powerful. Each takes an exact model id, or a job that llm-sidecar fills:
    -   `auto`: a model it has just verified is answering (local when there's no OpenRouter key);
    -   `local`, `local-alt`: a model on this Mac, and a different one for a second opinion. These never leave the Mac and are never swapped for another model;
    -   `free`, `cheap`, `best`: an OpenRouter model in that budget (cloud, needs a key).

    Councillors can also be pinned to a model, e.g. `claude/sonnet` or `ollama/llama3.2`.
-   **Auto-pick** uses llm-sidecar's picker to find three working models in the chosen budget.
-   **When a model fails.** A councillor that errors, returns a blank answer or runs out of time is shown as "No answer" with the reason, and is left out of the verdict, which says who was missing. If nobody answers there is no verdict. The limits are `AGORA_MAX_TOKENS`, `AGORA_MODEL_TIMEOUT` and `AGORA_LOCAL_MODEL_TIMEOUT` in `.env.example`.
-   **Withdrawn models.** If OpenRouter drops one of your three default models, Agora uses a replacement for that run and tells you. A model pinned to a councillor is never replaced.
-   **One exception:** `backend/services/model_service.py` reads OpenRouter's public model catalogue (names and prices) for the Settings model browser, and checks a pasted key. It makes no model calls.

## Project Structure

-   `backend/`: Python FastAPI server and business logic.
-   `frontend/`: React + Vite application.
-   `engine/`: Core deliberation engine (pure Python, framework-agnostic). `engine/llm.py` is the single bridge to llm-sidecar.
-   `mcp_server/`: Local MCP server — exposes councils as AI tools.
-   `spec/`: HOCON specifications for councils.
-   `data/`: Local SQLite database (gitignored).
-   `scripts/doctor.sh`: `make doctor`.

## 🔌 MCP Server (Claude Desktop / Cursor / Windsurf)

Agora can run as a **local MCP server**, letting any MCP-compatible AI app call your councils as tools — no browser required.

### Available tools

| Tool | Description |
|------|-------------|
| `list_councils` | List all active councils |
| `get_council_details` | Get councillors and metadata for a specific council |
| `create_council` | Create a new council with its councillors |
| `run_deliberation` | Submit a statement and receive the full verdict (optional `rounds` for a multi-round debate) |
| `verify_claims` | Fact-check claims against fresh web evidence |
| `search_web` | Free web search (news + web) |

### Setup

**1. Run the setup** (first time only):
```bash
make setup
```

Or skip steps 2–3: `make mcp` configures Claude Code, Claude Desktop, Cursor and others for you.

**2. Find your venv Python path:**
```bash
# macOS/Linux
pwd  # note the repo path, e.g. /Users/you/agora
```

**3. Add to your MCP client config:**

#### Claude Desktop (`~/Library/Application Support/Claude/claude_desktop_config.json`)
```json
{
  "mcpServers": {
    "agora": {
      "command": "/Users/you/agora/venv/bin/python",
      "args": ["/Users/you/agora/mcp_server/server.py"]
    }
  }
}
```

#### Cursor / Windsurf (`.cursor/mcp.json` or `.windsurf/mcp.json`)
```json
{
  "mcpServers": {
    "agora": {
      "command": "/Users/you/agora/venv/bin/python",
      "args": ["/Users/you/agora/mcp_server/server.py"]
    }
  }
}
```

**4. Restart your AI app.** The Agora tools will appear automatically.

> **Note:** Configure your OpenRouter API key via the Agora web UI (`make dev` → Settings), or run councils fully locally with Ollama. If you already have llm-sidecar configured on this machine, Agora uses its key when Agora has none of its own. The MCP server shares the same local database.

### Example prompt (Claude Desktop)
*"Use the agora tool to run my idea 'a local-first habit tracker with AI coaching' through the Idea Validator council."*

---

## Contributing

We welcome contributions! Please see `CONTRIBUTING.md` for details.

## License

MIT © 2026 Agora Contributors
