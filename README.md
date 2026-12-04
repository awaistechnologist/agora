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
-   **Free Model Support**: Works seamlessly with free models like **DeepSeek V3 (Free)** via OpenRouter.
-   **Local Privacy**: Custom council configurations and chat history are stored locally in SQLite (`data/agora.db`).
-   **Web Search**: Equip your council with real-time web search — free local search (DuckDuckGo, or SearXNG when available) or OpenRouter's online models.
-   **Claim Verification**: Fact-check statements against live web evidence, with sources.
-   **Cost Tracking**: Monitor token usage and costs per session.
-   **Powered by [llm-sidecar](https://github.com/awaistechnologist/llm-sidecar)**: every model call, search and fact-check goes through llm-sidecar, installed automatically as a Python dependency (no daemon needed).

## Getting Started

### Prerequisites

-   **Python 3.10+**
-   **Node.js 18+** (for building the frontend)
-   **OpenRouter API Key**: Get one at [openrouter.ai](https://openrouter.ai). (Many models are free!).

### Installation

1.  **Clone the repository**:
    ```bash
    git clone https://github.com/yourusername/agora.git
    cd agora
    ```

2.  **Run the installer**:
    ```bash
    ./install.sh
    ```
    This sets up a Python virtual environment, installs dependencies (including [llm-sidecar](https://github.com/awaistechnologist/llm-sidecar)), and builds the React frontend.

    > Upgrading from an earlier version? `git pull` then `./start.sh` — it installs any new dependencies automatically.

3.  **Configure Environment**:
    Create a `.env` file in the root directory:
    ```bash
    echo "OPENROUTER_API_KEY=sk-or-v1-..." > .env
    ```

### Usage

Start the application:

```bash
./start.sh
```

Visit **http://localhost:8080** in your browser.

## Project Structure

-   `backend/`: Python FastAPI server and business logic.
-   `frontend/`: React + Vite application.
-   `engine/`: Core deliberation engine (pure Python, framework-agnostic). `engine/llm.py` is the single bridge to llm-sidecar.
-   `mcp_server/`: Local MCP server — exposes councils as AI tools.
-   `spec/`: HOCON specifications for councils.
-   `data/`: Local SQLite database (gitignored).

## 🔌 MCP Server (Claude Desktop / Cursor / Windsurf)

Agora can run as a **local MCP server**, letting any MCP-compatible AI app call your councils as tools — no browser required.

### Available tools

| Tool | Description |
|------|-------------|
| `list_councils` | List all active councils |
| `get_council_details` | Get councillors and metadata for a specific council |
| `run_deliberation` | Submit a statement and receive the full verdict (optional `rounds` for a multi-round debate) |
| `verify_claims` | Fact-check claims against fresh web evidence |
| `search_web` | Free web search (news + web) |

### Setup

**1. Run the installer** (first time only — installs the `mcp` dependency):
```bash
./install.sh
```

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

> **Note:** Configure your OpenRouter API key via the Agora web UI (`./start.sh` → Settings), or run councils fully locally with Ollama. If you already have llm-sidecar configured on this machine, Agora uses its key when Agora has none of its own. The MCP server shares the same local database.

### Example prompt (Claude Desktop)
*"Use the agora tool to run my idea 'a local-first habit tracker with AI coaching' through the Idea Validator council."*

---

## Contributing

We welcome contributions! Please see `CONTRIBUTING.md` for details.

## License

MIT © 2026 Agora Contributors
