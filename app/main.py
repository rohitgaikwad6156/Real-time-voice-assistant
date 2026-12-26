import hashlib
import logging
import os
import re
import threading
from uuid import uuid4
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, UploadFile, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, EmailStr, Field
from pymongo.errors import DuplicateKeyError

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

from app.database.mongodb import (
    DatabaseConfigError,
    create_conversation,
    create_user,
    create_user_reminder,
    database_status,
    delete_conversation,
    delete_conversation_messages,
    get_messages,
    get_user_by_email,
    get_user_by_id,
    list_conversations,
    list_user_reminders,
    start_database_warmup,
)
from app.services.auth import create_access_token, decode_access_token, hash_password, verify_password
from app.services.google_oauth import (
    get_google_client_id,
    start_google_verification_warmup,
    verify_google_credential,
)
from app.services.rate_limiter import rate_limiter

logging.getLogger(__name__).info("Google OAuth client configured: %s", bool(get_google_client_id()))

app = FastAPI(title="AI Voice Assistant Backend", version="3.0.0")

_voice_runtime_warmup_started = False
_voice_runtime_warmup_lock = threading.Lock()


def _voice_runtime_warmup_worker() -> None:
    """Pre-import Gemini/WebSocket code after the HTTP service is already awake."""
    global _voice_runtime_warmup_started
    try:
        from app.services import session_manager as _session_manager  # noqa: F401
        logging.getLogger(__name__).info("Voice runtime warmup complete.")
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Voice runtime warmup failed: %s", type(exc).__name__
        )
    finally:
        with _voice_runtime_warmup_lock:
            _voice_runtime_warmup_started = False


def start_voice_runtime_warmup() -> None:
    """Warm the heavy Gemini voice imports without delaying /health."""
    global _voice_runtime_warmup_started

    with _voice_runtime_warmup_lock:
        if _voice_runtime_warmup_started:
            return
        _voice_runtime_warmup_started = True

    threading.Thread(
        target=_voice_runtime_warmup_worker,
        name="voice-runtime-warmup",
        daemon=True,
    ).start()

# Cold-start work runs concurrently with Uvicorn startup. Authentication requests
# can then reuse warm MongoDB and cached Google signing keys.
start_database_warmup()
start_google_verification_warmup()

ALLOWED_ORIGINS = [
    "http://localhost:8000",
    "http://127.0.0.1:8000",
    "http://localhost:10000",
    "http://127.0.0.1:10000",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "https://real-time-voice-assistant-9bh1.onrender.com",
    "https://real-time-voice-assistant-lovat.vercel.app",
    "https://preview-w2l5--real-time-voice-assistant.amplify.app",
]

custom_frontend = os.getenv("FRONTEND_URL")
if custom_frontend and custom_frontend not in ALLOWED_ORIGINS:
    ALLOWED_ORIGINS.append(custom_frontend.rstrip("/"))

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


class TextRequest(BaseModel):
    text: str = Field(min_length=1, max_length=10_000)


class RegisterRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(min_length=6, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class GoogleAuthRequest(BaseModel):
    credential: str = Field(min_length=1, max_length=10_000)


class ConversationRequest(BaseModel):
    title: Optional[str] = Field(default="New conversation", max_length=80)


class ReminderRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    remind_at: str = Field(min_length=1, max_length=200)


MAX_AUDIO_UPLOAD_BYTES = 15 * 1024 * 1024
SAFE_AUDIO_FILENAME = re.compile(r"^[0-9a-f]{32}\.mp3$")


def user_audio_dir(user_id: str) -> Path:
    # Scope artifacts by authenticated ownership, never use an untrusted path.
    return Path("data/audio") / hashlib.sha256(str(user_id).encode("utf-8")).hexdigest()


def retain_owned_audio(path: Path, user_id: str) -> Path:
    directory = user_audio_dir(user_id)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{uuid4().hex}.mp3"
    path.replace(target)
    return target


def enforce_rate_limit(request: Request, scope: str, limit: int, window_seconds: int) -> None:
    client_host = request.client.host if request.client else "unknown"
    allowed, retry_after = rate_limiter.check(f"{scope}:{client_host}", limit, window_seconds)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Please try again shortly.",
            headers={"Retry-After": str(retry_after or 1)},
        )


def build_auth_response(user, token: str):
    """Return everything the frontend needs to enter the app in one response."""
    from app.services.platform_sessions import ensure_session
    try:
        ensure_session(token, user["id"], decode_access_token(token)["exp"])
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Account or session no longer available.") from exc
    conversations = list_conversations(user["id"])
    if conversations:
        active = conversations[0]
    else:
        active = create_conversation(user["id"], "New conversation")
        conversations = [active]
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": user,
        "conversation_id": active["id"],
        "conversations": conversations,
    }


