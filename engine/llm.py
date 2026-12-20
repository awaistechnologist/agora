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
            )
            _instances[key] = sc
        return sc


# Names that ask llm-sidecar to choose, rather than naming a model. "auto" is
# the balanced tier. They are resolved to a verified model id before a call,
# so stored results still record the model that actually answered.
TIER_ALIASES = {"auto": "balanced", "fast": "fast", "balanced": "balanced", "powerful": "powerful"}


def resolve_model(model: str | None, api_key: str | None = None) -> str:
    """A concrete model id: tier aliases ("auto", "fast", ...) are picked by
    llm-sidecar; anything else is returned unchanged."""
    tier = TIER_ALIASES.get((model or "auto").strip().lower())
    if tier is None:
        return model
    return get_sidecar(api_key).model_for(tier)


def needs_openrouter_key(model: str | None) -> bool:
    """Whether running this model requires an OpenRouter key. Local models,
    the Claude providers and tier aliases (the sidecar picks a local model
    when there is no key) do not."""
    m = (model or "").strip().lower()
    if m in TIER_ALIASES or m == "":
        return False
    return not m.startswith(("ollama/", "local/", "claude/", "claude-api/"))
