"""
Agora MCP Server

Exposes Agora's council deliberation system as a local MCP server.
Uses stdio transport — compatible with Claude Desktop, Cursor, Windsurf, etc.

Tools:
  - list_councils         — list all active councils
  - get_council_details   — details + councillors for a given council
  - create_council        — add a new council
  - run_deliberation      — submit a statement, get a full verdict

Usage (Claude Desktop config):
  {
    "mcpServers": {
      "agora": {
        "command": "/path/to/agora/venv/bin/python",
        "args": ["/path/to/agora/mcp_server/server.py"]
      }
    }
  }
"""

import sys
import os
import logging
from typing import Literal

# ── path setup ────────────────────────────────────────────────────────────────
# Ensure the repo root is on sys.path so backend/engine imports work
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from dotenv import load_dotenv
from pydantic import ValidationError
load_dotenv(os.path.join(_REPO_ROOT, ".env"))

# ── silence noisy logs so they don't pollute stdio ────────────────────────────
logging.basicConfig(level=logging.WARNING)
logging.getLogger("agora").setLevel(logging.WARNING)
logging.getLogger("sqlalchemy").setLevel(logging.WARNING)

# ── imports ───────────────────────────────────────────────────────────────────
# SDK 2.0 renamed FastMCP to MCPServer; decorator and run() APIs are unchanged.
try:
    from mcp.server import MCPServer as _Server
except ImportError:  # mcp < 2.0
    from mcp.server.fastmcp import FastMCP as _Server
from backend.database import SessionLocal, init_db
from backend.models.council import CouncilCreate, CouncillorCreate
from backend.services import council_service, chamber_service

# Claude may start this before the web app has ever run on a new version.
init_db()

mcp = _Server(
    name="agora",
    instructions=(
        "Agora is a multi-perspective AI council system. "
        "Use list_councils to see available councils, then run_deliberation to "
        "get structured multi-perspective analysis of any statement, idea, or question. "
        "Each council has specialist councillors that debate the topic, followed by a coordinator verdict. "
        "If none fits, create_council adds one."
    ),
)


# ── helpers ───────────────────────────────────────────────────────────────────

def _get_db():
    """Return a database session. Caller must close it."""
    return SessionLocal()


def _find_council(db, council_id_or_name: str):
    """(council, None), or (None, error dict) if none or several match."""
    found = council_service.find_councils(db, council_id_or_name)
    if len(found) == 1:
        return found[0], None
    if not found:
        return None, {"error": f"No active council found matching '{council_id_or_name}'. Use list_councils to see available councils."}
    return None, {
        "error": f"'{council_id_or_name}' matches {len(found)} councils. Call again with the id of the one you want.",
        "matches": [{"id": c.id, "name": c.name, "description": c.description} for c in found],
    }


# ── tools ─────────────────────────────────────────────────────────────────────

@mcp.tool()
def list_councils() -> list[dict]:
    """
    List all active Agora councils.

    Returns a list of councils with their id, name, description, and councillor count.
    Use the council id or name with run_deliberation or get_council_details.
    """
    db = _get_db()
    try:
        councils = council_service.list_councils(db)
        return [
            {
                "id": c["id"],
                "name": c["name"],
                "description": c["description"],
                "councillor_count": c.get("councillor_count", 0),
                "web_search_enabled": c.get("web_search_enabled", False),
            }
            for c in councils
            if c.get("is_active", True)
        ]
    finally:
        db.close()


@mcp.tool()
def get_council_details(council: str) -> dict:
    """
    Get full details for a specific council, including all councillors.

    Args:
        council: The council id (e.g. "default-idea-validator") or name (e.g. "Idea Validator").

    Returns a dict with council metadata and a list of councillors (name, role, expertise, perspective).
    """
    db = _get_db()
    try:
        row, problem = _find_council(db, council)
        if problem:
            return problem
        data = council_service.get_council(db, row.id)
        if not data:
            return {"error": "Council not found."}
        return {
            "id": data["id"],
            "name": data["name"],
            "description": data["description"],
            "web_search_enabled": data.get("web_search_enabled", False),
            "pre_check_enabled": data.get("pre_check_enabled", True),
            "councillors": [
                {
                    "name": c["name"],
                    "expertise_area": c.get("expertise_area", ""),
                    "perspective": c.get("perspective", "neutral"),
                    "role_description": c.get("role_description", ""),
                    "model_override": c.get("model_override"),
                }
                for c in data.get("councillors", [])
            ],
        }
    finally:
        db.close()


