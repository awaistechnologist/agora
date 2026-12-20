"""
The one place Agora reaches llm-sidecar.

Agora used to carry its own OpenRouter/Ollama client, DuckDuckGo search and
claim-verification judge. llm-sidecar does all three (plus SearXNG, page
reading, caching, a usage ledger and the claude/ providers), so the engine
now routes through it as a library — in-process, no daemon required.

Agora still owns its settings: the OpenRouter key saved in Agora's Settings
page and its OLLAMA_HOST win over anything in ~/.config/llm-sidecar. When
Agora has no key of its own, a key already configured for llm-sidecar on
this machine is used instead.
"""

from __future__ import annotations

import os
import threading

from llm_sidecar import Sidecar

OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_PREFIX = "ollama/"

_lock = threading.Lock()
_instances: dict[str, Sidecar] = {}


def get_sidecar(api_key: str | None = None) -> Sidecar:
    """A Sidecar configured for Agora, one per OpenRouter key.

    Cached because a Sidecar remembers which auto-picked models failed in this
    process; rebuilding it per call would forget that."""
    key = api_key or ""
    with _lock:
        sc = _instances.get(key)
        if sc is None:
            sc = Sidecar(
                openrouter_api_key=api_key or None,
                ollama_host=OLLAMA_HOST,
                referer="https://github.com/awaistechnologist/agora",
                app_title="Agora",
                caller="agora",  # names Agora's calls in llm-sidecar's usage log
            )
            _instances[key] = sc
        return sc


# Names that ask llm-sidecar for a job rather than a model (llm-sidecar 0.16+):
#   local, local-alt, local-code  always a model on this Mac; never swapped for
#                                 another one. local-alt is a different model
#                                 from local: a second opinion.
#   free, cheap, best             an OpenRouter model in that budget. Cloud, so
#                                 only when the user chose it.
#   auto, fast, balanced, powerful  a tier, picked by llm-sidecar as before
#                                 ("auto" is balanced).
LOCAL_JOBS = ("local", "local-alt", "local-code")
BUDGETS = ("free", "cheap", "best")
TIER_ALIASES = {"auto": "balanced", "fast": "fast", "balanced": "balanced", "powerful": "powerful"}


def _name(model: str | None) -> str:
    return (model or "").strip().lower()


def route(model: str | None) -> dict:
    """The keyword arguments that ask llm-sidecar's complete/stream for this
    name: a local job or an exact id as `model`, a budget as `budget`, a tier
    as `tier`. Asking by tier or budget (rather than a resolved id) lets the
    sidecar rotate out a model that fails."""
    m = _name(model)
    if m in LOCAL_JOBS:
        return {"model": m}
    if m in BUDGETS:
        return {"budget": m}
    if m in TIER_ALIASES or m == "":
        return {"tier": TIER_ALIASES.get(m, "balanced")}
    return {"model": model}


def resolve_model(model: str | None, api_key: str | None = None) -> str:
    """A model id to call: tiers and budgets are picked by llm-sidecar now, so
    stored results record the model that answered. Local jobs and exact ids
    are returned unchanged (the sidecar resolves a local job at call time)."""
    m = _name(model)
    if m in BUDGETS:
        return get_sidecar(api_key).model_for(budget=m)
    if m in TIER_ALIASES or m == "":
        return get_sidecar(api_key).model_for(TIER_ALIASES.get(m, "balanced"))
    return model


def needs_openrouter_key(model: str | None) -> bool:
    """Whether running this model requires an OpenRouter key. Local models and
    jobs, the Claude providers and tiers (the sidecar picks a local model when
    there is no key) do not; budgets and OpenRouter ids do."""
    m = _name(model)
    if m in BUDGETS:
        return True
    if m in TIER_ALIASES or m in LOCAL_JOBS or m == "":
        return False
    return not m.startswith(("ollama/", "local/", "claude/", "claude-api/"))