def current_user(authorization: Optional[str] = Header(default=None)):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Authentication required.")
    token = authorization.split(" ", 1)[1].strip()
    try:
        payload = decode_access_token(token)
        user = get_user_by_id(str(payload["sub"]))
    except (ValueError, RuntimeError, DatabaseConfigError) as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    if not user:
        raise HTTPException(status_code=401, detail="User account not found.")
    from app.services.platform_sessions import ensure_session
    try:
        ensure_session(token, user["id"], payload["exp"])
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Session expired or signed out.") from exc
    return user


@app.get("/")
def home():
    return {
        "status": "ok",
        "service": "Real-Time Voice Assistant Backend",
        "frontend": custom_frontend or "Vercel frontend",
        "health": "/health",
        "ready": "/ready",
        "api": "/api",
        "websocket": "/ws/voice",
    }


@app.get("/health")
def health():
    # Return immediately, but use the frontend's wake-up request to pre-import
    # the Gemini/WebSocket runtime in the background before the socket connects.
    start_voice_runtime_warmup()
    return {"status": "ok"}


@app.get("/ready")
def ready():
    db_status = database_status()
    live_ready = bool(db_status.get("connected"))
    return JSONResponse(
        status_code=200 if live_ready else 503,
        content={"status": "ok" if live_ready else "degraded", "database": db_status},
    )


@app.post("/api/auth/register")
def register(request: RegisterRequest, http_request: Request):
    enforce_rate_limit(http_request, "register", 10, 60)
    name = request.name.strip()
    password = request.password
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Name must contain at least 2 characters.")
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="Password must contain at least 6 characters.")
    try:
        if get_user_by_email(str(request.email)):
            raise HTTPException(status_code=409, detail="An account with this email already exists.")
        user = create_user(name, str(request.email), hash_password(password))
        token = create_access_token(user["id"], user["email"])
        return build_auth_response(user, token)
    except DuplicateKeyError as exc:
        raise HTTPException(status_code=409, detail="An account with this email already exists.") from exc
    except DatabaseConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/auth/login")
def login(request: LoginRequest, http_request: Request):
    enforce_rate_limit(http_request, "login", 20, 60)
    try:
        user = get_user_by_email(str(request.email), include_password=True)
    except DatabaseConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    password_hash = user.get("password_hash", "") if user else ""
    if not user or not password_hash or not verify_password(request.password, password_hash):
        raise HTTPException(status_code=401, detail="Incorrect email or password.")

    public_user = {k: v for k, v in user.items() if k != "password_hash"}
    token = create_access_token(public_user["id"], public_user["email"])
    return build_auth_response(public_user, token)


@app.get("/api/auth/google/config")
def google_auth_config():
    client_id = get_google_client_id()
    if client_id:
        # Start fetching Google's public signing keys while the user is choosing
        # an account, so the credential exchange does not pay that network cost.
        start_google_verification_warmup()
    return {
        "enabled": bool(client_id),
        "client_id": client_id or None,
    }


@app.post("/api/auth/google")
def google_login(request: GoogleAuthRequest, http_request: Request):
    enforce_rate_limit(http_request, "google-login", 20, 60)
    try:
        profile = verify_google_credential(request.credential)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    try:
        user = get_user_by_email(profile["email"])
        if not user:
            try:
                # Google-only users never need a local password. An empty hash
                # keeps password login disabled and avoids a slow bcrypt operation.
                user = create_user(
                    profile["name"],
                    profile["email"],
                    "",
                )
            except DuplicateKeyError:
                # Another request may have created the same verified email first.
                user = get_user_by_email(profile["email"])

        if not user:
            raise HTTPException(status_code=500, detail="Could not create Google account.")

        token = create_access_token(user["id"], user["email"])
        return build_auth_response(user, token)
    except DatabaseConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/auth/me")
def me(user=Depends(current_user)):
    return {"user": user}


@app.get("/api/conversations")
def conversations(user=Depends(current_user)):
    return {"conversations": list_conversations(user["id"])}


@app.post("/api/conversations")
def new_conversation(request: ConversationRequest, user=Depends(current_user)):
    return {"conversation": create_conversation(user["id"], request.title or "New conversation")}


