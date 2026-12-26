# Real-Time Voice Assistant

A full-stack voice assistant built with FastAPI, Google Gemini Live, MongoDB, and the Web Audio API. The browser streams 16 kHz PCM microphone audio through an authenticated WebSocket and plays Gemini's streamed 24 kHz response.

## Deployments

- Frontend: <https://real-time-voice-assistant-lovat.vercel.app>
- Backend: <https://real-time-voice-assistant-9bh1.onrender.com>
- Health: <https://real-time-voice-assistant-9bh1.onrender.com/health>

## Features

- Real-time, bidirectional speech with interruption support
- Text input fallback over the same Gemini Live session
- Email/password and Google authentication
- Per-user conversation history, reminders, and notes in MongoDB
- Weather function calling through Open-Meteo
- Animated voice state, live waveform, transcripts, and tool activity
- JWT authentication sent as the first WebSocket message, never in its URL
- Bounded audio uploads and process-local rate limiting for costly/public entry points

## Architecture

```text
Vercel /public frontend
  -> email, Google, and history REST requests
  -> authenticated WebSocket (/ws/voice)
      -> FastAPI VoiceSession
          -> Gemini Live API
          -> weather tool (Open-Meteo)
          -> reminders and notes (MongoDB, scoped by user id)
      <- transcript, audio, tool, and lifecycle events
```

MongoDB stores users, conversations, messages, reminders, and authenticated notes. The older SQLite module remains only as a compatibility fallback for isolated unit tests and direct local tool calls without a user id. The deprecated OpenAI REST pipeline remains available to authenticated callers at `/api/text` and `/api/voice`.

## Project layout

```text
app/
  main.py                     FastAPI routes, validation, CORS
  database/
    mongodb.py                Authenticated user data
    database.py               Legacy SQLite test/local fallback
  services/
    auth.py                   JWT and password helpers
    gemini_client.py          Gemini Live SDK wrapper
    google_oauth.py           Google ID-token verification
    rate_limiter.py           Process-local sliding-window limiter
    session_manager.py        WebSocket lifecycle and persistence
    tool_executor.py          Concurrent function dispatch
    voice_pipeline.py         Deprecated authenticated OpenAI REST flow
  tools/                      Weather, reminder, and note tools
public/                       Canonical Vercel frontend
tests/                        Unit, reliability, and opt-in integration tests
render.yaml                   Render Blueprint
vercel.json                   Vercel static deployment
```

## Local setup

