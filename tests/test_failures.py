"""What happens when a model is blank, stuck, withdrawn or broken, and the
MCP tools that report it. No network: the model call is faked."""

import asyncio

import pytest

import engine.interface as interface
import engine.llm as llm
from backend.database import SessionLocal, init_db
from backend.services import chamber_service, council_service, settings_service
from engine.interface import AgoraEngine
from mcp_server import server

USAGE = {"prompt_tokens": 1, "completion_tokens": 9, "total_tokens": 10, "cost": 0.0}


async def fake_stream(self, model, system, user, max_tokens=0):
    """The model's name says how it behaves."""
    fake_stream.calls.append((model, user, max_tokens))
    if "stuck" in model:
        await asyncio.sleep(60)
    if "broken" in model:
        raise RuntimeError("server exploded")
    if "blank" not in model and "thinker" not in model:
        yield {"type": "token", "text": f"answer from {model}"}
    yield {"type": "finish", "reason": "length" if "thinker" in model else "stop"}
    yield {"type": "usage", "data": USAGE}


@pytest.fixture(autouse=True)
def fake_model(monkeypatch):
    fake_stream.calls = []
    monkeypatch.setattr(AgoraEngine, "_call_llm_stream", fake_stream)
    monkeypatch.setattr(interface, "MODEL_TIMEOUT", 1)


@pytest.fixture
def db():
    init_db()
    session = SessionLocal()
    yield session
    session.close()


def member(name, model):
    return {"id": name, "name": name, "role_description": "x", "model_override": model}


def deliberate(members, default="claude/ok", **options):
    return AgoraEngine().run_deliberation(
        "S", members, "C", default_models=default, bypass_pre_check=True, **options)


def data(events, kind):
    return [e.data for e in events if e.type == kind]


def test_blank_stuck_and_broken_members_are_reported_not_counted():
    events = deliberate([
        member("Good", "claude/ok"), member("Blank", "claude/blank"),
        member("Thinker", "claude/thinker"), member("Stuck", "claude/stuck"),
        member("Broken", "claude/broken"),
    ])
    verdict, = data(events, "verdict")
    assert verdict["councillor_count"] == 1 and verdict["council_size"] == 5
    why = {f["councillor"]: f["reason"] for f in verdict["failed"]}
    assert "blank answer" in why["Blank"]
    assert "limit on thinking" in why["Thinker"]
    assert "within 1 seconds" in why["Stuck"]
    assert "server exploded" in why["Broken"]
    assert verdict["model_summary"] == "ok (1)"
    assert verdict["total_tokens"] == 40  # blank answers are billed too

    _, asked, limit = fake_stream.calls[-1]
    answers, absent = asked.split("DID NOT ANSWER")
    assert "--- Good" in answers and "Blank" not in answers and "- Blank" in absent
    assert limit > interface.MAX_TOKENS >= 8000


def test_no_verdict_when_nobody_answers():
    events = deliberate([member("A", "claude/blank"), member("B", "claude/broken")], rounds=3)
    assert not data(events, "verdict")
    error, = data(events, "error")
    assert "No councillor answered" in error["message"] and len(error["failed"]) == 2
    assert len(data(events, "round_start")) == 1


def test_a_stuck_coordinator_times_out():
    events = deliberate([member("A", "claude/ok")], default="claude/stuck")
    assert "within 1 seconds" in data(events, "error")[0]["message"]
    assert events[-1].type == "complete"


def test_a_member_whose_model_cannot_be_picked_is_still_reported(monkeypatch):
    def pick(name, key=None):
        if name == "cheap":
            raise RuntimeError("no working model")
        return name
    monkeypatch.setattr(interface, "resolve_model", pick)
    verdict, = data(deliberate([member("A", "claude/ok"), member("B", "cheap")]), "verdict")
    assert [f["councillor"] for f in verdict["failed"]] == ["B"]


def test_local_models_get_longer():
    assert interface._time_limit("ollama/x") == interface.LOCAL_MODEL_TIMEOUT > 1
    assert interface._time_limit("local-alt") == interface.LOCAL_MODEL_TIMEOUT


def test_withdrawn_defaults_are_replaced_and_said_so(monkeypatch):
    class Listed:
        id = "a/alive:free"

    class FakeSidecar:
        config = None

        def model_for(self, tier, budget=None):
            return f"picked/{tier}-{budget}"

    monkeypatch.setattr(llm, "get_sidecar", lambda key=None: FakeSidecar())
    monkeypatch.setattr(llm.catalogue, "openrouter_models", lambda config: [Listed()])
    tiers = {"fast": "a/dead:free", "balanced": "a/alive:free", "powerful": "claude/opus"}
    out, notes = llm.replace_withdrawn(tiers)
    assert out == {**tiers, "fast": "picked/fast-free"}
    assert len(notes) == 1 and "a/dead:free" in notes[0]

    monkeypatch.setattr(llm.catalogue, "openrouter_models", lambda config: [])
    assert llm.replace_withdrawn(tiers) == (tiers, [])  # offline is not "withdrawn"


def make(name, *models):
    return server.create_council(name=name, description="d", councillors=[
        server.CouncillorCreate(name=f"M{i}", role_description="r", model_override=m)
        for i, m in enumerate(models)
    ])


def test_mcp_creates_and_runs_a_council_and_names_who_failed(db):
    settings_service._ensure_settings(db).default_model = "claude/ok"
    db.commit()
    made = make("Failure Council", "claude/ok", "claude/blank")
    assert made["councillors"] == ["M0", "M1"]
    result = asyncio.run(server.run_deliberation("S", council="failure council", bypass_pre_check=True))
    assert result["verdict"] == "answer from claude/ok"
    assert (result["council_size"], result["answered"]) == (2, 1)
    assert [f["councillor"] for f in result["failed"]] == ["M1"] and result["failed"][0]["reason"]

    # History remembers it as well.
    session = chamber_service.get_sessions(db, limit=1)[0]
    detail = chamber_service.get_session_detail(db, session["id"])
    assert [f["councillor"] for f in detail["failed"]] == ["M1"]
    assert len(detail["responses"]) == 1


def test_mcp_create_council_rejects_bad_input(db):
    assert "2 to 10" in make("Tiny", "claude/ok")["error"]
    assert "name" in make("x" * 61, None, None)["error"]
    assert "error" not in make("Taken", None, None)
    assert "already a council" in make("taken", None, None)["error"]


def test_an_ambiguous_name_is_asked_about_not_guessed(db):
    for council_id in ("dup-1", "dup-2"):  # as older versions could create
        db.add(council_service.CouncilRow(id=council_id, name="Twin Council", description="d"))
    db.commit()
    result = server.get_council_details("twin council")
    assert {m["id"] for m in result["matches"]} == {"dup-1", "dup-2"}
    assert server.get_council_details("dup-2")["id"] == "dup-2"


def test_new_councils_never_share_a_name(db):
    names = [council_service.create_council(db, {"name": "Same", "description": "d"})["name"] for _ in range(3)]
    assert names == ["Same", "Same (2)", "Same (3)"]
