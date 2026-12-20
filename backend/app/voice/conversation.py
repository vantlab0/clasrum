"""MinGPT conversation voice session bridged to Grok Live Voice.

Endpoint: ``GET /api/v1/ws/conversations/{conversation_id}/voice?token=...``

A conversation is a ``lessons`` row with ``session_metadata.conversation_kind
= "mini_gpt"``; its LangGraph thread id is the conversation id.  This module
keeps the existing conversation/notes/memory services and replaces only the
voice transport (Qwen Realtime -> Grok Live Voice).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

from fastapi import WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from app.config import Settings, get_settings
from app.conversations import voice_service as conversation_voice_service
from app.core import errors
from app.core.deps import resolve_student
from app.db.models import Lesson
from app.db.session import session_scope
from app.graph import service as graph_service
from app.graph.prompts import build_minigpt_voice_instructions
from app.graph.memory import retrieve_student_memory
from app.graph.state import teaching_state
from app.lessons.transcripts import append_transcript_entry
from app.voice.grok import (
    AUDIO_TRANSCRIPT_DONE,
    FUNCTION_CALL_DONE,
    GrokError,
    GrokSession,
    GrokSessionConfig,
    STUDENT_TRANSCRIPT_EVENTS,
)

logger = logging.getLogger(__name__)

MSG_SESSION_READY = "session.ready"
MSG_AUDIO_DELTA = "audio.delta"
MSG_AUDIO_DONE = "audio.done"
MSG_AUDIO_TRUNCATED = "audio.truncated"
MSG_TRANSCRIPT_ENTRY = "transcript.entry"
MSG_TEACHER_STATE = "teacher.state"
MSG_SESSION_INTERRUPTED = "session.interrupted"
MSG_SESSION_ENDED = "session.ended"
MSG_ERROR = "error"
MSG_PONG = "pong"

CLOSE_SUPERSEDED = 4001
CLOSE_FORBIDDEN = 4003
CLOSE_PROVIDER_UNAVAILABLE = 4010

NOTE_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "name": "note_capture",
    "description": (
        "Save a short, useful note from this voice conversation: a key fact, a "
        "definition, a step, a correction or an action item the student should "
        "keep. Only call it when the content is genuinely worth remembering."
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "required": ["title", "body"],
        "properties": {
            "title": {"type": "string", "minLength": 1, "maxLength": 200},
            "body": {"type": "string", "minLength": 1, "maxLength": 4000},
            "kind": {
                "type": "string",
                "enum": [
                    "key_fact", "definition", "step", "correction",
                    "action_item", "observation",
                ],
            },
            "concept": {"type": "string", "maxLength": 240},
        },
    },
}


async def _send_json(websocket: WebSocket, payload: dict[str, Any]) -> None:
    if getattr(websocket, "client_state", WebSocketState.CONNECTED) != WebSocketState.CONNECTED:
        return
    try:
        await websocket.send_json(payload)
    except Exception:  # pragma: no cover
        logger.debug("voice send failed", exc_info=True)


@dataclass(eq=False)
class ConversationVoiceSession:
    websocket: WebSocket
    conversation_id: str
    hub: "VoiceHub"
    settings: Settings = field(default_factory=get_settings)
    lease_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    student_id: str = ""
    student_display_name: str = ""
    grok: GrokSession | None = None
    grok_task: asyncio.Task[None] | None = None
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    active_response_id: str | None = None
    calls: dict[str, dict[str, Any]] = field(default_factory=dict)
    calls_by_item: dict[str, str] = field(default_factory=dict)
    completed_calls: set[str] = field(default_factory=set)
    tool_results: dict[str, str] = field(default_factory=dict)
    tool_tasks: set[asyncio.Task[None]] = field(default_factory=set)
    audio_sequence: int = 0
    tutor_buffer: dict[str, str] = field(default_factory=dict)

    async def run(self) -> None:
        await self.websocket.accept()
        try:
            if not await self._authenticate():
                return
            await self._supersede()
            async with self.hub.lock:
                self.hub.voice_sockets[self.conversation_id] = self
            await _send_json(
                self.websocket,
                {"type": "connected", "lease_id": self.lease_id, "lesson_id": self.conversation_id},
            )
            if not await self._connect_grok():
                return
            await self._client_loop()
        except WebSocketDisconnect:
            pass
        except Exception:  # pragma: no cover
            logger.exception("conversation voice crashed conversation=%s", self.conversation_id)
        finally:
            await self._teardown()

    async def _authenticate(self) -> bool:
        token = self.websocket.query_params.get("token")
        async with session_scope() as db:
            try:
                student = await resolve_student(db, token)
            except errors.ApiError as exc:
                await _send_json(
                    self.websocket,
                    {"type": MSG_ERROR, "code": exc.code, "message": exc.message},
                )
                await self.websocket.close(code=CLOSE_FORBIDDEN)
                return False
            try:
                await conversation_voice_service.require_conversation_owner(
                    db, self.conversation_id, student.id
                )
            except errors.ApiError as exc:
                await _send_json(
                    self.websocket,
                    {"type": MSG_ERROR, "code": exc.code, "message": exc.message},
                )
                await self.websocket.close(code=CLOSE_FORBIDDEN)
                return False
            self.student_id = student.id
            self.student_display_name = str(getattr(student, "display_name", "") or "")
        return True

    async def _supersede(self) -> None:
        async with self.hub.lock:
            old = self.hub.voice_sockets.get(self.conversation_id)
        if old is None or old is self:
            return
        try:
            await _send_json(
                old.websocket,
                {"type": MSG_SESSION_INTERRUPTED, "reason": "superseded", "at_sequence": 0},
            )
            await old.websocket.close(code=CLOSE_SUPERSEDED)
        except Exception:  # pragma: no cover
            pass
        old.closed.set()

    async def _connect_grok(self) -> bool:
        settings = self.settings
        async with session_scope() as db:
            vsession = await conversation_voice_service.create_voice_session(
                db,
                self.student_id,
                self.conversation_id,
                ws_path=f"/api/v1/ws/conversations/{self.conversation_id}/voice",
            )
            lesson = await db.get(Lesson, self.conversation_id)
            assert lesson is not None
            state = await graph_service.load_lesson_state(self.conversation_id)
            teaching = teaching_state(state) if isinstance(state, dict) else {}
            plan = (state or {}).get("plan") or {}
            memory = await retrieve_student_memory(
                db,
                student_id=self.student_id,
                subject=lesson.subject or lesson.course_title or "General Studies",
            )
            instructions = build_minigpt_voice_instructions(
                conversation_id=self.conversation_id,
                conversation_mode=vsession.conversation_mode,
                topic=vsession.topic_title or lesson.topic,
                subject=vsession.subject or lesson.subject or "General Studies",
                learning_level=lesson.learning_level,
                duration_minutes=lesson.duration_minutes,
                student_display_name=self.student_display_name,
                student_memory=memory,
                teaching_state=teaching,
                plan=plan,
                remaining_minutes=int(teaching.get("remaining_seconds") or 0) // 60,
            )
        config = GrokSessionConfig(
            instructions=instructions,
            tools=[NOTE_TOOL_SCHEMA],
            voice=settings.grok_live_voice,
            model=settings.grok_live_model,
            reasoning_effort=settings.grok_live_reasoning_effort,
            input_sample_rate=settings.grok_live_input_sample_rate,
            output_sample_rate=settings.grok_live_output_sample_rate,
            vad_silence_ms=settings.grok_live_vad_silence_ms,
            vad_threshold=settings.grok_live_vad_threshold,
            server_vad=True,
            resumption=settings.grok_live_resumption,
        )
        self.grok = GrokSession(settings, config=config)
        try:
            await asyncio.wait_for(
                self.grok.connect(),
                timeout=max(1.0, float(settings.grok_live_connect_timeout_seconds)),
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Grok voice connect failed conversation=%s", self.conversation_id)
            message = "Could not connect to the voice model."
            if isinstance(exc, GrokError):
                message += f" {exc.message}"
            await _send_json(
                self.websocket,
                {"type": MSG_ERROR, "code": "tutor_unavailable", "message": message[:400], "retryable": True},
            )
            await self.websocket.close(code=CLOSE_PROVIDER_UNAVAILABLE)
            return False
        await _send_json(
            self.websocket,
            {
                "type": MSG_SESSION_READY,
                "lesson_id": self.conversation_id,
                "student_id": self.student_id,
                "lease_id": self.lease_id,
                "conversation_id": self.conversation_id,
                "conversation_mode": vsession.conversation_mode,
                "thread_id": vsession.thread_id,
                "audio": {
                    "input_sample_rate": settings.grok_live_input_sample_rate,
                    "output_sample_rate": settings.grok_live_output_sample_rate,
                    "format": "pcm16",
                    "channels": 1,
                    "turn_detection": "server_vad",
                    "mic_locked": False,
                },
            },
        )
        await self.grok.send_text(
            "Greet the student briefly and ask what they want to explore."
        )
        await self.grok.request_response()
        self.grok_task = asyncio.create_task(self._grok_loop(), name=f"grok-voice-{self.conversation_id}")
        return True

    async def _grok_loop(self) -> None:
        grok = self.grok
        if grok is None:
            return
        try:
            async for event in grok.iterate():
                await self._handle_grok_event(event)
        except asyncio.CancelledError:
            raise
        except Exception:
            if not self.closed.is_set():
                logger.warning("Grok voice stream ended conversation=%s", self.conversation_id, exc_info=True)
                await _send_json(
                    self.websocket,
                    {"type": MSG_ERROR, "code": "tutor_unavailable", "message": "Voice connection lost.", "retryable": True},
                )

    async def _handle_grok_event(self, event: dict[str, Any]) -> None:
        etype = str(event.get("type") or "")
        if etype in {"response.audio.delta", "response.output_audio.delta"}:
            delta = event.get("delta")
            if isinstance(delta, str) and delta:
                self.audio_sequence += 1
                await _send_json(
                    self.websocket,
                    {
                        "type": MSG_AUDIO_DELTA,
                        "data": delta,
                        "sample_rate": self.settings.grok_live_output_sample_rate,
                        "response_id": event.get("response_id") or self.active_response_id,
                    },
                )
        elif etype in {"response.audio_transcript.delta", "response.output_audio_transcript.delta"}:
            await self._tutor_transcript(event, final=False)
        elif etype in AUDIO_TRANSCRIPT_DONE:
            await self._tutor_transcript(event, final=True)
        elif etype in STUDENT_TRANSCRIPT_EVENTS:
            await self._student_transcript(event)
        elif etype == "input_audio_buffer.speech_started":
            interrupt = self.active_response_id is not None
            await _send_json(
                self.websocket,
                {
                    "type": "user.speech_started",
                    "source": "grok",
                    "response_id": self.active_response_id,
                    "interrupt": interrupt,
                },
            )
            if interrupt:
                await _send_json(
                    self.websocket,
                    {"type": MSG_AUDIO_TRUNCATED, "response_id": self.active_response_id, "reason": "student_speech"},
                )
                if self.grok is not None:
                    await self.grok.cancel_response()
        elif etype == "response.created":
            response = event.get("response")
            self.active_response_id = str(
                (response or {}).get("id") if isinstance(response, Mapping) else ""
            ) or self.active_response_id
            await _send_json(
                self.websocket,
                {"type": MSG_TEACHER_STATE, "speaking": True, "listening": False, "thinking": False},
            )
        elif etype == "response.output_item.added":
            item = event.get("item")
            if isinstance(item, Mapping) and item.get("type") == "function_call":
                call_id = str(item.get("call_id") or item.get("id") or "")
                if call_id:
                    self.calls[call_id] = {
                        "name": str(item.get("name") or ""),
                        "arguments": "",
                        "response_id": str(event.get("response_id") or self.active_response_id or ""),
                    }
                    self.calls_by_item[str(item.get("id") or call_id)] = call_id
        elif etype == "response.function_call_arguments.delta":
            call_id = str(event.get("call_id") or self.calls_by_item.get(str(event.get("item_id") or ""), ""))
            if call_id in self.calls:
                self.calls[call_id]["arguments"] += str(event.get("delta") or "")
        elif etype in FUNCTION_CALL_DONE:
            await self._submit_call(event)
        elif etype == "response.done":
            response_id = str(
                ((event.get("response") or {}).get("id") if isinstance(event.get("response"), Mapping) else "")
                or event.get("response_id")
                or self.active_response_id
                or ""
            )
            await _send_json(self.websocket, {"type": MSG_AUDIO_DONE, "response_id": response_id})
            await _send_json(
                self.websocket,
                {"type": MSG_TEACHER_STATE, "speaking": False, "listening": True, "thinking": False},
            )
            if response_id == self.active_response_id:
                self.active_response_id = None
        elif etype == "error":
            error = event.get("error")
            message = str((error or {}).get("message") if isinstance(error, dict) else error or "Grok error")
            await _send_json(
                self.websocket,
                {"type": MSG_ERROR, "code": "tutor_error", "message": message[:300], "retryable": True},
            )

    async def _tutor_transcript(self, event: dict[str, Any], *, final: bool) -> None:
        response_id = str(event.get("response_id") or self.active_response_id or "")
        if final:
            text = str(event.get("transcript") or event.get("text") or "").strip()
            if not text:
                text = self.tutor_buffer.pop(response_id, "").strip()
            else:
                self.tutor_buffer.pop(response_id, None)
        else:
            text = str(event.get("delta") or "")
            if text:
                self.tutor_buffer[response_id] = self.tutor_buffer.get(response_id, "") + text
        if not text:
            return
        entry = {
            "id": uuid.uuid4().hex,
            "session_id": self.conversation_id,
            "sequence": 0,
            "speaker": "tutor",
            "text": text,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "ended_at": datetime.now(timezone.utc).isoformat(),
            "response_id": response_id or None,
            "is_final": final,
        }
        await _send_json(self.websocket, {"type": MSG_TRANSCRIPT_ENTRY, "entry": entry})
        if final:
            await self._persist("tutor", text)

    async def _student_transcript(self, event: dict[str, Any]) -> None:
        etype = str(event.get("type") or "")
        final = etype == "conversation.item.input_audio_transcription.completed"
        text = str(event.get("transcript") or event.get("text") or event.get("delta") or "").strip()
        if not text:
            return
        entry = {
            "id": uuid.uuid4().hex,
            "session_id": self.conversation_id,
            "sequence": 0,
            "speaker": "student",
            "text": text,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "ended_at": datetime.now(timezone.utc).isoformat(),
            "response_id": None,
            "is_final": final,
        }
        await _send_json(self.websocket, {"type": MSG_TRANSCRIPT_ENTRY, "entry": entry})
        if final:
            await self._persist("student", text)

    async def _persist(self, speaker: str, text: str) -> None:
        try:
            now = datetime.now(timezone.utc)
            async with session_scope() as db:
                await append_transcript_entry(
                    db, self.conversation_id, speaker, text, started_at=now, ended_at=now
                )
        except Exception:  # pragma: no cover
            logger.warning("voice transcript persist failed conversation=%s", self.conversation_id, exc_info=True)

    async def _submit_call(self, event: dict[str, Any]) -> None:
        call_id = str(event.get("call_id") or self.calls_by_item.get(str(event.get("item_id") or ""), ""))
        call = self.calls.get(call_id)
        if call is None:
            call = {"name": str(event.get("name") or ""), "arguments": "", "response_id": str(event.get("response_id") or "")}
            self.calls[call_id] = call
        if event.get("arguments"):
            call["arguments"] = str(event["arguments"])
        if event.get("name"):
            call["name"] = str(event["name"])
        if call_id in self.completed_calls:
            return
        task = asyncio.create_task(self._run_note_tool(call_id, call))
        self.tool_tasks.add(task)
        task.add_done_callback(self.tool_tasks.discard)

    async def _run_note_tool(self, call_id: str, call: dict[str, Any]) -> None:
        output = self.tool_results.get(call_id)
        if output is None:
            try:
                args = json.loads(call.get("arguments") or "{}")
                if not isinstance(args, dict):
                    args = {}
                async with session_scope() as db:
                    result = await conversation_voice_service.capture_note(
                        db,
                        conversation_id=self.conversation_id,
                        student_id=self.student_id,
                        title=str(args.get("title") or "Voice note"),
                        body=str(args.get("body") or ""),
                        kind=str(args.get("kind") or "key_fact"),
                        concept=args.get("concept"),
                    )
            except Exception as exc:
                logger.warning("note_capture failed conversation=%s", self.conversation_id, exc_info=True)
                result = {"ok": False, "error": "invalid_arguments", "message": str(exc)[:300]}
            output = json.dumps(result)[:4000]
            self.tool_results[call_id] = output
        self.completed_calls.add(call_id)
        if self.grok is not None and self.grok.is_connected:
            try:
                await self.grok.send_tool_output(call_id, output, request_continuation=False)
            except Exception:  # pragma: no cover
                pass
        # Continue once every call of this response has settled.
        response_id = str(call.get("response_id") or "")
        pending = [
            cid for cid, c in self.calls.items()
            if str(c.get("response_id") or "") == response_id and cid not in self.completed_calls
        ]
        if response_id and not pending and self.grok is not None and self.grok.is_connected:
            try:
                await self.grok.request_response()
            except Exception:  # pragma: no cover
                pass

    async def _client_loop(self) -> None:
        while not self.closed.is_set():
            message = await self.websocket.receive()
            if message.get("type") == "websocket.disconnect":
                return
            data = message.get("bytes")
            if data and self.grok is not None and self.grok.is_connected:
                try:
                    await self.grok.append_audio(data)
                except Exception:  # pragma: no cover
                    pass
                continue
            text = message.get("text")
            if not text:
                continue
            try:
                payload = json.loads(text)
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            mtype = str(payload.get("type") or "")
            if mtype == "ping":
                await _send_json(self.websocket, {"type": MSG_PONG, "t": payload.get("t")})
            elif mtype == "session.interrupt":
                if self.grok is not None:
                    await _send_json(
                        self.websocket,
                        {"type": MSG_AUDIO_TRUNCATED, "response_id": self.active_response_id, "reason": "manual"},
                    )
                    await self.grok.cancel_response()
            elif mtype == "session.end":
                return

    async def _teardown(self) -> None:
        self.closed.set()
        if self.grok_task is not None:
            self.grok_task.cancel()
            self.grok_task = None
        if self.grok is not None:
            try:
                await self.grok.close()
            except Exception:  # pragma: no cover
                pass
        async with self.hub.lock:
            if self.hub.voice_sockets.get(self.conversation_id) is self:
                self.hub.voice_sockets.pop(self.conversation_id, None)
        try:
            async with session_scope() as db:
                await conversation_voice_service.finalize_voice_session(
                    db,
                    conversation_id=self.conversation_id,
                    student_id=self.student_id,
                    reason="student",
                )
        except Exception:  # pragma: no cover
            logger.warning("voice finalize failed conversation=%s", self.conversation_id, exc_info=True)
        try:
            if getattr(self.websocket, "client_state", None) == WebSocketState.CONNECTED:
                await self.websocket.close()
        except Exception:  # pragma: no cover
            pass


class VoiceHub:
    """Backward-compatible alias; the lesson hub owns every voice registry."""

    def __new__(cls, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover
        from app.voice.lesson import LessonVoiceHub

        return LessonVoiceHub(*args, **kwargs)


__all__ = [
    "CLOSE_FORBIDDEN",
    "CLOSE_PROVIDER_UNAVAILABLE",
    "CLOSE_SUPERSEDED",
    "ConversationVoiceSession",
    "NOTE_TOOL_SCHEMA",
    "VoiceHub",
]
