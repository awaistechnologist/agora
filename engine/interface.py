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
from typing import AsyncGenerator, Optional

logger = logging.getLogger("agora.engine")

# Re-exported: backend services import these from here.
from engine.llm import (  # noqa: E402,F401
    OLLAMA_HOST, OLLAMA_PREFIX, TIER_ALIASES, get_sidecar, needs_openrouter_key, resolve_model,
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
class CouncillorResult:
    councillor_id: str
    councillor_name: str
    councillor_role: str
    response_text: str
    stance: str = "neutral"
    model_used: str = ""
    usage: UsageData = field(default_factory=UsageData)


@dataclass
class VerdictResult:
    text: str
    confidence: str = "medium"
    usage: UsageData = field(default_factory=UsageData)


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

    def _call_llm(self, model: str, system_prompt: str, user_message: str, max_tokens: int = 1000) -> tuple[str, UsageData]:
        """One blocking completion through llm-sidecar. `ollama/*` ids run
        locally, `claude/*` / `claude-api/*` use the Claude providers when
        enabled in llm-sidecar, anything else goes to OpenRouter. The sidecar
        retries 429/503 with backoff before raising."""
        # A tier alias goes to the sidecar as a tier, not a pinned id, so a
        # model that fails is rotated out for another verified one.
        tier = TIER_ALIASES.get((model or "").strip().lower())
        try:
            done = self._sidecar().complete(
                user_message, system=system_prompt,
                model=None if tier else model, tier=tier,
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


    def run_deliberation(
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
    ):
        """
        Run a full deliberation synchronously, yielding events.

        `default_models` is a dict {"fast": str, "balanced": str, "powerful": str}.
        A bare string is also accepted for backward compatibility — it becomes
        the value for all three tiers.
        Returns a list of SessionEvent objects.
        """
        # Normalise default_models into a tier dict
        if isinstance(default_models, str):
            tier_models = {"fast": default_models, "balanced": default_models, "powerful": default_models}
        else:
            balanced = default_models.get("balanced") or "auto"
            tier_models = {
                "fast": default_models.get("fast") or balanced,
                "balanced": balanced,
                "powerful": default_models.get("powerful") or balanced,
            }

        _resolved: dict[str, str] = {}

        def resolve_tier(tier: str | None) -> str:
            name = tier_models.get(tier or "balanced", tier_models["balanced"])
            if name not in _resolved:
                _resolved[name] = resolve_model(name, self.api_key or None)
            return _resolved[name]

        # Legacy alias for any code below that still references default_model
        default_model = tier_models["balanced"]

        events = []
        all_responses = []
        total_usage = UsageData()

        current_date = datetime.now().strftime("%Y-%m-%d")

        # ─── Pre-Check (Phase 2) ───
        if pre_check_enabled and not bypass_pre_check:
            # Pre-check is a cheap clarity scan — run it on the Fast tier.
            pre_check_model = tier_models["fast"]
            
            pre_check_data = self._run_pre_check(statement, council_name, pre_check_model)
            result = pre_check_data["result"]
            usage = pre_check_data["usage"]
            
            total_usage.prompt_tokens += usage.prompt_tokens
            total_usage.completion_tokens += usage.completion_tokens
            total_usage.total_tokens += usage.total_tokens
            total_usage.cost += usage.cost
            
            if result.get("status") == "needs_clarification":
                events.append(SessionEvent(
                    type="pre_check",
                    data={
                        "questions": result.get("questions", []),
                        "understood": result.get("understood", ""),
                        "cost": usage.cost
                    }
                ))
                # End session here
                events.append(SessionEvent(
                    type="complete",
                    data={
                        "total_cost_usd": round(total_usage.cost, 6),
                        "total_tokens": total_usage.total_tokens,
                    },
                ))
                return events

        # ─── Search Context Injection (Local Provider) ───
        search_context = ""
        use_online_model_suffix = False

        if web_search_enabled:
            # Check provider
            if web_search_provider == "local":
                # Perform local search
                try:
                    from engine.search import search_web
                    logger.info(f"Performing local web search for: {statement[:50]}...")
                    results = search_web(statement)
                    search_context = f"\n\n### WEB SEARCH DEBUG CONTEXT ###\n{results}\n\n(This information was retrieved from a live web search. Use it if relevant to the user's request.)\n"
                except Exception as e:
                    logger.error(f"Local search failed: {e}")
                    events.append(SessionEvent(type="error", data={"message": f"Local search failed: {e}"}))
            else:
                # Default to native (OpenRouter)
                use_online_model_suffix = True

        # Phase 1: Call each councillor
        for c in councillors:
            events.append(SessionEvent(
                type="councillor_start",
                data={"councillor_id": c["id"], "councillor_name": c["name"]}
            ))

            # Precedence: explicit model_override > tier-resolved model > balanced default
            model = (resolve_model(c["model_override"], self.api_key or None) if c.get("model_override") else resolve_tier(c.get("model_tier")))

            # Apply :online suffix only for OpenRouter models — Ollama has no online routing.
            if web_search_enabled and use_online_model_suffix and needs_openrouter_key(model):
                if not model.endswith(":online") and not model.endswith(":free"):
                    model = model + ":online"

            # Prefer rich instructions from HOCON; fall back to generic prompt
            if c.get("instructions"):
                system_prompt = c["instructions"]
            else:
                system_prompt = (
                    f"You are {c['name']}.\n\n"
                    f"{c['role_description']}\n\n"
                    f"Your expertise area is: {c.get('expertise_area', 'General')}\n"
                    f"Your perspective bias is: {c.get('perspective', 'neutral')}\n\n"
                    f"Keep your response concise (150-250 words). Use plain language."
                )
            
            # Prepend date context
            system_prompt = f"Current Date: {current_date}\n\n" + system_prompt
            
            # Inject search context if present
            # Inject search context if present
            if search_context:
                system_prompt = system_prompt + "\n\n" + search_context

            try:
                response_text, usage = self._call_llm(model, system_prompt, statement)
                stance = self._infer_stance(c.get("perspective", "neutral"), response_text)

                result = CouncillorResult(
                    councillor_id=c["id"],
                    councillor_name=c["name"],
                    councillor_role=c.get("expertise_area", ""),
                    response_text=response_text,
                    stance=stance,
                    model_used=model,
                    usage=usage,
                )
                all_responses.append(result)

                total_usage.prompt_tokens += usage.prompt_tokens
                total_usage.completion_tokens += usage.completion_tokens
                total_usage.total_tokens += usage.total_tokens
                total_usage.cost += usage.cost

                events.append(SessionEvent(
                    type="councillor_response",
                    data={
                        "councillor_id": c["id"],
                        "councillor_name": c["name"],
                        "councillor_role": c.get("expertise_area", ""),
                        "response_text": response_text,
                        "stance": stance,
                        "model_used": model,
                        "prompt_tokens": usage.prompt_tokens,
                        "completion_tokens": usage.completion_tokens,
                        "total_tokens": usage.total_tokens,
                        "cost_usd": usage.cost,
                    },
                ))
            except Exception as e:
                events.append(SessionEvent(
                    type="councillor_response",
                    data={
                        "councillor_id": c["id"],
                        "councillor_name": c["name"],
                        "councillor_role": c.get("expertise_area", ""),
                        "response_text": f"Unable to respond: {str(e)[:100]}",
                        "stance": "mixed",
                        "model_used": model,
                        "cost_usd": 0,
                        "error": True,
                    },
                ))

        # Phase 2: Coordinator synthesis
        if not coordinator_instructions:
            coordinator_instructions = (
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
        
        # Prepend date context
        coordinator_instructions = f"Current Date: {current_date}\n\n" + coordinator_instructions

        # Build the user message with all councillor responses
        synthesis_message = f"ORIGINAL STATEMENT:\n\"{statement}\"\n\nCOUNCILLOR RESPONSES:\n\n"
        for r in all_responses:
            synthesis_message += f"--- {r.councillor_name} ({r.councillor_role}) ---\n"
            synthesis_message += f"{r.response_text}\n\n"
        synthesis_message += "Please synthesise these perspectives into a clear, balanced verdict."

        try:
            coordinator_model = resolve_tier(coordinator_model_tier)

            # Apply :online suffix only for OpenRouter models — Ollama has no online routing.
            if web_search_enabled and use_online_model_suffix and needs_openrouter_key(coordinator_model):
                if not coordinator_model.endswith(":online") and not coordinator_model.endswith(":free"):
                    coordinator_model = coordinator_model + ":online"

            # Inject search context if present
            final_coordinator_instructions = coordinator_instructions
            if search_context:
                final_coordinator_instructions = coordinator_instructions + "\n\n" + search_context

            # Coordinator needs more tokens than councillors — it synthesises all responses
            verdict_text, verdict_usage = self._call_llm(
                coordinator_model, final_coordinator_instructions, synthesis_message,
                max_tokens=2500
            )

            if not verdict_text or not verdict_text.strip():
                raise ValueError("Coordinator returned an empty response. The model may have hit a context or content limit.")

            # Extract confidence from verdict text
            confidence = "medium"
            for line in verdict_text.split("\n"):
                if "CONFIDENCE:" in line.upper():
                    if "HIGH" in line.upper():
                        confidence = "high"
                    elif "LOW" in line.upper():
                        confidence = "low"
                    else:
                        confidence = "medium"
                    break

            total_usage.prompt_tokens += verdict_usage.prompt_tokens
            total_usage.completion_tokens += verdict_usage.completion_tokens
            total_usage.total_tokens += verdict_usage.total_tokens
            total_usage.cost += verdict_usage.cost

            # Build model summary
            model_counts = {}
            for r in all_responses:
                model_name = r.model_used.split("/")[-1] if "/" in r.model_used else r.model_used
                model_counts[model_name] = model_counts.get(model_name, 0) + 1
            model_summary = ", ".join(f"{name} ({count})" for name, count in model_counts.items())

            events.append(SessionEvent(
                type="verdict",
                data={
                    "verdict_text": verdict_text,
                    "confidence": confidence,
                    "total_cost_usd": round(total_usage.cost, 6),
                    "total_tokens": total_usage.total_tokens,
                    "model_summary": model_summary,
                    "councillor_count": len(all_responses),
                    "verdict_cost_usd": round(verdict_usage.cost, 6),
                    "verdict_tokens": verdict_usage.total_tokens,
                },
            ))
        except Exception as e:
            events.append(SessionEvent(
                type="error",
                data={"message": f"Verdict generation failed: {str(e)[:200]}"},
            ))

        events.append(SessionEvent(
            type="complete",
            data={
                "total_cost_usd": round(total_usage.cost, 6),
                "total_tokens": total_usage.total_tokens,
            },
        ))

        return events

    @staticmethod
    def get_engine_version() -> str:
        version_file = os.path.join(os.path.dirname(__file__), "VERSION")
        try:
            with open(version_file) as f:
                return f.read().strip()
        except Exception:
            return "unknown"

    # ──────────────────────────────────────────────────────────────────────
    # Streaming async path — used by /api/chamber/submit/stream so the UI
    # can render tokens as they arrive AND so all councillors run in
    # parallel instead of sequentially. The sync run_deliberation above is
    # kept for MCP and session replay.
    # ──────────────────────────────────────────────────────────────────────

    async def _call_llm_stream(
        self,
        model: str,
        system_prompt: str,
        user_message: str,
        max_tokens: int = 1000,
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

        # Resolve "auto"/tier aliases once, off the event loop: picking may
        # pretest models, which must not stall the other councillors' streams.
        for _t, _name in list(tier_models.items()):
            tier_models[_t] = await asyncio.to_thread(resolve_model, _name, self.api_key or None)

        _resolved: dict[str, str] = {}

        def resolve_tier(tier: str | None) -> str:
            name = tier_models.get(tier or "balanced", tier_models["balanced"])
            if name not in _resolved:
                _resolved[name] = resolve_model(name, self.api_key or None)
            return _resolved[name]

        total_usage = UsageData()
        current_date = datetime.now().strftime("%Y-%m-%d")

        # ── Pre-check (still synchronous; cheap and structured) ──
        if pre_check_enabled and not bypass_pre_check:
            pre_check_data = await asyncio.to_thread(
                self._run_pre_check, statement, council_name, tier_models["fast"]
            )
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
            try:
                model = (resolve_model(c["model_override"], self.api_key or None) if c.get("model_override") else resolve_tier(c.get("model_tier")))
                if web_search_enabled and use_online_model_suffix and needs_openrouter_key(model):
                    if not model.endswith(":online") and not model.endswith(":free"):
                        model = model + ":online"

                await queue.put(SessionEvent("councillor_start", {
                    "councillor_id": c["id"],
                    "councillor_name": c["name"],
                    "councillor_role": c.get("expertise_area", ""),
                    "model_used": model,
                    "round": rnd,
                }))

                text_parts: list[str] = []
                usage_data = None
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
                        usage_data = chunk["data"]

                response_text = "".join(text_parts)
                stance = self._infer_stance(c.get("perspective", "neutral"), response_text)
                u = usage_data or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cost": 0.0}

                await queue.put(SessionEvent("councillor_response", {
                    "councillor_id": c["id"],
                    "councillor_name": c["name"],
                    "councillor_role": c.get("expertise_area", ""),
                    "response_text": response_text,
                    "stance": stance,
                    "model_used": model,
                    "prompt_tokens": u["prompt_tokens"],
                    "completion_tokens": u["completion_tokens"],
                    "total_tokens": u["total_tokens"],
                    "cost_usd": u["cost"],
                    "round": rnd,
                }))
            except Exception as e:
                await queue.put(SessionEvent("councillor_response", {
                    "councillor_id": c["id"],
                    "councillor_name": c["name"],
                    "councillor_role": c.get("expertise_area", ""),
                    "response_text": f"Unable to respond: {str(e)[:120]}",
                    "stance": "mixed",
                    "model_used": (resolve_model(c["model_override"], self.api_key or None) if c.get("model_override") else resolve_tier(c.get("model_tier"))),
                    "cost_usd": 0,
                    "error": True,
                    "round": rnd,
                }))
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
                    if not item.data.get("error"):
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
        synthesis_message += "Please synthesise these perspectives into a clear, balanced verdict."

        coordinator_model = resolve_tier(coordinator_model_tier)
        if web_search_enabled and use_online_model_suffix and needs_openrouter_key(coordinator_model):
            if not coordinator_model.endswith(":online") and not coordinator_model.endswith(":free"):
                coordinator_model = coordinator_model + ":online"

        final_ci = ci + ("\n\n" + search_context if search_context else "")

        try:
            yield SessionEvent("verdict_start", {"model_used": coordinator_model})

            text_parts: list[str] = []
            verdict_usage = None
            async for chunk in self._call_llm_stream(
                coordinator_model, final_ci, synthesis_message, max_tokens=2500
            ):
                if chunk["type"] == "token":
                    text_parts.append(chunk["text"])
                    yield SessionEvent("verdict_token", {"delta": chunk["text"]})
                elif chunk["type"] == "usage":
                    verdict_usage = chunk["data"]

            verdict_text = "".join(text_parts)
            if not verdict_text.strip():
                raise ValueError("Coordinator returned an empty response.")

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
                if r["councillor_id"] in seen_ids:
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
                "rounds": rounds,
                "verdict_cost_usd": round((verdict_usage or {}).get("cost", 0.0), 6) if verdict_usage else 0.0,
                "verdict_tokens": (verdict_usage or {}).get("total_tokens", 0) if verdict_usage else 0,
            })
        except Exception as e:
            yield SessionEvent("error", {"message": f"Verdict generation failed: {str(e)[:200]}"})

        yield SessionEvent("complete", {
            "total_cost_usd": round(total_usage.cost, 6),
            "total_tokens": total_usage.total_tokens,
        })
