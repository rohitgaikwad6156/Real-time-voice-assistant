"""Offline release gates for the v2 wire protocol. No provider credentials or sound device."""
import asyncio
from types import SimpleNamespace as NS
import pytest

from app.services.gemini_client import GeminiLiveConfig, GeminiLiveSession
from app.services.realtime_state import live_preferences, ResumeCache
from app.services.session_manager import VoiceSession


class Socket:
    def __init__(self): self.frames=[]
    async def send_json(self,msg): self.frames.append(msg)

def test_current_session_deltas_replace_interim_and_keep_distinct_turn_ids():
    async def run():
        ws=Socket()
        v=VoiceSession("s",ws)
        v.protocol=2
        def message(**sc): return NS(server_content=NS(**sc))
        for key,text in [("interim_input_transcription","tr"),("interim_input_transcription","tra"),
                         ("input_transcription","tree"),("input_transcription"," traversal")]:
            await v._process_gemini_message(message(**{key:NS(text=text,finished=False)}))
        assert [f["text"] for f in ws.frames]==["tr","tra","tree","tree traversal"]
        assert all(f["operation"]=="replace" and f["input_turn_id"]=="s:1:in" for f in ws.frames)
        await v._process_gemini_message(message(output_transcription=NS(text="A tree",finished=False)))
        await v._process_gemini_message(message(interrupted=True,turn_complete=True))
        await v._process_gemini_message(message(input_transcription=NS(text="Stop",finished=True)))
        assert ws.frames[-1]["input_turn_id"]=="s:2:in"
        assert v._assistant_buffer=="" and v._user_buffer=="Stop"
    asyncio.run(run())

def test_capture_config_modes_and_languages():
    p=live_preferences({"voice":"not real","spoken_language":"Marathi","response_language":"Hindi","pause_ms":1100})
    config=GeminiLiveConfig(api_key="fixture",tools=[])
    c=config.session_config(p)
    assert c.realtime_input_config.automatic_activity_detection.silence_duration_ms == 1100
    assert c.input_audio_transcription.language_codes==["mr-IN"]
    assert c.output_audio_transcription.language_codes==["hi-IN"]
    assert c.session_resumption is not None and c.context_window_compression.sliding_window is not None
    p["turn_mode"]="push"
    assert config.session_config(p,handle="opaque").session_resumption.handle=="opaque"
    assert config.session_config(p).realtime_input_config.automatic_activity_detection.disabled is True

def test_history_is_sent_silently_in_bounded_role_order():
    class Provider:
        async def send_client_content(self,**kw): self.kw=kw
    raw=Provider()
    asyncio.run(GeminiLiveSession(raw).seed_history([("user","colour?"),("model","Blue.")]))
    assert raw.kw["turn_complete"] is False
    assert [c.role for c in raw.kw["turns"]]==["user","model"]

def test_resumption_handles_are_scoped_and_single_use():
    cache=ResumeCache(limit=2)
    cache.put(("A","c","tab"),"one")
    assert cache.take(("B","c","tab")) is None
    assert cache.take(("A","c","tab"))=="one" and cache.take(("A","c","tab")) is None
    for i in range(3):cache.put(i,str(i))
    assert cache.take(0) is None
