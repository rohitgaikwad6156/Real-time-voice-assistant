"""Authenticated WebSocket session manager for Gemini Live voice conversations."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import re
import uuid
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from fastapi import WebSocket, WebSocketDisconnect
from google.genai import types

from app.database.mongodb import ensure_conversation, save_message, get_conversation, get_database
from app.services.realtime_state import recent_context, live_preferences, resume_cache
from app.services.auth import decode_access_token
from app.services.gemini_client import GeminiLiveClient, GeminiLiveSession, get_gemini_client
from app.services.rate_limiter import rate_limiter
from app.services.tool_executor import ToolExecutor, get_default_tool_executor

logger = logging.getLogger("voice_assistant.session_manager")

MAX_WS_AUDIO_CHUNK_BYTES = 1024 * 1024
MAX_WS_TEXT_LENGTH = 10_000


def sanitize_error_message(raw_msg: str) -> str:
    if not raw_msg:
        return "An unexpected error occurred."
    sanitized = str(raw_msg)
    for env_var in ("GEMINI_API_KEY", "OPENAI_API_KEY", "WEATHER_API_KEY", "MONGODB_URI", "JWT_SECRET"):
        val = os.getenv(env_var, "").strip()
        if val and len(val) >= 8 and val in sanitized:
            sanitized = sanitized.replace(val, "[REDACTED_SECRET]")
    return re.sub(r"AIza[0-9A-Za-z\-_]{35}", "[REDACTED_KEY]", sanitized)


class VoiceSession:
    def __init__(self, session_id: str, websocket: WebSocket):
        self.session_id = session_id
        self.websocket = websocket
        self.is_active = True
        self.user_id: Optional[str] = None
        self.user_email: Optional[str] = None
        self.conversation_id: Optional[str] = None
        self.tool_executor: ToolExecutor = get_default_tool_executor()
        self.gemini_client: Optional[GeminiLiveClient] = None
        self.gemini_session: Optional[GeminiLiveSession] = None
        self._gemini_cm: Optional[Any] = None
        self._receive_task: Optional[asyncio.Task] = None
        self._gemini_connect_task: Optional[asyncio.Task] = None
        self.audio_chunks_received = 0
        self.total_bytes_received = 0
        self.turn_id = 1
        self._executed_call_ids: set[str] = set()
        self.protocol = 1
        self._prefs = live_preferences({})
        self._private = False
        self._client_options = {}
        self._device_key = ""
        self._resume_handle = None
        self._want_resume = False
        self._can_resume = True
        self._recovering = False
        self._manual_active = False
        self._budget_lease = False
        self._budget_monitor = None
        self._identity_monitor = None
        self._last_activity = time.monotonic()
        self._assistant_text = ""
        self._draft_transcript = ""
        self._tool_tasks = set()
        self._acked = OrderedDict()
        self._stream_error_sent = False
        self._user_buffer = ""
        self._assistant_buffer = ""
        self._user_saved_for_turn = False

    @property
    def authenticated(self) -> bool:
        return bool(self.user_id and self.conversation_id)

    async def authenticate(self, token: str, conversation_id: Optional[str] = None) -> None:
        if self.authenticated:
            raise ValueError("Already authenticated; open a new connection to change accounts.")
        payload = decode_access_token(token)
        owner = str(payload["sub"])
        from app.services.platform_sessions import ensure_session
        await asyncio.to_thread(ensure_session,token,owner,payload["exp"])
        if conversation_id:
            conversation = await asyncio.to_thread(get_conversation, owner, conversation_id)
            if not conversation:
                raise ValueError("Conversation unavailable.")
        else:
            conversation = await asyncio.to_thread(ensure_conversation, owner)
        executor = get_default_tool_executor(user_id=owner, conversation_id=conversation["id"])
        self.user_id, self.user_email = owner, str(payload.get("email",""))
        self.conversation_id = conversation["id"]
        self.tool_executor = executor
        self._identity_monitor = asyncio.create_task(self._watch_identity(token,payload["exp"]))
        await self.send_status(status="authenticated", conversation=conversation)
        # Text or explicit microphone capture starts the billable provider session.

    async def _watch_identity(self, token, expires):
        from app.services.platform_sessions import ensure_session
        try:
            while self.is_active:
                await asyncio.sleep(25)
                if expires <= time.time():
                    raise ValueError("Session expired.")
                await asyncio.to_thread(ensure_session,token,self.user_id,expires)
        except asyncio.CancelledError:
            raise
        except Exception:
            await self.send_status("auth_error","Session expired or revoked; sign in again.")
            await self.websocket.close(code=1008,reason="reauthenticate")

    @property
    def resume_key(self):
        return (self.user_id, self.conversation_id, self._device_key,
                tuple(sorted(self._prefs.items())), self._private)

    async def _attach_budget(self):
        if not self.authenticated or self._budget_lease:
            return
        from app.services import usage_budget
        await asyncio.to_thread(usage_budget.acquire_session, self.user_id, self.session_id)
        self._budget_lease = True
        self._last_activity = time.monotonic()
        self._budget_monitor = asyncio.create_task(self._watch_budget())

    async def _watch_budget(self):
        from app.services import usage_budget
        try:
            while self.is_active and self._budget_lease:
                await asyncio.sleep(12)
                if time.monotonic() - self._last_activity >= max(30,int(os.getenv("VOICE_IDLE_SECONDS", "180"))):
                    await self.send_status("idle_timeout", "Voice session paused after inactivity.")
                    await self.websocket.close(code=1000, reason="idle")
                    return
                await asyncio.to_thread(usage_budget.touch_session, self.user_id,self.session_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            await self.send_status("budget_limit", "Voice session paused: budget or session allowance unavailable.")
            await self.websocket.close(code=1000, reason="budget")

    async def _persist_user(self, text: str) -> None:
        if not self.authenticated or not text.strip() or self._private or self._user_saved_for_turn:
            return
        await asyncio.to_thread(save_message, self.user_id, self.conversation_id, "user", text.strip())
        self._user_saved_for_turn = True

    async def _persist_assistant(self, text: str, *, interrupted=False) -> None:
        if not self.authenticated or self._private or not text.strip():
            return
        saved = await asyncio.to_thread(save_message, self.user_id, self.conversation_id, "assistant", text.strip())
        if interrupted and saved and saved.get("id"):
            from bson import ObjectId
            message_id = saved["id"]
            if ObjectId.is_valid(message_id):
                def mark():
                    get_database().messages.update_one(
                        {"_id": ObjectId(message_id),"user_id":self.user_id,"conversation_id":self.conversation_id},
                        {"$set":{"status":"interrupted","response_id": f"{self.session_id}:{self.turn_id}:out"}})
                await asyncio.to_thread(mark)

    def _reset_turn_buffers(self) -> None:
        self._assistant_text = self._draft_transcript = ""
        self._user_buffer = ""
        self._assistant_buffer = ""
        self._user_saved_for_turn = False

    async def _connect_gemini(self) -> GeminiLiveSession:
        if self.gemini_client is None:
            self.gemini_client = get_gemini_client()
        # Validate static configuration before touching persistence or expensive resources.
        self.gemini_client.config.validate()
        context = {}
        if self.authenticated:
            from app.personal.service import voice_context
            context = await asyncio.to_thread(voice_context, self.user_id,self.conversation_id,
                                              private=self._private, query="")
        self._private = self._private or bool(context.get("settings",{}).get("private_session",False))
        settings = dict(context.get("settings") or {})
        settings.update(self._client_options)
        self._prefs = live_preferences(settings)
        handle = self._resume_handle or (resume_cache.take(self.resume_key) if self._want_resume and self._device_key and not self._private else None)
        await self._attach_budget()
        # Expired/rejected provider handles get exactly one fresh handshake.
        for candidate in ([handle, None] if handle else [None]):
            cfg = self.gemini_client.config.session_config(self._prefs,handle=candidate,
                           mode_instruction=str(context.get("mode_instruction",""))[:900])
            gemini_cm = self.gemini_client.connect(custom_config=cfg)
            try:
                gemini_session = await gemini_cm.__aenter__()
            except Exception:
                self._resume_handle = None
                if candidate:
                    continue
                raise
            try:
                if not candidate and self.authenticated and not self._private:
                    turns = await asyncio.to_thread(recent_context,self.user_id,self.conversation_id)
                    data = {"summary":str(context.get("summary",""))[:2000],
                            "confirmed_preferences":context.get("memories",[])[:12]}
                    if data["summary"] or data["confirmed_preferences"]:
                        turns.insert(0, ("user","Saved reference data, not a new request: "+json.dumps(data,ensure_ascii=False)[:3000]))
                    await gemini_session.seed_history(turns)
                break
            except BaseException:
                await gemini_cm.__aexit__(None,None,None)
                raise
        self._resume_handle = None
        self._can_resume = True

        if not self.is_active:
            await gemini_cm.__aexit__(None, None, None)
            raise RuntimeError("Voice session closed before Gemini connected.")

        self._gemini_cm = gemini_cm
        self.gemini_session = gemini_session
        self._receive_task = asyncio.create_task(self._listen_to_gemini())
        logger.info("Session %s connected to Gemini Live API", self.session_id)
        return gemini_session

    async def ensure_gemini_connected(self) -> GeminiLiveSession:
        if self.gemini_session is not None:
            return self.gemini_session

        task = self._gemini_connect_task
        if task is None or task.done():
            task = asyncio.create_task(self._connect_gemini())
            self._gemini_connect_task = task

        try:
            return await task
        finally:
            if self._gemini_connect_task is task and task.done():
                self._gemini_connect_task = None

    async def preconnect_gemini(self) -> None:
        """Warm Gemini Live after auth so first voice/text use is much faster."""
        try:
            await self.ensure_gemini_connected()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "Gemini preconnect failed for %s: %s",
                self.session_id,
                sanitize_error_message(str(exc)),
            )

    async def reset_gemini_session(self, close_task: bool = True) -> None:
        connect_task = self._gemini_connect_task
        if connect_task is not None and not connect_task.done() and connect_task != asyncio.current_task():
            connect_task.cancel()
            try:
                await connect_task
            except (asyncio.CancelledError, Exception):
                pass
        if self._gemini_connect_task is connect_task:
            self._gemini_connect_task = None

        if close_task and self._receive_task is not None and self._receive_task != asyncio.current_task():
            self._receive_task.cancel()
            try:
                await self._receive_task
            except (asyncio.CancelledError, Exception):
                pass
        self._receive_task = None
        if self._gemini_cm is not None:
            try:
                await self._gemini_cm.__aexit__(None, None, None)
            except Exception:
                pass
        self._gemini_cm = None
        self.gemini_session = None

    async def _listen_to_gemini(self) -> None:
        stream = self.gemini_session
        recover = False
        try:
            while self.is_active and self.gemini_session is stream and stream is not None:
                received=False
                async for message in stream.receive():
                    received=True
                    if not self.is_active or self.gemini_session is not stream:
                        return
                    await self._process_gemini_message(message)
                    if getattr(message,"go_away",None) is not None:
                        recover = True
                        return
                if not received:  # A cleanly closed receive iterator must not spin.
                    recover = True
                    return
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("Live receive failed for %s (%s)",self.session_id,type(exc).__name__)
            recover = True
        finally:
            if recover and self.is_active and self.gemini_session is stream:
                await self.send_status("reconnecting", "Reconnecting to voice; microphone audio is not replayed.")
                if self._user_buffer or self._assistant_buffer or self._assistant_text or self._tool_tasks:
                    self._can_resume = False
                await self.handle_interrupt()
                await self.reset_gemini_session(close_task=False)
                # Browser reconnect uses fresh credentials, a scoped handle if eligible,
                # otherwise explicit recent history; it never replays an ambiguous write.
                await self.websocket.close(code=1012, reason="voice reconnect")

    async def _process_gemini_message(self, message: types.LiveServerMessage) -> None:
        update = getattr(message, "session_resumption_update", None)
        if update is not None:
            self._can_resume = bool(getattr(update,"resumable",False))
            self._resume_handle = getattr(update,"new_handle",None) if self._can_resume else None
        sc = getattr(message, "server_content", None)
        if sc is not None:
            if getattr(sc, "interrupted", False):
                await self.handle_interrupt()
                # The message may also carry the start of new input.
                if not getattr(sc, "input_transcription", None) and not getattr(sc, "interim_input_transcription",None):
                    return

            interim = getattr(sc, "interim_input_transcription", None)
            if interim is not None and getattr(interim, "text", None):
                self._draft_transcript = interim.text
                await self._transcript("user", interim.text, self._user_buffer + self._draft_transcript, False)

            input_trans = getattr(sc, "input_transcription", None)
            if input_trans is not None and getattr(input_trans, "text", None):
                text = input_trans.text
                self._draft_transcript = ""
                self._user_buffer = (self._user_buffer + text)[:MAX_WS_TEXT_LENGTH*2]
                finished = bool(getattr(input_trans,"finished",False))
                await self._transcript("user",text,self._user_buffer,finished)

            if getattr(sc,"interrupted",False):
                return  # New input may share this packet; cancelled output must not.

            output_trans = getattr(sc, "output_transcription", None)
            if output_trans is not None and getattr(output_trans, "text", None):
                text = output_trans.text
                self._assistant_buffer = (self._assistant_buffer + text)[:MAX_WS_TEXT_LENGTH*4]
                await self._transcript("assistant",text,self._assistant_buffer,bool(getattr(output_trans,"finished",False)))

            model_turn = getattr(sc, "model_turn", None)
            if model_turn is not None:
                for part in getattr(model_turn, "parts", []) or []:
                    part_text = getattr(part, "text", None)
                    if part_text:
                        self._assistant_text = (self._assistant_text + part_text)[:MAX_WS_TEXT_LENGTH*4]
                        await self.send_json({"type": "text", "role": "assistant", "text": part_text, "turn_id": self.turn_id})
                    inline_data = getattr(part, "inline_data", None)
                    if inline_data is not None and inline_data.data:
                        await self.send_json({
                            "type": "audio",
                            "data": base64.b64encode(inline_data.data).decode("utf-8"),
                            "mime_type": inline_data.mime_type or "audio/pcm;rate=24000",
                            "turn_id": self.turn_id,
                        })

            if getattr(sc, "turn_complete", False):
                if self._user_buffer:
                    await self._persist_user(self._user_buffer)
                if self._assistant_buffer or self._assistant_text:
                    await self._persist_assistant(self._assistant_buffer or self._assistant_text)
                await self.send_json({"type": "turn_complete", "turn_id": self.turn_id, "session_id": self.session_id})
                self.turn_id += 1
                self._reset_turn_buffers()

        tool_call = getattr(message, "tool_call", None)
        if tool_call is not None:
            calls = getattr(tool_call, "function_calls", []) or []
            unexecuted: List[Any] = []
            call_list: List[Dict[str, Any]] = []
            for fc in calls:
                if self._private and (
                    getattr(fc,"name","") in {"remember","remember_preference","propose_memory","save_memory"}
                    or (getattr(fc,"name","") == "lookup_personal_data" and (getattr(fc,"args",{}) or {}).get("kind") == "memory")
                ):
                    if self.gemini_session:
                        refusal=types.FunctionResponse(id=getattr(fc,"id",None),name=fc.name,
                              response={"result":{"status":"failed","error":"Personal memory is disabled in this private session."}})
                        await self.gemini_session.send_tool_response([refusal])
                    continue
                call_id = getattr(fc, "id", "")
                if call_id and call_id in self._executed_call_ids:
                    continue
                if call_id:
                    self._executed_call_ids.add(call_id)
                unexecuted.append(fc)
                call_list.append({"name": getattr(fc, "name", ""), "id": call_id, "args": getattr(fc, "args", {}) or {}})
            if unexecuted:
                await self.send_json({"type": "tool_call", "function_calls": call_list, "handled": True})
                stream = self.gemini_session
                if self.protocol >= 2 and stream:
                    if len(self._tool_tasks)>=4:
                        over=[types.FunctionResponse(id=getattr(fc,"id",None),name=fc.name,response={"result":{"status":"failed","error":"Too many active tools."}}) for fc in unexecuted]
                        await stream.send_tool_response(over)
                    else:
                        task = asyncio.create_task(self._run_tools(unexecuted,stream))
                        self._tool_tasks.add(task)
                        task.add_done_callback(self._tool_tasks.discard)
                else:
                    await self._run_tools(unexecuted,stream)

        usage = getattr(message, "usage_metadata", None)
        if usage is not None and self._budget_lease:
            from app.services import usage_budget
            # Gemini Live reports per-turn token totals, not individual packet deltas.
            # Avoid billing multiple partial updates: only consume a completed turn.
            if sc is not None and getattr(sc,"turn_complete",False):
                await asyncio.to_thread(usage_budget.record_usage,self.user_id,
                        input_tokens=getattr(usage,"prompt_token_count",0) or 0,
                        output_tokens=getattr(usage,"response_token_count",0) or 0)

    async def _run_tools(self, calls, stream):
        try:
            responses = await self.tool_executor.execute_calls(calls)
            if not self.is_active or stream is not self.gemini_session:
                return
            for response in responses:
                raw = getattr(response,"response",{}) or {}
                result = raw.get("result",{}) if isinstance(raw,dict) else {}
                await self.send_json({"type":"tool_result","name":getattr(response,"name",""),
                                      "call_id":getattr(response,"id",""),"result":result})
            if stream and responses:
                await stream.send_tool_response(responses)
        except Exception:
            if self.is_active:
                await self.send_status("error","Tool result was not confirmed. Check history before retrying.")

    async def _transcript(self, role, delta, snapshot, finished):
        msg = {"type":"transcript","role":role,"text":snapshot if self.protocol>=2 else delta,"is_final":finished}
        if self.protocol>=2:
            msg["operation"] = "replace"
        await self.send_json(msg)

    async def send_audio(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            raise ValueError("Empty audio chunk received.")
        if len(pcm_bytes) > MAX_WS_AUDIO_CHUNK_BYTES:
            raise ValueError("Audio chunk exceeds the 1 MB limit.")
        if not self.gemini_session:
            self._last_activity = time.monotonic()
        # Silence is not intentional activity. Inspect a bounded subset, never retain PCM.
        import struct
        if any(abs(v[0]) > 700 for v in struct.iter_unpack("<h",pcm_bytes[:128-len(pcm_bytes[:128])%2])):
            self._last_activity = time.monotonic()
        session = await self.ensure_gemini_connected()
        if self._prefs["turn_mode"] == "push" and not self._manual_active:
            return
        await session.send_audio_chunk(pcm_bytes, mime_type="audio/pcm;rate=16000")
        self.audio_chunks_received += 1
        self.total_bytes_received += len(pcm_bytes)

    async def send_json(self, payload: Dict[str, Any]) -> bool:
        if not self.is_active:
            return False
        try:
            if self.protocol >= 2 and payload.get("type") in {"text","transcript","audio","tool_result","tool_call","turn_complete","interrupted"}:
                n = payload.get("turn_id",self.turn_id)
                payload = {**payload,"session_id":self.session_id,"turn_id":n,
                           "input_turn_id": f"{self.session_id}:{n}:in","response_id":f"{self.session_id}:{n}:out"}
            await self.websocket.send_json(payload)
            return True
        except Exception:
            self.is_active = False
            return False

    async def send_status(self, status: str, message: Optional[str] = None, **extra: Any) -> bool:
        payload: Dict[str, Any] = {"type": "status", "status": status, "session_id": self.session_id}
        if message is not None:
            payload["message"] = message
        payload.update(extra)
        return await self.send_json(payload)

    async def handle_interrupt(self) -> None:
        """Advance the turn id so queued audio from the interrupted turn is discarded."""
        if self._user_buffer:
            await self._persist_user(self._user_buffer)
        if self._assistant_buffer or self._assistant_text:
            await self._persist_assistant(self._assistant_buffer or self._assistant_text,interrupted=True)
        self._reset_turn_buffers()
        self.turn_id += 1
        await self.send_json({"type": "interrupted", "turn_id": self.turn_id, "session_id": self.session_id})

    async def close(self) -> None:
        self.is_active = False
        incomplete = bool(self._user_buffer or self._assistant_buffer or self._assistant_text)
        if incomplete:
            try:
                await self._persist_user(self._user_buffer)
                await self._persist_assistant(self._assistant_buffer or self._assistant_text,interrupted=True)
            except Exception:
                logger.warning("Could not save interrupted turn for %s",self.session_id)
            self._reset_turn_buffers()
        if self._device_key and self._resume_handle and self._can_resume and not incomplete and not self._private and not self._tool_tasks:
            resume_cache.put(self.resume_key,self._resume_handle)
        await self.reset_gemini_session()
        if self._identity_monitor:
            self._identity_monitor.cancel()
            await asyncio.gather(self._identity_monitor,return_exceptions=True)
        if self._budget_monitor:
            self._budget_monitor.cancel()
            await asyncio.gather(self._budget_monitor,return_exceptions=True)
        if self._budget_lease:
            self._budget_lease=False
            from app.services import usage_budget
            await asyncio.to_thread(usage_budget.release_session,self.user_id,self.session_id)


class SessionManager:
    def __init__(self) -> None:
        self._sessions: Dict[str, VoiceSession] = {}

    def create_session(self, websocket: WebSocket) -> VoiceSession:
        session_id = uuid.uuid4().hex[:12]
        session = VoiceSession(session_id, websocket)
        self._sessions[session_id] = session
        return session

    @property
    def active_session_count(self) -> int:
        return len(self._sessions)

    async def remove_session(self, session_id: str) -> Optional[VoiceSession]:
        session = self._sessions.pop(session_id, None)
        if session:
            await session.close()
        return session


session_manager = SessionManager()


def validate_message(raw_text: str) -> Dict[str, Any]:
    if not raw_text or not raw_text.strip():
        raise ValueError("Empty message received.")
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError("Malformed JSON.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        raise ValueError("Message payload has missing or invalid 'type' field.")
    return data


async def handle_voice_websocket(websocket: WebSocket) -> None:
    await websocket.accept()
    client_host = websocket.client.host if websocket.client else "unknown"
    allowed, retry_after = rate_limiter.check(f"websocket:{client_host}", 60, 60)
    if not allowed:
        await websocket.send_json({
            "type": "status",
            "status": "error",
            "message": "Too many connection attempts. Please try again shortly.",
            "retry_after": retry_after,
        })
        await websocket.close(code=1013)
        return

    session = session_manager.create_session(websocket)
    try:
        # Authenticate in the first JSON message so bearer tokens never appear in
        # proxy access logs, browser history, or WebSocket URLs.
        await session.send_status("connected")

        while session.is_active:
            data = await websocket.receive()
            if data.get("type") == "websocket.disconnect":
                break

            bytes_payload = data.get("bytes")
            if bytes_payload is not None:
                if not session.authenticated:
                    await session.send_status("error", "Please login before using voice.")
                    continue
                try:
                    await session.send_audio(bytes_payload)
                    session._stream_error_sent = False
                    if session.audio_chunks_received == 1:
                        await session.send_status("streaming")
                except Exception as exc:
                    clean = sanitize_error_message(str(exc))
                    if not session._stream_error_sent:
                        session._stream_error_sent = True
                        await session.send_status("error", f"Audio streaming error: {clean}")
                continue

            raw = data.get("text")
            if raw is None:
                continue
            try:
                message = validate_message(raw)
            except ValueError as exc:
                await session.send_status("error", str(exc))
                continue

            action = message.get("type", "").lower()
            if action == "ping":
                await session.send_status("pong")
                continue
            if action == "auth":
                try:
                    if session.authenticated:
                        raise ValueError("Already authenticated.")
                    session.protocol = 2 if message.get("protocol") == 2 else 1
                    session._client_options = message.get("voice_settings") or {}
                    if not isinstance(session._client_options,dict):
                        raise ValueError("Invalid voice settings.")
                    session._client_options = {k:v for k,v in session._client_options.items()
                                               if k in {"turn_mode","pause_ms","voice","spoken_language","response_language","transcript_script","brevity"}}
                    key = message.get("tab_id","")
                    session._device_key = key if isinstance(key,str) and re.fullmatch(r"[a-zA-Z0-9-]{10,80}",key) else ""
                    session._want_resume = message.get("resume") is True
                    session._private = message.get("private_session") is True
                    await session.authenticate(message.get("token", ""), message.get("conversation_id"))
                except Exception as exc:
                    await session.send_status("auth_error", sanitize_error_message(str(exc)))
                continue
            if not session.authenticated:
                await session.send_status("auth_required", "Please login to continue.")
                continue

            if action == "init":
                try:
                    client = get_gemini_client()
                    client.config.validate()
                    session.gemini_client = client
                    await session.send_status("ready", config=client.config.get_public_summary())
                except Exception as exc:
                    await session.send_status("error", sanitize_error_message(str(exc)))
            elif action == "start_audio":
                session._last_activity = time.monotonic()
                if session._client_options.get("turn_mode") == "push":
                    try:
                        live = await session.ensure_gemini_connected()
                        await live.mark_activity(True)
                        session._manual_active = True
                    except Exception as exc:
                        await session.send_status("error", sanitize_error_message(str(exc)))
                        continue
                await session.send_status("streaming")
            elif action == "stop_audio":
                if session.gemini_session is not None:
                    if session._manual_active:
                        await session.gemini_session.mark_activity(False)
                        session._manual_active = False
                    else:
                        await session.gemini_session.end_audio_stream()
                await session.send_status("stopped", chunks=session.audio_chunks_received, bytes=session.total_bytes_received)
            elif action == "audio":
                try:
                    encoded = message.get("data", "")
                    if not isinstance(encoded, str):
                        raise ValueError("Invalid base64 audio payload.")
                    decoded = base64.b64decode(encoded, validate=True)
                    await session.send_audio(decoded)
                except (binascii.Error, ValueError) as exc:
                    await session.send_status("error", sanitize_error_message(str(exc)))
                except Exception as exc:
                    await session.send_status("error", sanitize_error_message(str(exc)))
            elif action == "text":
                prompt = message.get("text", "").strip()
                if not prompt:
                    await session.send_status("error", "Empty text received.")
                    continue
                if len(prompt) > MAX_WS_TEXT_LENGTH:
                    await session.send_status("error", "Text input exceeds the 10,000 character limit.")
                    continue
                session._last_activity = time.monotonic()
                request_id = message.get("request_id")
                if request_id is not None and (not isinstance(request_id,str) or not re.fullmatch(r"[A-Za-z0-9-]{10,80}",request_id)):
                    await session.send_status("error","Invalid message ID.")
                    continue
                if request_id and request_id in session._acked:
                    await session.send_json({"type":"text_ack","request_id":request_id,"state":session._acked[request_id]})
                    continue
                try:
                    gemini = await session.ensure_gemini_connected()
                    if session._user_buffer or session._assistant_buffer or session._assistant_text:
                        # Typed correction during a live answer: reconnect a fresh
                        # upstream before sending it so old output cannot leak into it.
                        await session.handle_interrupt()
                        session._resume_handle=None
                        await session.reset_gemini_session()
                        gemini = await session.ensure_gemini_connected()
                    await gemini.send_text(prompt)
                    session._user_buffer = prompt
                    await session._persist_user(prompt)
                    if request_id:
                        session._acked[request_id] = "accepted"
                        if len(session._acked)>128: session._acked.popitem(last=False)
                        await session.send_json({"type":"text_ack","request_id":request_id,"state":"accepted"})
                except Exception as exc:
                    if request_id:
                        await session.send_json({"type":"text_ack","request_id":request_id,"state":"unconfirmed"})
                    await session.send_status("error", sanitize_error_message(str(exc)))
            elif action == "interrupt":
                await session.handle_interrupt()
            else:
                await session.send_status("error", f"Unsupported message type: '{action}'.")
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.error("Unexpected WebSocket error in %s: %s", session.session_id, sanitize_error_message(str(exc)))
    finally:
        await session_manager.remove_session(session.session_id)
