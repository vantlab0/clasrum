"""Isolated Grok benchmark runner.

Uses the real production GrokSession/config/prompts/tool schemas, but stores
results only in benchmark tables and never touches student billing/wallets.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.benchmark.pricing import Pricing, estimate_cost_usd, extract_usage
from app.config import Settings
from app.db.benchmark_models import BenchmarkSession, BenchmarkTurn
from app.db.session import session_scope
from app.voice.grok import GrokSession, GrokSessionConfig
from app.voice.prompts import build_tutor_instructions
from app.board.tools import tool_schemas

logger = logging.getLogger(__name__)

# Hard safety caps (also enforced by API).
MAX_DURATION_SECONDS = 20 * 60
MAX_TURNS = 120
MAX_ESTIMATED_COST_USD = 5.0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _jsonable(v: Any) -> Any:
    try:
        json.dumps(v)
        return v
    except Exception:
        return str(v)


@dataclass
class BenchmarkLimits:
    max_duration_seconds: int = 90
    max_turns: int = 30
    max_estimated_cost_usd: float = 1.0

    def clamped(self) -> "BenchmarkLimits":
        return BenchmarkLimits(
            max_duration_seconds=max(10, min(int(self.max_duration_seconds), MAX_DURATION_SECONDS)),
            max_turns=max(1, min(int(self.max_turns), MAX_TURNS)),
            max_estimated_cost_usd=max(0.01, min(float(self.max_estimated_cost_usd), MAX_ESTIMATED_COST_USD)),
        )


class InMemoryBenchmarkBoard:
    """Minimal isolated board tool executor for benchmark runs."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.calls: list[dict[str, Any]] = []

    async def execute(self, name: str, args: Mapping[str, Any]) -> dict[str, Any]:
        self.calls.append({"name": name, "args": dict(args)})
        if name == "WRITE":
            item = {"kind": "text", "text": args.get("text") or args.get("content") or "", "x": args.get("x"), "y": args.get("y")}
            self.items.append(item)
            return {"ok": True, "tool": name, "board_items": len(self.items), "element_id": f"bm_{len(self.items)}"}
        if name == "DRAW":
            item = {"kind": "diagram", "prompt": args.get("prompt") or args.get("description") or "", "x": args.get("x"), "y": args.get("y")}
            self.items.append(item)
            return {"ok": True, "tool": name, "board_items": len(self.items), "element_id": f"bm_{len(self.items)}", "status": "queued"}
        # generic fallback
        self.items.append({"kind": name.lower(), "args": dict(args)})
        return {"ok": True, "tool": name, "board_items": len(self.items)}