@app.delete("/api/conversations/{conversation_id}")
def remove_conversation(conversation_id: str, user=Depends(current_user)):
    if not delete_conversation(user["id"], conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found.")

    conversations = list_conversations(user["id"])
    if not conversations:
        conversations = [create_conversation(user["id"], "New conversation")]

    return {
        "status": "ok",
        "deleted_conversation_id": conversation_id,
        "conversation_id": conversations[0]["id"],
        "conversations": conversations,
    }


@app.get("/api/conversations/{conversation_id}/messages")
def conversation_messages(conversation_id: str, user=Depends(current_user)):
    return {"messages": get_messages(user["id"], conversation_id)}


@app.delete("/api/conversations/{conversation_id}/messages")
def clear_conversation_messages(conversation_id: str, user=Depends(current_user)):
    deleted_count = delete_conversation_messages(user["id"], conversation_id)
    if deleted_count is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return {
        "status": "ok",
        "conversation_id": conversation_id,
        "deleted_count": deleted_count,
    }


@app.get("/api/reminders")
def reminders(user=Depends(current_user)):
    return {"reminders": list_user_reminders(user["id"])}


@app.post("/api/reminders")
def add_reminder(request: ReminderRequest, user=Depends(current_user)):
    if not request.title.strip() or not request.remind_at.strip():
        raise HTTPException(status_code=400, detail="Title and reminder time are required.")
    try:
        return {"reminder": create_user_reminder(user["id"], request.title, request.remind_at)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.websocket("/ws/voice")
async def voice_websocket_endpoint(websocket: WebSocket):
    # Gemini/voice dependencies are intentionally imported only when voice is
    # actually used. This keeps Render cold starts and mobile auth much faster.
    from app.services.session_manager import handle_voice_websocket
    await handle_voice_websocket(websocket)


@app.post("/api/text")
def text_pipeline(request: TextRequest, http_request: Request, user=Depends(current_user)):
    enforce_rate_limit(http_request, f"legacy-text:{user['id']}", 20, 60)
    text = request.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Please enter some text.")
    try:
        from app.services.voice_pipeline import answer_from_text, generate_speech
        answer = answer_from_text(text)
        audio = retain_owned_audio(generate_speech(answer), user["id"])
        return {"transcript": text, "answer": answer, "audio_url": f"/api/audio/{audio.name}"}
    except RuntimeError as err:
        raise HTTPException(status_code=503, detail=str(err))


@app.post("/api/voice")
async def voice_pipeline(
    http_request: Request,
    audio: UploadFile = File(...),
    user=Depends(current_user),
):
    enforce_rate_limit(http_request, f"legacy-voice:{user['id']}", 10, 60)
    if not audio.filename:
        raise HTTPException(status_code=400, detail="Audio file is required.")
    suffix = Path(audio.filename).suffix.lower()
    if suffix not in {".webm", ".wav", ".mp3", ".m4a", ".ogg"}:
        suffix = ".webm"
    temp = Path("data") / f"input-{uuid4().hex}{suffix}"
    temp.parent.mkdir(exist_ok=True)
    try:
        from app.services.voice_pipeline import answer_from_text, generate_speech, transcribe_audio
        total = 0
        with temp.open("wb") as output:
            while chunk := await audio.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_AUDIO_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="Audio upload exceeds the 15 MB limit.")
                output.write(chunk)
        transcript = transcribe_audio(temp)
        answer = answer_from_text(transcript)
        output = retain_owned_audio(generate_speech(answer), user["id"])
        return {"transcript": transcript, "answer": answer, "audio_url": f"/api/audio/{output.name}"}
    except RuntimeError as err:
        raise HTTPException(status_code=503, detail=str(err))
    finally:
        temp.unlink(missing_ok=True)


@app.get("/api/audio/{filename}")
def get_audio(filename: str, user=Depends(current_user)):
    if not SAFE_AUDIO_FILENAME.fullmatch(filename):
        raise HTTPException(status_code=404, detail="Audio not found.")
    path = user_audio_dir(user["id"]) / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail="Audio not found.")
    return FileResponse(path, media_type="audio/mpeg", filename=filename)


# Feature routers share the same authenticated ownership dependency.
from app.personal.api import router_for as personal_router
from app.routers.knowledge import make_knowledge_router
from app.routers.actions import make_action_router
from app.routers.platform import build_router as platform_router

app.include_router(personal_router(current_user))
app.include_router(make_knowledge_router(current_user))
app.include_router(make_action_router(current_user))
app.include_router(platform_router(current_user))

# Optional same-origin development frontend; keep API routing above the mount.
# Selecting this does not change deployment routing or expose generated files.
if os.getenv("SERVE_FRONTEND", "").lower() in {"1", "true", "yes"}:
    public = Path(__file__).resolve().parent.parent / "public"
    app.mount("/", StaticFiles(directory=public, html=True), name="frontend")
