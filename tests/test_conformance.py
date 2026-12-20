"""Tests for the port rules, model routing helpers and debate rounds."""

import os
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import run  # noqa: E402
from engine.interface import _round_prompt  # noqa: E402
from engine.llm import needs_openrouter_key, resolve_model, route  # noqa: E402


def test_default_port_matches_registry(monkeypatch):
    # 3610 is Agora's row in the ports registry (my-specs/specs/ports.md).
    monkeypatch.delenv("AGORA_PORT", raising=False)
    import importlib
    assert importlib.reload(run).PORT == 3610


def test_port_in_use_detects_a_listener():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        assert run.port_in_use("127.0.0.1", port)
    assert not run.port_in_use("127.0.0.1", port)


def test_concrete_model_ids_pass_through_unchanged():
    for m in ("ollama/llama3.2:3b", "claude/sonnet", "openai/gpt-oss-20b:free"):
        assert resolve_model(m) == m


def test_which_models_need_an_openrouter_key():
    for keyless in ("auto", "fast", "Balanced", "", None, "ollama/x", "local/omlx/x",
                    "claude/opus", "claude-api/sonnet", "local", "local-alt", "local-code"):
        assert not needs_openrouter_key(keyless), keyless
    for keyed in ("z-ai/glm-4.5-air:free", "free", "cheap", "best"):
        assert needs_openrouter_key(keyed), keyed


def test_names_are_routed_as_jobs_budgets_tiers_or_ids():
    assert route("local-alt") == {"model": "local-alt"}
    assert route("Free") == {"budget": "free"}
    assert route("auto") == {"tier": "balanced"}
    assert route(None) == {"tier": "balanced"}
    assert route("powerful") == {"tier": "powerful"}
    assert route("claude/sonnet") == {"model": "claude/sonnet"}
    assert resolve_model("local") == "local"  # resolved by the sidecar at call time


def test_round_one_is_the_statement():
    c = {"id": "a", "name": "A"}
    assert _round_prompt("Is X true?", c, 1, 1, []) == "Is X true?"
    assert "round 1 of a 3-round debate" in _round_prompt("Is X true?", c, 1, 3, [])


def test_later_rounds_carry_the_previous_round():
    me, other = {"id": "a", "name": "A"}, {"id": "b", "name": "B"}
    prev = [
        {"councillor_id": "a", "councillor_name": "A", "response_text": "mine"},
        {"councillor_id": "b", "councillor_name": "B", "response_text": "theirs"},
    ]
    mid = _round_prompt("S", me, 2, 3, prev)
    assert "round 2 of 3" in mid and "A (you)" in mid and "theirs" in mid
    assert "Do not restate your opening" in mid
    assert "FINAL round" in _round_prompt("S", other, 3, 3, prev)