class GrokBenchmarkRunner:
    def __init__(self, settings: Settings, *, limits: BenchmarkLimits, pricing: Pricing | None = None) -> None:
        self.settings = settings
        self.limits = limits.clamped()
        self.pricing = pricing or Pricing.from_settings(settings)
        self.board = InMemoryBenchmarkBoard()
        self.session_id: str | None = None
        self._stop = asyncio.Event()
        self._turn_index = 0
        self._seen_response_ids: set[str] = set()
        self._student_inputs = 0
        self._ai_responses = 0
        self._tool_calls = 0
        self._totals = {
            "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
            "audio_input_tokens": 0, "audio_output_tokens": 0,
            "text_input_tokens": 0, "text_output_tokens": 0,
            "cached_input_tokens": 0, "estimated_cost_usd": 0.0,
        }

    def stop(self) -> None:
        self._stop.set()

    def _build_config(self) -> GrokSessionConfig:
        instructions = build_tutor_instructions(
            topic="Benchmark: Fractions basics",
            subject="Math",
            learning_level="high_school",
            duration_minutes=10,
            student_display_name="Benchmark Admin",
            learning_context="This is an isolated admin benchmark session. Teach briefly and use the board when useful.",
            current_concept="What a fraction is",
            completed_concepts=[],
            remaining_concepts=["Equivalent fractions", "Adding fractions"],
            pending_question=None,
            board_cursor=[],
            teaching_mode="explain",
            teaching_profile=None,
            lesson_objective="Benchmark the live Grok teaching flow.",
            objective_mode="understand",
            student_question=None,
        )
        return GrokSessionConfig(
            instructions=instructions,
            tools=tool_schemas(),
            voice=self.settings.grok_live_voice,
            model=self.settings.grok_live_model,
            reasoning_effort=self.settings.grok_live_reasoning_effort,
            input_sample_rate=self.settings.grok_live_input_sample_rate,
            output_sample_rate=self.settings.grok_live_output_sample_rate,
            vad_silence_ms=self.settings.grok_live_vad_silence_ms,
            vad_threshold=self.settings.grok_live_vad_threshold,
            server_vad=False,
            resumption=False,  # isolated benchmark; avoid resuming production conversations
            kickoff_text="Begin the lesson now: greet the student briefly and teach the first idea.",
        )

    async def _record_turn(self, db: AsyncSession, *, kind: str, label: str, response_id: str | None = None,
                           usage_raw: Mapping[str, Any] | None = None, context: Mapping[str, Any] | None = None,
                           elapsed_ms: int = 0) -> dict[str, Any]:
        usage = extract_usage(usage_raw) if usage_raw is not None else extract_usage(None)
        cost = estimate_cost_usd(usage, self.pricing) if usage_raw is not None else {"estimated_cost_usd": 0.0}
        turn = BenchmarkTurn(
            session_id=self.session_id or "",
            turn_index=self._turn_index,
            kind=kind,
            label=label[:200],
            response_id=response_id,
            input_tokens=usage["input_tokens"],
            output_tokens=usage["output_tokens"],
            total_tokens=usage["total_tokens"],
            audio_input_tokens=usage["input_audio_tokens"],
            audio_output_tokens=usage["output_audio_tokens"],
            text_input_tokens=usage["input_text_tokens"],
            text_output_tokens=usage["output_text_tokens"],
            cached_input_tokens=usage["cached_input_tokens"],
            estimated_cost_usd=float(cost.get("estimated_cost_usd") or 0.0),
            elapsed_ms=elapsed_ms,
            context=_jsonable(dict(context or {})),
            usage_raw=_jsonable(dict(usage.get("raw") or {})),
        )
        db.add(turn)
        self._turn_index += 1
        if usage_raw is not None:
            for k in ("input_tokens","output_tokens","total_tokens","audio_input_tokens","audio_output_tokens","text_input_tokens","text_output_tokens","cached_input_tokens"):
                self._totals[k] += int(usage.get(k) or 0)
            self._totals["estimated_cost_usd"] += float(cost.get("estimated_cost_usd") or 0.0)
        return {"usage": usage, "cost": cost}

    async def _update_session(self, db: AsyncSession, **fields: Any) -> None:
        row = await db.get(BenchmarkSession, self.session_id)
        if not row:
            return
        for k, v in fields.items():
            setattr(row, k, v)
        await db.flush()

    async def run(self, *, created_by: str | None, scenario: str = "scripted_1min") -> str:
        config = self._build_config()
        limits = self.limits
        now = _utcnow()
        async with session_scope() as db:
            row = BenchmarkSession(
                created_by=created_by,
                kind="grok_voice",
                status="running",
                model=config.model,
                scenario=scenario,
                started_at=now,
                pricing_source=self.pricing.source_url,
                config_snapshot={
                    "model": config.model,
                    "voice": config.voice,
                    "reasoning_effort": config.reasoning_effort,
                    "server_vad": config.server_vad,
                    "resumption": config.resumption,
                    "input_sample_rate": config.input_sample_rate,
                    "output_sample_rate": config.output_sample_rate,
                    "tool_count": len(config.tools),
                    "tool_names": [t.get("name") for t in config.tools if isinstance(t, dict)],
                    "instructions_chars": len(config.instructions),
                    "kickoff_text": config.kickoff_text,
                    "limits": limits.__dict__,
                    "pricing": self.pricing.as_dict(),
                },
            )
            db.add(row)
            await db.flush()
            self.session_id = row.id

        grok = GrokSession(self.settings, config=config)
        started = time.monotonic()
        status = "completed"
        error = None
        try:
            await asyncio.wait_for(
                grok.connect(),
                timeout=max(1.0, float(self.settings.grok_live_connect_timeout_seconds) + float(self.settings.grok_live_handshake_timeout_seconds)),
            )
            # Consume kickoff response (connect() already sent kickoff_text + request_response).
            await self._consume_response(grok, label="kickoff", turn_index=0, started=started)
            # Scripted turns
            turns = _scenario_turns(scenario)
            for idx, turn in enumerate(turns):
                if self._stop.is_set():
                    status = "stopped"
                    break
                if (time.monotonic() - started) > limits.max_duration_seconds:
                    status = "limit_reached"
                    break
                if self._turn_index >= limits.max_turns:
                    status = "limit_reached"
                    break
                if self._totals["estimated_cost_usd"] >= limits.max_estimated_cost_usd:
                    status = "limit_reached"
                    break

                label = str(turn.get("label") or f"turn_{idx+1}")
                user_text = str(turn.get("text") or "")
                send_audio = bool(turn.get("audio"))
                if user_text:
                    self._student_inputs += 1
                    async with session_scope() as db:
                        await self._record_turn(db, kind="student_input", label=label, context={
                            "text": user_text, "audio": send_audio,
                            "conversation_turn": idx + 1,
                        })
                    if send_audio:
                        # Real audio-input path: deterministic synthetic PCM16 (not a real student recording).
                        pcm = _synthetic_pcm16(seconds=float(turn.get("audio_seconds") or 2.0), sample_rate=self.settings.grok_live_input_sample_rate)
                        # stream in chunks
                        chunk = 3200  # 0.1s at 16kHz 16-bit mono
                        for i in range(0, len(pcm), chunk):
                            await grok.append_audio(pcm[i:i+chunk])
                        await grok.commit_audio()
                    else:
                        await grok.send_text(user_text)
                    await grok.request_response()
                    await self._consume_response(grok, label=label, turn_index=idx + 1, started=started)

                # optional interruption test
                if turn.get("interrupt"):
                    await grok.cancel_response()
                    async with session_scope() as db:
                        await self._record_turn(db, kind="note", label=f"{label}:interrupt", context={"interrupted": True})

                # small pause to let server settle
                await asyncio.sleep(float(turn.get("pause_s") or 0.5))

            # final wait for any trailing events
            await asyncio.sleep(1.0)
        except Exception as exc:
            logger.exception("benchmark failed session=%s", self.session_id)
            status = "failed"
            error = str(exc)[:1000]
        finally:
            try:
                await grok.close()
            except Exception:
                pass
            ended = _utcnow()
            duration = max(0.0, time.monotonic() - started)
            async with session_scope() as db:
                row = await db.get(BenchmarkSession, self.session_id)
                summary = {
                    "totals": dict(self._totals),
                    "pricing": self.pricing.as_dict(),
                    "limits": limits.__dict__,
                    "scenario_mode": ("synthetic_audio_input" if "audio_synthetic" in scenario else "text_input"),
                    "notes": [
                        "Usage values are provider-reported when present in response.done/usage events.",
                        "Component-level breakdown (history/instructions/tools) is NOT independently reported by Grok; only total input/output (and modality details when present) are provider-reported.",
                        "Text-input scenarios send user turns as text conversation items. Audio-input scenario sends deterministic synthetic PCM16 audio (not a real student recording) through input_audio_buffer.append/commit.",
                        "Output is Grok voice audio output in this realtime session; output token modality breakdown is shown only when provider reports it.",
                        "No student wallet/credits were charged. No normal lesson history was modified.",
                    ],
                }
                if row:
                    row.status = status
                    row.ended_at = ended
                    row.duration_seconds = duration
                    row.student_inputs = self._student_inputs
                    row.ai_responses = self._ai_responses
                    row.tool_calls = self._tool_calls
                    row.total_input_tokens = int(self._totals["input_tokens"])
                    row.total_output_tokens = int(self._totals["output_tokens"])
                    row.total_tokens = int(self._totals["total_tokens"])
                    row.audio_input_tokens = int(self._totals["audio_input_tokens"])
                    row.audio_output_tokens = int(self._totals["audio_output_tokens"])
                    row.text_input_tokens = int(self._totals["text_input_tokens"])
                    row.text_output_tokens = int(self._totals["text_output_tokens"])
                    row.cached_input_tokens = int(self._totals["cached_input_tokens"])
                    row.estimated_cost_usd = float(self._totals["estimated_cost_usd"])
                    row.summary = summary
                    row.error = error
        return self.session_id or ""

    async def _consume_response(self, grok: GrokSession, *, label: str, turn_index: int, started: float) -> None:
        """Consume events until response.done or timeout, handling tool calls."""
        deadline = time.monotonic() + 45.0
        pending_tool_calls: list[dict[str, Any]] = []
        saw_done = False
        while time.monotonic() < deadline and not self._stop.is_set():
            if (time.monotonic() - started) > self.limits.max_duration_seconds:
                return
            evt = None
            # drain buffered events first (GrokSession buffers during handshake)
            pending = getattr(grok, '_pending', None)
            if isinstance(pending, list) and pending:
                evt = pending.pop(0)
            else:
                try:
                    event = await asyncio.wait_for(grok._ws.recv(), timeout=5.0)  # type: ignore[attr-defined]
                except asyncio.TimeoutError:
                    # if we already saw done and no pending calls, break
                    if saw_done and not pending_tool_calls:
                        break
                    continue
                except Exception:
                    break
                if isinstance(event, (bytes, bytearray)):
                    continue
                try:
                    evt = json.loads(event)
                except Exception:
                    continue
            if not isinstance(evt, dict):
                continue
            etype = str(evt.get("type") or "")

            if etype in ("response.function_call_arguments.done",):
                call_id = str(evt.get("call_id") or evt.get("item_id") or "")
                name = str(evt.get("name") or "")
                raw_args = evt.get("arguments") or "{}"
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args if isinstance(raw_args, dict) else {})
                except Exception:
                    args = {"_raw": raw_args}
                pending_tool_calls.append({"call_id": call_id, "name": name, "args": args})
            elif etype == "response.done":
                saw_done = True
                response = evt.get("response") if isinstance(evt.get("response"), Mapping) else {}
                response_id = str(response.get("id") or evt.get("response_id") or "")
                if response_id and response_id in self._seen_response_ids:
                    continue
                if response_id:
                    self._seen_response_ids.add(response_id)
                usage_raw = response.get("usage") if isinstance(response.get("usage"), Mapping) else evt.get("usage")
                # collect function calls from response output too
                for item in (response.get("output") or []):
                    if isinstance(item, Mapping) and item.get("type") == "function_call":
                        call_id = str(item.get("call_id") or item.get("id") or "")
                        if call_id and not any(c["call_id"] == call_id for c in pending_tool_calls):
                            raw_args = item.get("arguments") or "{}"
                            try:
                                args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args if isinstance(raw_args, dict) else {})
                            except Exception:
                                args = {"_raw": raw_args}
                            pending_tool_calls.append({"call_id": call_id, "name": str(item.get("name") or ""), "args": args})

                # Record usage for THIS response first (even if it contains tool calls).
                response_status = str(response.get("status") or "")
                usage_present = isinstance(usage_raw, Mapping)
                self._ai_responses += 1
                context = {
                    "turn_index": turn_index,
                    "label": label,
                    "response_id": response_id,
                    "response_status": response_status,
                    "tool_call_count_in_response": len(pending_tool_calls),
                    "board_items_after_turn": len(self.board.items),
                    "instructions_chars": len(grok.config.instructions),
                    "tool_schema_count": len(grok.config.tools),
                    "usage_present": usage_present,
                    "conversation_history_note": "Provider-reported input_tokens include conversation history/context; per-component split only when provider returns details.",
                }
                async with session_scope() as db:
                    await self._record_turn(db, kind="response", label=label, response_id=response_id, usage_raw=usage_raw, context=context)
                    row = await db.get(BenchmarkSession, self.session_id)
                    if row:
                        row.student_inputs = self._student_inputs
                        row.ai_responses = self._ai_responses
                        row.tool_calls = self._tool_calls
                        row.total_input_tokens = int(self._totals["input_tokens"])
                        row.total_output_tokens = int(self._totals["output_tokens"])
                        row.total_tokens = int(self._totals["total_tokens"])
                        row.audio_input_tokens = int(self._totals["audio_input_tokens"])
                        row.audio_output_tokens = int(self._totals["audio_output_tokens"])
                        row.text_input_tokens = int(self._totals["text_input_tokens"])
                        row.text_output_tokens = int(self._totals["text_output_tokens"])
                        row.cached_input_tokens = int(self._totals["cached_input_tokens"])
                        row.estimated_cost_usd = float(self._totals["estimated_cost_usd"])

                # Execute tool calls (if any), then wait for continuation response.
                tool_results = []
                for call in pending_tool_calls:
                    self._tool_calls += 1
                    result = await self.board.execute(call["name"] or "UNKNOWN", call.get("args") or {})
                    tool_results.append({"call_id": call["call_id"], "name": call["name"], "result": result})
                    async with session_scope() as db:
                        await self._record_turn(db, kind="tool_call", label=f"{label}:{call['name']}", response_id=response_id,
                                                context={"name": call["name"], "args": _jsonable(call.get("args")), "result": _jsonable(result)})
                    if call.get("call_id"):
                        await grok.send_tool_output(call["call_id"], json.dumps(result), request_continuation=False)
                if pending_tool_calls:
                    await grok.request_response()
                    pending_tool_calls = []
                    saw_done = False  # wait for continuation response
                    continue
                if not tool_results:
                    break
            elif etype == "response.cancelled":
                async with session_scope() as db:
                    await self._record_turn(db, kind="note", label=f"{label}:cancelled", context={"event": _jsonable(evt)})
                break
            elif etype == "error":
                async with session_scope() as db:
                    await self._record_turn(db, kind="note", label=f"{label}:error", context={"error": _jsonable(evt)})
                # keep going; some errors are non-fatal
            # ignore audio deltas/transcripts for storage (too large)


