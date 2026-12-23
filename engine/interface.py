"""
Agora Engine — Core Interface

The engine calls a model for each councillor and then for the coordinator
synthesis. Every model call goes through llm-sidecar (see engine/llm.py), which
routes `ollama/*` locally and everything else to OpenRouter, with retries,
cost tracking and a shared usage ledger.
"""

import os
import json
import asyncio
import logging
from datetime import datetime
from dataclasses import asdict, dataclass, field
from typing import AsyncGenerator

logger = logging.getLogger("agora.engine")

# Re-exported: backend services import these from here.
from engine.llm import (  # noqa: E402,F401
    OLLAMA_HOST, OLLAMA_PREFIX, TIER_ALIASES, get_sidecar, needs_openrouter_key, is_local, resolve_model, route,
)


@dataclass
class UsageData:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost: float = 0.0


def _usage(u) -> "UsageData":
    """llm_sidecar.Usage -> Agora's UsageData."""
    if u is None:
        return UsageData()
    return UsageData(
        prompt_tokens=u.prompt_tokens or 0,
        completion_tokens=u.completion_tokens or 0,
        total_tokens=u.total_tokens or 0,
        cost=u.cost_usd or 0.0,
    )


MAX_ROUNDS = 10


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, "") or default)
    except ValueError:
        logger.warning(f"{name} is not a whole number; using {default}")
        return default
    return value if value > 0 else default


# The cap on one answer, thinking included. Prompts ask for 150-250 words, so
# this only has to be big enough that a thinking model can think AND answer:
# at 1,000 many spent it all on thinking and returned nothing.
MAX_TOKENS = _env_int("AGORA_MAX_TOKENS", 8000)
VERDICT_MAX_TOKENS = MAX_TOKENS + 4000

# The most one answer may take, in seconds, retries included. Local models
# get longer because a council's calls queue for the same machine.
MODEL_TIMEOUT = _env_int("AGORA_MODEL_TIMEOUT", 300)
LOCAL_MODEL_TIMEOUT = _env_int("AGORA_LOCAL_MODEL_TIMEOUT", 900)


def _time_limit(model: str) -> int:
    return LOCAL_MODEL_TIMEOUT if is_local(model) else MODEL_TIMEOUT


class NoAnswer(Exception):
    """The model finished without saying anything."""


def _failure_reason(e: Exception, model: str, limit: int | None = None) -> str:
    """Why a call failed, in words a person can act on."""
    if isinstance(e, TimeoutError):
        return f"No complete answer within {limit or _time_limit(model)} seconds."
    status = getattr(getattr(e, "response", None), "status_code", None) or getattr(e, "status", None)
    if status == 404:
        return f"{model} was not found; it may have been withdrawn. Pick another model."
    if status == 429:
        return f"{model} is rate-limited right now."
    return (str(e).split("\n")[0] or type(e).__name__)[:200]


def _round_prompt(statement: str, c: dict, rnd: int, rounds: int, previous: list[dict]) -> str:
    """What a councillor is asked in a given round. Round 1 is the statement
    itself; later rounds add the previous round's transcript and a brief to
    engage with it rather than restate an opening position."""
    if rnd == 1 or not previous:
        if rounds > 1:
            return (
                f"{statement}\n\n(This is round 1 of a {rounds}-round debate. Give your "
                "opening position. You will see the others' arguments in the next round.)"
            )
        return statement

    transcript = "\n\n".join(
        f"--- {r['councillor_name']}{' (you)' if r['councillor_id'] == c['id'] else ''} ---\n"
        f"{r['response_text']}"
        for r in previous
    )
    final = rnd == rounds
    brief = (
        "This is the FINAL round. Give your closing position: what you now believe, "
        "what changed over the debate and why, the strongest point you could not answer, "
        "and the one thing you think the others still get wrong."
        if final else
        "Respond to the debate so far. Do not restate your opening. Engage directly with "
        "the strongest arguments against you, naming the councillor. Concede anything you "
        "now think is right, sharpen or update your position, and bring a new argument, "
        "example or piece of evidence that moves the debate forward."
    )
    return (
        f"ORIGINAL STATEMENT:\n{statement}\n\n"
        f"This is round {rnd} of {rounds}. Here is what each councillor said in round {rnd - 1}:\n\n"
        f"{transcript}\n\n{brief}"
    )