@mcp.tool()
def create_council(
    name: str,
    description: str,
    councillors: list[CouncillorCreate],
    coordinator_instructions: str = "",
    coordinator_model_tier: Literal["fast", "balanced", "powerful"] = "balanced",
    web_search_enabled: bool = False,
) -> dict:
    """
    Create a new council and save it in Agora. Check list_councils first: an
    existing council may already fit.

    Args:
        name:         Up to 60 characters. Must not already be in use.
        description:  What the council is for, up to 300 characters.
        councillors:  2 to 10 members, each with:
            name              e.g. "The Sceptic"; unique within the council
            role_description  one line on what they contribute
            expertise_area    optional, e.g. "Risk Assessment"
            perspective       "supportive", "neutral" (default), "critical"
                              or "contrarian"
            instructions      optional full system prompt. Give one for a
                              distinctive voice, and say how long answers
                              should be; without it a short one is built from
                              the fields above
            model_tier        optional: "fast", "balanced" (default) or
                              "powerful", the user's default models
            model_override    optional exact model, e.g. "claude/sonnet" or
                              "ollama/llama3.2:3b". Only if the user chose it
        coordinator_instructions: Optional prompt for whoever writes the
                      verdict. Ask it to end with "CONFIDENCE: Low/Medium/High".
        coordinator_model_tier:   Which default model writes the verdict.
        web_search_enabled:       Give every member web search results on the
                      statement. For topics that depend on current facts.

    Returns the new council's id, to use with run_deliberation.
    """
    if not 2 <= len(councillors) <= 10:
        return {"error": "A council needs 2 to 10 councillors."}
    names = [c.name.strip().lower() for c in councillors]
    if len(set(names)) != len(names):
        return {"error": "Two councillors have the same name. Give each its own."}
    for c in councillors:
        if c.perspective not in ("supportive", "neutral", "critical", "contrarian"):
            return {"error": f"{c.name}: perspective must be supportive, neutral, critical or contrarian."}
        if c.model_tier not in (None, "fast", "balanced", "powerful"):
            return {"error": f"{c.name}: model_tier must be fast, balanced or powerful."}
    try:
        data = CouncilCreate(
            name=name.strip(), description=description.strip(), councillors=councillors,
            coordinator_instructions=coordinator_instructions or None,
            coordinator_model_tier=coordinator_model_tier,
            web_search_enabled=web_search_enabled,
            web_search_provider="local",  # works with every model, not only OpenRouter's
        )
    except ValidationError as e:
        return {"error": "; ".join(f"{err['loc'][0]}: {err['msg']}" for err in e.errors())}
    if not data.name or not data.description:
        return {"error": "Give the council a name and a description."}

    db = _get_db()
    try:
        same = [c for c in council_service.list_councils(db) if c["name"].strip().lower() == data.name.lower()]
        if same:
            return {"error": f"There is already a council called '{same[0]['name']}' (id {same[0]['id']}). Use it, or choose another name."}
        made = council_service.create_council(db, data.model_dump())
        return {
            "id": made["id"],
            "name": made["name"],
            "councillors": [c["name"] for c in made["councillors"]],
        }
    except Exception as e:
        return {"error": f"Could not create the council: {e}"}
    finally:
        db.close()