def _synthetic_pcm16(seconds: float = 2.0, sample_rate: int = 16000) -> bytes:
    """Deterministic synthetic PCM16 voice-like audio (sine+harmonics), not a real student recording."""
    import math
    n = int(seconds * sample_rate)
    out = bytearray()
    for i in range(n):
        t = i / sample_rate
        v = 0.45 * math.sin(2 * math.pi * 220 * t) + 0.20 * math.sin(2 * math.pi * 440 * t) + 0.10 * math.sin(2 * math.pi * 880 * t)
        v *= 0.5 * (1 + 0.2 * math.sin(2 * math.pi * 3 * t))
        s = int(max(-1.0, min(1.0, v)) * 12000)
        out += int(s).to_bytes(2, "little", signed=True)
    return bytes(out)


def _scenario_turns(scenario: str) -> list[dict[str, Any]]:
    """Repeatable scripted scenarios."""
    base = [
        {"label": "intro", "text": "Hi, can you teach me what a fraction is? Use the board.", "pause_s": 1.0},
        {"label": "followup_1", "text": "Can you show a simple example on the board and explain numerator and denominator?", "pause_s": 1.0},
        {"label": "board_write", "text": "Please write the key definition on the board.", "pause_s": 1.0},
        {"label": "board_draw", "text": "Draw a simple diagram showing 1/2 and 3/4.", "pause_s": 1.5},
        {"label": "followup_2", "text": "How do I add 1/4 and 2/4? Show it step by step.", "pause_s": 1.0},
        {"label": "interruption", "text": "Wait, I have a question.", "pause_s": 0.2, "interrupt": True},
        {"label": "after_interrupt", "text": "Sorry, continue. What is 1/3 plus 1/6?", "pause_s": 1.0},
        {"label": "check_understanding", "text": "Can you quiz me with one quick question?", "pause_s": 1.0},
    ]
    if scenario == "scripted_1min":
        return [{**t, "mode": "text"} for t in base[:5]]
    if scenario == "scripted_10min":
        out = list(base)
        for i in range(12):
            out.append({"label": f"accum_{i+1}", "text": f"Follow-up {i+1}: explain another example of fractions and add it to the board. Keep it short.", "pause_s": 1.0})
        return [{**t, "mode": "text"} for t in out]
    if scenario == "scripted_long":
        out = []
        for i in range(30):
            out.append({"label": f"long_{i+1}", "text": f"Turn {i+1}: give one short fraction example and board note.", "pause_s": 0.8})
        return [{**t, "mode": "text"} for t in out]
    if scenario == "audio_synthetic_1min":
        # Real audio-input benchmark: deterministic synthetic PCM16 audio (not a real student recording).
        return [{**t, "audio": True, "audio_seconds": 2.0, "mode": "synthetic_audio_input"} for t in base[:5]]
    return [{**t, "mode": "text"} for t in base]