@dataclass
class SessionEvent:
    type: str  # councillor_start, councillor_response, verdict, error, complete
    data: dict = field(default_factory=dict)


class AgoraEngine:
    """
    Simulation-mode engine that calls OpenRouter directly for each councillor.
    """

    def __init__(self):
        self.api_key = os.getenv("OPENROUTER_API_KEY", "")

    def _sidecar(self):
        return get_sidecar(self.api_key or None)

    def _call_llm(self, model: str, system_prompt: str, user_message: str, max_tokens: int = MAX_TOKENS) -> tuple[str, UsageData]:
        """One blocking completion through llm-sidecar. `ollama/*` ids run
        locally, `claude/*` / `claude-api/*` use the Claude providers when
        enabled in llm-sidecar, anything else goes to OpenRouter. The sidecar
        retries 429/503 with backoff before raising."""
        try:
            done = self._sidecar().complete(
                user_message, system=system_prompt, **route(model),
                max_tokens=max_tokens, temperature=0.7, operation="agora",
            )
        except Exception as e:
            logger.error(f"LLM call failed (model={model}): {type(e).__name__}: {e}")
            raise
        return done.text, _usage(done.usage)

    def _infer_stance(self, perspective: str, response_text: str) -> str:
        """Simple stance inference based on councillor perspective."""
        if perspective == "supportive":
            return "supportive"
        elif perspective in ("critical", "contrarian"):
            return "critical"
        return "mixed"


    def _run_pre_check(self, statement: str, council_name: str, model: str) -> dict:
        """
        Evaluate statement completeness.
        Returns dict with status="proceed" or status="needs_clarification" (with questions).
        """
        system_prompt = (
            f"You are the coordinator of the {council_name}.\n"
            "Your task is to evaluate whether the user's statement contains enough context for a meaningful council deliberation.\n\n"
            "Check for:\n"
            "- Specificity: Is the statement concrete?\n"
            "- Context: Is there enough background?\n"
            "- Scope: Is it clear what feedback is needed?\n\n"
            "IF SUFFICIENT:\n"
            "Respond with JSON: {\"status\": \"proceed\"}\n\n"
            "IF INSUFFICIENT:\n"
            "Respond with JSON: {\"status\": \"needs_clarification\", \"questions\": [\"Q1\", \"Q2\"], \"understood\": \"Brief summary of what you understood\"}\n\n"
            "Do not call any tools. Just respond with JSON."
        )

        try:
            content, usage = self._call_llm(model, system_prompt, statement)
            # Try to parse JSON
            cleaned_content = content.strip()
            if cleaned_content.startswith("```json"):
                cleaned_content = cleaned_content[7:]
            if cleaned_content.endswith("```"):
                cleaned_content = cleaned_content[:-3]
            
            data = json.loads(cleaned_content)
            return {"result": data, "usage": usage}
        except Exception as e:
            logger.error(f"Pre-check failed: {e}")
            # detailed error logging would be good here
            # Fallback to proceed if JSON parsing fails
            return {"result": {"status": "proceed"}, "usage": UsageData()}


    def run_deliberation(self, statement: str, councillors: list[dict], council_name: str, **options) -> list["SessionEvent"]:
        """run_deliberation_streaming for callers that want the finished list
        of events instead of a stream. Same options; token events are left
        out. Call it from a thread with no running event loop."""
        async def collect():
            return [
                ev async for ev in self.run_deliberation_streaming(
                    statement, councillors, council_name, **options)
                if not ev.type.endswith("_token")
            ]
        return asyncio.run(collect())

    @staticmethod
    def get_engine_version() -> str:
        version_file = os.path.join(os.path.dirname(__file__), "VERSION")
        try:
            with open(version_file) as f:
                return f.read().strip()
        except Exception:
            return "unknown"

    async def _call_llm_stream(
        self,
        model: str,
        system_prompt: str,
        user_message: str,
        max_tokens: int = MAX_TOKENS,
    ) -> AsyncGenerator[dict, None]:
        """Async generator over llm-sidecar's stream. Yields
        {'type': 'token', 'text': str} per delta and finally
        {'type': 'usage', 'data': {...}} when the provider reports usage.
        The sidecar retries 429/503 itself, but only before the first token."""
        model = await asyncio.to_thread(resolve_model, model, self.api_key or None)
        try:
            async for event in self._sidecar().stream(
                user_message, system=system_prompt, model=model,
                max_tokens=max_tokens, temperature=0.7, operation="agora",
            ):
                if event["type"] == "token":
                    yield event
                elif event["type"] == "usage":
                    yield {"type": "usage", "data": asdict(_usage(event["usage"]))}
                elif event["type"] == "finish":
                    yield event
        except Exception as e:
            logger.error(f"LLM stream failed (model={model}): {type(e).__name__}: {e}")
            raise

    async def run_deliberation_streaming(
        self,
        statement: str,
        councillors: list[dict],
        council_name: str,
        default_models: dict | str = "auto",
        coordinator_instructions: str = "",
        web_search_enabled: bool = False,
        web_search_provider: str = "openrouter",
        bypass_pre_check: bool = False,
        pre_check_enabled: bool = True,
        coordinator_model_tier: str | None = None,
        rounds: int = 1,
    ) -> AsyncGenerator[SessionEvent, None]:
        """Stream a full deliberation as events. Councillors run in parallel
        and each emits per-token deltas; the coordinator streams too.

        `rounds` > 1 turns it into a debate: in every round after the first,
        each councillor reads what the whole council said in the previous
        round and must rebut, concede or update. Councillors within a round
        still run in parallel. The coordinator reads every round."""
        rounds = max(1, min(int(rounds or 1), MAX_ROUNDS))

        # ── tier model resolution (same as sync version) ──
        if isinstance(default_models, str):
            tier_models = {"fast": default_models, "balanced": default_models, "powerful": default_models}
        else:
            balanced = default_models.get("balanced") or "auto"
            tier_models = {
                "fast": default_models.get("fast") or balanced,
                "balanced": balanced,
                "powerful": default_models.get("powerful") or balanced,
            }

        # Names like "auto" are resolved once each, off the event loop: picking
        # may pretest models, which must not stall the other councillors.
        resolved: dict[str, asyncio.Task] = {}

        async def pick_model(override: str | None, tier: str | None) -> str:
            name = override or tier_models.get(tier or "balanced", tier_models["balanced"])
            if name not in resolved:
                resolved[name] = asyncio.create_task(
                    asyncio.to_thread(resolve_model, name, self.api_key or None))
            # shield: one councillor timing out must not cancel it for the rest
            model = await asyncio.shield(resolved[name])
            # ":online" is OpenRouter's own web search; nobody else has it.
            if use_online_model_suffix and needs_openrouter_key(model) \
                    and not model.endswith((":online", ":free")):
                model += ":online"
            return model

        total_usage = UsageData()
        current_date = datetime.now().strftime("%Y-%m-%d")

        # ── Pre-check (still synchronous; cheap and structured) ──
        if pre_check_enabled and not bypass_pre_check:
            fast = tier_models["fast"]
            try:
                pre_check_data = await asyncio.wait_for(
                    asyncio.to_thread(self._run_pre_check, statement, council_name, fast),
                    _time_limit(fast),
                )
            except TimeoutError:
                # The pre-check is optional: carry on without it.
                logger.error(f"Pre-check timed out (model={fast})")
                pre_check_data = {"result": {"status": "proceed"}, "usage": UsageData()}
            result = pre_check_data["result"]
            usage = pre_check_data["usage"]
            total_usage.prompt_tokens += usage.prompt_tokens
            total_usage.completion_tokens += usage.completion_tokens
            total_usage.total_tokens += usage.total_tokens
            total_usage.cost += usage.cost

            if result.get("status") == "needs_clarification":
                yield SessionEvent("pre_check", {
                    "questions": result.get("questions", []),
                    "understood": result.get("understood", ""),
                    "cost": usage.cost,
                })
                yield SessionEvent("complete", {
                    "total_cost_usd": round(total_usage.cost, 6),
                    "total_tokens": total_usage.total_tokens,
                })
                return

        # ── Web search context (sync helper, run in a thread if needed) ──
        search_context = ""
        use_online_model_suffix = False
        if web_search_enabled:
            if web_search_provider == "local":
                try:
                    from engine.search import search_web
                    results = await asyncio.to_thread(search_web, statement)
                    search_context = (
                        "\n\n### WEB SEARCH DEBUG CONTEXT ###\n"
                        f"{results}\n\n(This information was retrieved from a "
                        "live web search. Use it if relevant to the user's "
                        "request.)\n"
                    )
                except Exception as e:
                    yield SessionEvent("error", {"message": f"Local search failed: {e}"})
            else:
                use_online_model_suffix = True

        # ── Phase 1: parallel streaming councillor calls ──
        # Each councillor task pushes events into the queue; the main loop
        # drains and yields them as soon as they arrive.
        queue: asyncio.Queue = asyncio.Queue()
        DONE = object()
        all_responses: list[dict] = []

        def build_system_prompt(c: dict) -> str:
            base = c.get("instructions") or (
                f"You are {c['name']}.\n\n"
                f"{c['role_description']}\n\n"
                f"Your expertise area is: {c.get('expertise_area', 'General')}\n"
                f"Your perspective bias is: {c.get('perspective', 'neutral')}\n\n"
                f"Keep your response concise (150-250 words). Use plain language."
            )
            base = f"Current Date: {current_date}\n\n" + base
            if search_context:
                base = base + "\n\n" + search_context
            return base

        async def run_one(c: dict, rnd: int, user_message: str):
            who = {
                "councillor_id": c["id"],
                "councillor_name": c["name"],
                "councillor_role": c.get("expertise_area", ""),
                "round": rnd,
            }
            # What is known if this fails before a model has been picked.
            model = c.get("model_override") or tier_models.get(
                c.get("model_tier") or "balanced", tier_models["balanced"])
            limit = _time_limit(model)
            text_parts: list[str] = []
            u = asdict(UsageData())
            finish = ""

            def result(**extra) -> SessionEvent:
                return SessionEvent("councillor_response", {
                    **who, "model_used": model,
                    "prompt_tokens": u["prompt_tokens"],
                    "completion_tokens": u["completion_tokens"],
                    "total_tokens": u["total_tokens"],
                    "cost_usd": u["cost"], **extra,
                })

            try:
                async with asyncio.timeout(limit) as clock:
                    model = await pick_model(c.get("model_override"), c.get("model_tier"))
                    if _time_limit(model) != limit:  # "auto" turned out to be local
                        limit = _time_limit(model)
                        clock.reschedule(asyncio.get_running_loop().time() + limit)
                    await queue.put(SessionEvent("councillor_start", {**who, "model_used": model}))

                    async for chunk in self._call_llm_stream(
                        model, build_system_prompt(c), user_message
                    ):
                        if chunk["type"] == "token":
                            text_parts.append(chunk["text"])
                            await queue.put(SessionEvent("councillor_token", {
                                "councillor_id": c["id"],
                                "delta": chunk["text"],
                                "round": rnd,
                            }))
                        elif chunk["type"] == "usage":
                            u = chunk["data"]
                        elif chunk["type"] == "finish":
                            finish = chunk.get("reason") or ""

                response_text = "".join(text_parts)
                if not response_text.strip():
                    raise NoAnswer(
                        f"{model} used its whole {MAX_TOKENS:,}-token limit on thinking and "
                        "gave no answer. Raise AGORA_MAX_TOKENS or pick another model."
                        if finish == "length" else f"{model} returned a blank answer."
                    )
                await queue.put(result(
                    response_text=response_text,
                    stance=self._infer_stance(c.get("perspective", "neutral"), response_text),
                ))
            except Exception as e:
                reason = _failure_reason(e, model, limit)
                logger.error(f"{c['name']} failed (model={model}): {reason}")
                await queue.put(result(
                    response_text=f"Unable to respond: {reason}",
                    stance="mixed", error=True, error_reason=reason,
                ))
            finally:
                await queue.put(DONE)

        order = {c["id"]: i for i, c in enumerate(councillors)}
        previous_round: list[dict] = []
        for rnd in range(1, rounds + 1):
            if rounds > 1:
                yield SessionEvent("round_start", {"round": rnd, "total_rounds": rounds})
            tasks = [
                asyncio.create_task(run_one(
                    c, rnd, _round_prompt(statement, c, rnd, rounds, previous_round)
                ))
                for c in councillors
            ]
            this_round: list[dict] = []
            remaining = len(tasks)
            while remaining > 0:
                item = await queue.get()
                if item is DONE:
                    remaining -= 1
                    continue
                if item.type == "councillor_response":
                    all_responses.append(item.data)
                    this_round.append(item.data)
                    # Failures count too: a blank answer is still billed.
                    total_usage.prompt_tokens += item.data.get("prompt_tokens", 0) or 0
                    total_usage.completion_tokens += item.data.get("completion_tokens", 0) or 0
                    total_usage.total_tokens += item.data.get("total_tokens", 0) or 0
                    total_usage.cost += item.data.get("cost_usd", 0.0) or 0.0
                yield item
            await asyncio.gather(*tasks, return_exceptions=True)
            # Council order, not finish order, so the next round reads the
            # transcript the same way every time.
            previous_round = sorted(
                (r for r in this_round if not r.get("error")),
                key=lambda r: order.get(r["councillor_id"], 0),
            )
            if not previous_round:
                break  # nobody answered: there is nothing left to debate

        failed = [
            {
                "councillor_id": r["councillor_id"],
                "councillor": r["councillor_name"],
                "model": r["model_used"],
                "round": r["round"],
                "reason": r["error_reason"],
            }
            for r in sorted(
                (r for r in all_responses if r.get("error")),
                key=lambda r: (r["round"], order.get(r["councillor_id"], 0)),
            )
        ]
        if len(failed) == len(all_responses):
            # A verdict on no answers would be the coordinator's own opinion.
            yield SessionEvent("error", {
                "message": "No councillor answered, so there is no verdict. " + " ".join(
                    f"{f['councillor']}: {f['reason']}" for f in failed),
                "failed": failed,
            })
            yield SessionEvent("complete", {
                "total_cost_usd": round(total_usage.cost, 6),
                "total_tokens": total_usage.total_tokens,
            })
            return

        # ── Phase 2: streaming coordinator ──
        ci = coordinator_instructions or (
            f"You are the coordinator of the {council_name}. "
            "Synthesise the councillors' perspectives into a clear verdict.\n\n"
            "Your verdict MUST include:\n"
            "- A brief summary of what the user asked or stated.\n"
            "- Where the councillors AGREE (common ground).\n"
            "- Where the councillors DISAGREE (tensions or trade-offs).\n"
            "- A balanced final recommendation.\n"
            "- Suggested next steps.\n\n"
            "At the end of your response, include a confidence assessment on a separate line:\n"
            "CONFIDENCE: [Low/Medium/High]\n\n"
            "Keep your language clear and accessible."
        )
        ci = f"Current Date: {current_date}\n\n" + ci

        synthesis_message = f'ORIGINAL STATEMENT:\n"{statement}"\n\n'
        if rounds > 1:
            synthesis_message += (
                f"The council debated this over {rounds} rounds. In each round after "
                "the first, every councillor had read the previous round and responded "
                "to it. Pay attention to how positions moved: who conceded what, which "
                "arguments survived, and what was still contested at the end.\n\n"
            )
        synthesis_message += "COUNCILLOR RESPONSES:\n\n"
        for rnd in range(1, rounds + 1):
            if rounds > 1:
                synthesis_message += f"=== ROUND {rnd} ===\n\n"
            for r in sorted(
                (x for x in all_responses if x.get("round", 1) == rnd and not x.get("error")),
                key=lambda x: order.get(x["councillor_id"], 0),
            ):
                synthesis_message += f"--- {r['councillor_name']} ({r.get('councillor_role', '')}) ---\n"
                synthesis_message += f"{r['response_text']}\n\n"
        if failed:
            synthesis_message += (
                "DID NOT ANSWER (technical failure, not an abstention; do not guess their "
                "views, and mention the gap if it matters to the verdict):\n"
                + "".join(
                    f"- {f['councillor']}" + (f" (round {f['round']})" if rounds > 1 else "") + "\n"
                    for f in failed)
                + "\n"
            )
        synthesis_message += "Please synthesise these perspectives into a clear, balanced verdict."

        final_ci = ci + ("\n\n" + search_context if search_context else "")

        coordinator_model = tier_models.get(
            coordinator_model_tier or "balanced", tier_models["balanced"])
        limit = _time_limit(coordinator_model)
        try:
            async with asyncio.timeout(limit):
                coordinator_model = await pick_model(None, coordinator_model_tier)
            limit = _time_limit(coordinator_model)
            yield SessionEvent("verdict_start", {"model_used": coordinator_model})

            text_parts: list[str] = []
            verdict_usage = None
            # Each wait gets what is left of the limit. (asyncio.timeout can't
            # be held across a yield: it would also time the consumer.)
            deadline = asyncio.get_running_loop().time() + limit
            stream = self._call_llm_stream(
                coordinator_model, final_ci, synthesis_message, max_tokens=VERDICT_MAX_TOKENS
            )
            try:
                while True:
                    async with asyncio.timeout_at(deadline):
                        chunk = await anext(stream, None)
                    if chunk is None:
                        break
                    if chunk["type"] == "token":
                        text_parts.append(chunk["text"])
                        yield SessionEvent("verdict_token", {"delta": chunk["text"]})
                    elif chunk["type"] == "usage":
                        verdict_usage = chunk["data"]
            finally:
                await stream.aclose()

            verdict_text = "".join(text_parts)
            if not verdict_text.strip():
                raise NoAnswer(f"{coordinator_model} returned a blank verdict.")

            confidence = "medium"
            for line in verdict_text.split("\n"):
                if "CONFIDENCE:" in line.upper():
                    if "HIGH" in line.upper():
                        confidence = "high"
                    elif "LOW" in line.upper():
                        confidence = "low"
                    break

            if verdict_usage:
                total_usage.prompt_tokens += verdict_usage["prompt_tokens"]
                total_usage.completion_tokens += verdict_usage["completion_tokens"]
                total_usage.total_tokens += verdict_usage["total_tokens"]
                total_usage.cost += verdict_usage["cost"]

            model_counts: dict[str, int] = {}
            seen_ids: set[str] = set()
            for r in all_responses:
                if r.get("error") or r["councillor_id"] in seen_ids:
                    continue
                seen_ids.add(r["councillor_id"])
                mu = r.get("model_used", "") or ""
                short = mu.split("/")[-1] if "/" in mu else mu
                if short:
                    model_counts[short] = model_counts.get(short, 0) + 1
            model_summary = ", ".join(f"{n} ({c})" for n, c in model_counts.items())

            yield SessionEvent("verdict", {
                "verdict_text": verdict_text,
                "confidence": confidence,
                "total_cost_usd": round(total_usage.cost, 6),
                "total_tokens": total_usage.total_tokens,
                "model_summary": model_summary,
                "councillor_count": len({r["councillor_id"] for r in all_responses if not r.get("error")}),
                "council_size": len(councillors),
                "failed": failed,
                "rounds": rounds,
                "verdict_cost_usd": round((verdict_usage or {}).get("cost", 0.0), 6) if verdict_usage else 0.0,
                "verdict_tokens": (verdict_usage or {}).get("total_tokens", 0) if verdict_usage else 0,
            })
        except Exception as e:
            reason = _failure_reason(e, coordinator_model, limit)
            logger.error(f"Verdict failed (model={coordinator_model}): {reason}")
            yield SessionEvent("error", {"message": f"Verdict generation failed: {reason}", "failed": failed})

        yield SessionEvent("complete", {
            "total_cost_usd": round(total_usage.cost, 6),
            "total_tokens": total_usage.total_tokens,
        })
