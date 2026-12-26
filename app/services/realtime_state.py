"""Pure helpers and ownership-bounded persistence for live sessions."""
from __future__ import annotations

from collections import OrderedDict
import time
from typing import Any

from app.database.mongodb import get_database, get_conversation


LANGS = {"auto": [], "en": ["en-IN", "en-US"], "hi": ["hi-IN"], "mr": ["mr-IN"],
         "mixed": ["en-IN", "hi-IN", "mr-IN"]}
LANG_NAMES = {"auto": "the user's language", "en": "English", "hi": "Hindi", "mr": "Marathi",
              "mixed": "natural Marathi/Hindi-English code-switching"}
ALIASES = {"english":"en","marathi":"mr","hindi":"hi","hi-en":"mixed","mr-en":"mixed",
           "mixed-language":"mixed","marathi-english":"mixed","hindi-english":"mixed",
           "en-in":"en","hi-in":"hi","mr-in":"mr","automatic":"auto","match":"auto"}
def lang(value):
    code = str(value or "auto").lower()
    code = ALIASES.get(code, code)
    return code if code in LANGS else "auto"

def live_preferences(values):
    from app.services.gemini_client import SUPPORTED_VOICES
    v = values if isinstance(values, dict) else {}
    return {
        "spoken_language": lang(v.get("spoken_language")),
        "response_language": lang(v.get("response_language")),
        "transcript_script": v.get("transcript_script") if v.get("transcript_script") in ("latin","native","auto","devanagari") else "auto",
        "brevity": v.get("brevity") if v.get("brevity") in ("short","concise","balanced","detailed") else "balanced",
        "voice": v.get("voice") if v.get("voice") in SUPPORTED_VOICES else None,
        "turn_mode": "push" if v.get("turn_mode") == "push" else "auto",
        "pause_ms": max(200,min(3000,v["pause_ms"])) if type(v.get("pause_ms")) is int else 650,
    }

def recent_context(user_id, conversation_id, *, limit=18, budget=9000):
    if not get_conversation(user_id, conversation_id):
        return []
    rows = get_database().messages.find(
        {"user_id": user_id, "conversation_id": conversation_id},
        {"role":1,"text":1,"status":1}
    ).sort([("created_at",-1),("_id",-1)]).limit(limit)
    newest = []
    for row in rows:
        if row.get("role") not in {"user","assistant"} or not isinstance(row.get("text"),str):
            continue
        if budget <= 0:
            break
        text = row["text"].strip()[:min(2400,budget)]
        if text:
            if row.get("status") == "interrupted":
                text += " [response interrupted]"
            newest.append(("model" if row["role"]=="assistant" else "user", text))
            budget -= len(text)
    return list(reversed(newest))

class ResumeCache:
    """Process-local opaque handles; never exposed to browsers, bounded lifetime/count."""
    def __init__(self, limit=512, ttl=1800):
        self.data = OrderedDict()
        self.limit, self.ttl = limit, ttl
    def take(self, key):
        entry = self.data.pop(key, None)
        return entry[1] if entry and entry[0] > time.monotonic() else None
    def put(self, key, handle):
        if not isinstance(handle,str) or not handle or len(handle)>4096:
            return
        self.data.pop(key,None)
        self.data[key]=(time.monotonic()+self.ttl,handle)
        while len(self.data)>self.limit:
            self.data.popitem(last=False)

resume_cache = ResumeCache()