Requires Python 3.11 or newer, MongoDB, and a Gemini API key.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn app.main:app --reload --port 10000
```

Serve the `public/` directory from a local static server. Local ports 8000, 10000, 3000, and 5173 are allowed by the backend CORS configuration.

## Configuration

Keep all secrets in `.env` locally and in Render environment variables in production.

| Variable | Purpose | Required |
|---|---|---|
| `GEMINI_API_KEY` | Gemini Live access | Yes |
| `GEMINI_LIVE_MODEL` | Live model override | No |
| `GEMINI_VOICE_NAME` | Spoken voice | No |
| `MONGODB_URI` | Users, history, reminders, notes | Yes |
| `MONGODB_DB_NAME` | MongoDB database name | No |
| `JWT_SECRET` | Signs access tokens | Yes |
| `JWT_EXPIRE_MINUTES` | Token lifetime | No |
| `GOOGLE_CLIENT_ID` | Google Sign-In | For Google login |
| `FRONTEND_URL` | Additional exact CORS origin | In production |
| `WEATHER_API_KEY` | Use `open-meteo` for the configured provider | Yes |
| `OPENAI_API_KEY` | Deprecated REST text/voice endpoints | Optional |

`render.yaml` declares the production variables. Values marked `sync: false` must be entered in Render and are never committed.

## API overview

Public endpoints:

- `GET /health` — lightweight liveness check
- `GET /ready` — sanitized database readiness
- `POST /api/auth/register`
- `POST /api/auth/login`
- `POST /api/auth/google`

Bearer-authenticated endpoints:

- `GET /api/auth/me`
- `GET|POST /api/conversations`
- `GET /api/conversations/{id}/messages`
- `DELETE /api/conversations/{id}/messages`
- `GET|POST /api/reminders`
- `POST /api/text` and `POST /api/voice` — deprecated OpenAI fallback
- `GET /api/audio/{filename}`

For `/ws/voice`, connect without credentials in the URL, wait for `connected`, then send:

```json
{
  "type": "auth",
  "token": "<JWT>",
  "conversation_id": "<MongoDB conversation id>"
}
```

Do not send audio or prompts until the server returns `authenticated`.

## Tests

Run deterministic tests without external services:

```powershell
pytest -m "not integration"
```

Run opt-in live API tests only with valid test credentials and isolated data:

```powershell
pytest -m integration
```

The normal suite mocks network failures and redirects legacy SQLite writes to temporary databases. `.env`, `*.db`, virtual environments, caches, and Vercel local state are ignored by Git.

## Production notes

- The included rate limiter is process-local. Use a shared gateway or Redis-backed limiter when scaling to multiple workers or instances.
- WebSocket JWTs are carried in the first message to avoid leaking them through URL logs.
- Only explicit frontend origins receive CORS access; add preview origins deliberately through configuration instead of accepting every `*.vercel.app` domain.
- Notes created before the MongoDB migration are not automatically copied from the legacy SQLite database.

## Advanced assistant upgrade (v3)

The upgraded branch extends the existing Gemini Live / FastAPI / MongoDB app with:

- AudioWorklet capture, bounded PCM queues, echo-aware interruption, turn IDs, reconnect and history restore; language, voice and turn preferences.
- Personal workspace with editable notes, explicitly confirmed memories, conversation search and summaries, reminders and recurring tasks, scheduled daily briefing, goals and mode selection.
- Knowledge studio for document/page retrieval, PDF/text upload, explicit screen snapshots/image questions, source-linked answers, study and interview exercises, and bounded GitHub code-file review.
- Separately authorized Google Calendar and Gmail actions with human preview/confirmation, persisted workflows and execution receipts; shared usage limits and usage/health endpoints.
- Accessible workspace controls, optional installable web app, browser push, foreground wake phrase, limited offline drafts/notes, device controls, and telemetry.

The existing backend and frontend remain the canonical entrypoints. Optional provider integrations must be configured separately; Google sign-in does not authorize Calendar/Gmail. The browser cannot promise background wake-word listening or offline inferencing. No raw microphone recordings are stored by the new realtime path.

### Local integrated setup

```bash
python -m venv .venv
source .venv/bin/activate     # Windows: .venv\\Scripts\\Activate.ps1
pip install -r requirements-dev.txt
# Put a real isolated MongoDB URI, JWT secret and Gemini key in a local .env.
# Load these via `uvicorn --env-file .env` or your process environment.
SERVE_FRONTEND=1 uvicorn app.main:app --env-file .env --host 127.0.0.1 --port 10000
# Open http://127.0.0.1:10000/index.html
```

For independent scheduled reminders, start `python -m app.personal.worker` with the same protected environment and database. On Render, the worker blueprint is a sample, not an automatically provisioned paid service. Push needs a browser permission and VAPID keys. A recurring reminder can be delivered to the stored inbox even if the device is offline; operating-system notification timing is not guaranteed.

See [personal workspace](docs/personal-workspace.md), [connected actions](docs/connected-actions.md), and the [upgrade verification checklist](docs/upgrade-verification.md). Set a supported, validated non-Live Gemini model for `KNOWLEDGE_TEXT_MODEL` / `KNOWLEDGE_VISION_MODEL`; without the text model document search returns excerpts rather than fabricated answers. OCR of scanned PDF pages also requires installed Tesseract language packs. Optional local sentence-transformers with an operator-provisioned model directory enable broader semantic search; no model is downloaded automatically. Web search is opt-in through `BRAVE_SEARCH_API_KEY`.

### Safety and deployment

Run all deterministic tests and the browser smoke suite before promoting. Configure independent test accounts and provider budget limits before any live Gemini, Google, or push trial. Never put OAuth credentials, VAPID private keys, or API keys in GitHub. Existing free-text reminders must be given a concrete future time before they can be delivered; no bulk rewrite is performed.
