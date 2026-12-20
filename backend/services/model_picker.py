"""
Model picker — given a budget preference, finds working models without the
user pre-configuring anything.

This is llm-sidecar's picker (`llm_sidecar.picker`): it walks the budget's
candidates (local models, then OpenRouter's catalogue), pretests each with a
tiny call and hands back only models that answered just now. Agora used to
carry its own copy of this logic, with hard-coded model ids that went stale;
the sidecar keeps the candidate lists current.

Used by /api/chamber/auto-design when the user picks Auto + a budget knob.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session
from llm_sidecar import picker
from llm_sidecar.types import NoWorkingModel

from backend.services import settings_service
from engine.llm import OLLAMA_PREFIX, get_sidecar

logger = logging.getLogger("agora.model_picker")

BUDGETS = ("free", "cheap", "best")
TIERS = ("fast", "balanced", "powerful")


def _friendly(model_id: str, name: str) -> str:
    if model_id.startswith(OLLAMA_PREFIX):
        return f"{model_id[len(OLLAMA_PREFIX):]} (local)"
    return name or model_id


def pick_pool(db: Session, budget: str, max_attempts: int = 8, exclude: set | None = None) -> dict:
    """Up to 3 distinct verified models mapped to tiers.

    Returns:
      {ok: True, models: {fast, balanced, powerful}, model_names: {...},
       primary_model: str, primary_model_name: str, attempts: [...]}
    or {ok: False, error, attempts} on failure."""
    if budget not in BUDGETS:
        return {"ok": False, "error": f"Unknown budget: {budget}", "attempts": []}

    sc = get_sidecar(settings_service.get_api_key(db) or None)
    try:
        picks = picker.pick_pool(sc.config, budget, max_attempts=max_attempts, exclude=exclude)
    except NoWorkingModel as e:
        return {
            "ok": False,
            "error": (
                f"{e} Add an OpenRouter API key in Settings, run Ollama locally, "
                "or try a different budget."
            ),
            "attempts": list(getattr(e, "attempts", None) or []),
        }

    primary = picks["balanced"]
    attempts: list[dict] = []
    seen: set[str] = set()
    for p in picks.values():
        if p.model_id not in seen:
            seen.add(p.model_id)
            attempts += p.attempts
    return {
        "ok": True,
        "models": {t: picks[t].model_id for t in TIERS},
        "model_names": {t: _friendly(picks[t].model_id, picks[t].model_name) for t in TIERS},
        "primary_model": primary.model_id,
        "primary_model_name": _friendly(primary.model_id, primary.model_name),
        "attempts": attempts,
    }


def pretest(db: Session, model_id: str) -> tuple[bool, str | None]:
    """One tiny call through llm-sidecar proving a model answers right now."""
    sc = get_sidecar(settings_service.get_api_key(db) or None)
    return picker.pretest(model_id, sc.config)