@mcp.tool()
async def run_deliberation(
    statement: str,
    council: str = "default-general",
    bypass_pre_check: bool = False,
    rounds: int = 1,
) -> dict:
    """
    Submit a statement to an Agora council for multi-perspective deliberation.

    The council's AI councillors each analyse the statement from their specialist
    perspective, then a coordinator synthesises a verdict.

    Args:
        statement:        The question, idea, decision, or topic to deliberate on.
                          Be as specific as possible for better results.
        council:          Council id or name. Defaults to the General Council.
                          Use list_councils to see all options.
        bypass_pre_check: Skip the pre-check that asks clarifying questions.
                          Set to True if you've already provided full context.
        rounds:           Debate rounds, 1-10 (default 1). With more than one,
                          every councillor reads the previous round and rebuts
                          or updates before the coordinator synthesises. Each
                          extra round costs another call per councillor.

    Returns a dict with:
      - verdict:      The coordinator's final synthesis
      - confidence:   Low / Medium / High
      - responses:    List of individual councillor responses
      - council_size, answered: how many councillors there are, and how many
                      answered at least once
      - failed:       Who did not answer, in which round, on which model and
                      why. Tell the user if this isn't empty: the verdict was
                      reached without those answers.
      - warnings:     Anything else the user should know, e.g. a default model
                      that was withdrawn and replaced for this run
      - total_cost_usd, total_tokens
      - error (if something went wrong)
    """
    db = _get_db()
    try:
        # Resolve council
        row, problem = _find_council(db, council)
        if problem:
            return problem

        # Councillors run in parallel. The service reports a missing
        # OpenRouter key itself, and only when a model actually needs one
        # (ollama/ and claude/ models don't).
        rounds = max(1, min(int(rounds or 1), 10))
        events = [
            ev async for ev in chamber_service.submit_statement_streaming(
                db, row.id, statement,
                bypass_pre_check=bypass_pre_check, rounds=rounds,
            )
            if not ev.get("type", "").endswith("_token")
        ]

        # Parse events into a clean response
        verdict_text = None
        confidence = "medium"
        responses = []
        total_cost = 0.0
        total_tokens = 0
        pre_check = None
        errors = []
        failed = []
        warnings = []

        for ev in events:
            t = ev.get("type")
            d = ev.get("data", {})

            if t == "councillor_response" and not d.get("error"):
                responses.append({
                    "councillor": d.get("councillor_name", ""),
                    "role": d.get("councillor_role", ""),
                    "response": d.get("response_text", ""),
                    "stance": d.get("stance", "neutral"),
                    "model": d.get("model_used", ""),
                    "cost_usd": d.get("cost_usd", 0),
                    "round": d.get("round", 1),
                })
            elif t == "councillor_response":
                failed.append({
                    "councillor": d.get("councillor_name", ""),
                    "model": d.get("model_used", ""),
                    "round": d.get("round", 1),
                    "reason": d.get("error_reason", ""),
                })
            elif t == "notice":
                warnings.append(d.get("message", ""))
            elif t == "verdict":
                verdict_text = d.get("verdict_text", "")
                confidence = d.get("confidence", "medium")
                total_cost = d.get("total_cost_usd", 0)
                total_tokens = d.get("total_tokens", 0)
            elif t == "complete":
                total_cost = d.get("total_cost_usd", total_cost)
                total_tokens = d.get("total_tokens", total_tokens)
            elif t == "pre_check":
                pre_check = {
                    "needs_clarification": True,
                    "understood": d.get("understood", ""),
                    "questions": d.get("questions", []),
                    "tip": (
                        "Your statement needs more context. Re-run with additional details, "
                        "or set bypass_pre_check=True to proceed anyway."
                    ),
                }
            elif t == "error":
                errors.append(d.get("message", "Unknown error"))

        # Return pre-check result early if triggered
        if pre_check:
            return pre_check

        if errors and not verdict_text:
            # Whatever was said before it went wrong is still worth having.
            return {
                "error": " | ".join(errors),
                "failed": failed,
                "warnings": warnings,
                "responses": responses,
            }

        return {
            "council": row.name,
            "statement": statement,
            "verdict": verdict_text or "(no verdict generated)",
            "confidence": confidence,
            "council_size": len(row.councillors),
            "answered": len({r["councillor"] for r in responses}),
            "failed": failed,
            "warnings": warnings + errors,
            "rounds": rounds,
            "responses": responses,
            "total_cost_usd": round(total_cost, 6),
            "total_tokens": total_tokens,
        }

    except Exception as e:
        return {"error": f"Deliberation failed: {str(e)}"}
    finally:
        db.close()


@mcp.tool()
def verify_claims(claims: list[str], model: str = "") -> dict:
    """
    Fact-check factual claims against fresh web evidence (free web search via llm-sidecar).

    Each claim gets its own targeted search; a judge model then grades every claim
    strictly against the evidence found. Much lighter than run_deliberation — use
    this for "is this true?" checks, and a council for contested/nuanced questions.

    Args:
        claims: Plain-language factual statements to verify (max 40). Make each
                claim self-contained, e.g. "The Great Wall of China is visible
                from space with the naked eye".
        model:  Optional judge model override (e.g. "ollama/qwen2.5:32b" for
                fully-local). Defaults to the "fast" tier model from settings,
                falling back to a local Ollama model when no API key is set.

    Returns {"model": ..., "results": [{claim, verdict, note, sources}]}
    where verdict is "supported" | "contradicted" | "unverified".
    """
    from backend.services import verify_service

    db = _get_db()
    try:
        return verify_service.verify_claims(db, claims, model or None)
    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:
        return {"error": f"Verification failed: {e}"}
    finally:
        db.close()


@mcp.tool()
def search_web(query: str, max_results: int = 5) -> dict:
    """
    Free web search (news + web, no API key) via llm-sidecar — DuckDuckGo, or
    a local SearXNG when available. The same search Agora councils use.
    Returns formatted markdown results with links.
    """
    from engine.search import search_web as _search

    try:
        return {"query": query, "results": _search(query, max_results=max_results)}
    except Exception as e:
        return {"error": f"Search failed: {e}"}


# ── entrypoint ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    mcp.run(transport="stdio")
