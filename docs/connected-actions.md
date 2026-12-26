# Connected actions, workflows and service limits

## What is safe by default

Signing in with Google is not Calendar/Gmail consent. The assistant can create and
read drafts. Only a signed-in person using **Actions → review → Confirm** can
dispatch them. A note/reminder/email/event plan is sequential. Every successful
step has a durable receipt. Confirming after a partial failure skips completed
steps. Cancelling stops subsequent steps; it cannot undo an already sent email.
A Gemini prompt cannot call a confirmation tool: no such tool is registered.

Availability checks show provider-reported busy blocks and free ranges, not
invented event titles. Every event preview identifies calendar, local zone,
offsets and guests. Free/busy is a snapshot, not a reservation. A confirmed
calendar insert uses a deterministic provider event ID; a collision is not treated
as success without matching app metadata. Gmail sends exactly one submission per
dispatch. On an ambiguous response or a crash during send, it records **needs
reconciliation** rather than resending or claiming delivery. Check Gmail Sent.
A receipt confirms provider acceptance, not that a recipient read the email.

## Deployment (operator)

1. Enable Calendar API and Gmail API in your Google Cloud project; configure
   the OAuth consent screen/test users and register a Web Application client
   specifically for assistant actions. Use a separate client from sign-in.
2. Register exactly `https://YOUR-API/api/connections/google/callback` as a
   redirect. Set server-only `ACTION_GOOGLE_CLIENT_ID`,
   `ACTION_GOOGLE_CLIENT_SECRET`, `ACTION_GOOGLE_REDIRECT_URI` and
   `ACTION_TOKEN_KEY` (a Fernet key generated with
   `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`).
   Keep the key in a secret manager, not Git or the frontend. Rotating it
   requires reconnecting users unless a key migration is performed. Redact
   OAuth launch/callback query strings in proxy and application access logs.
3. Users connect only what they need: calendar free/busy, owned calendar events,
   or Gmail send. Google may require app verification before broader release.
   Each grant uses a separate one-time state, browser-bound secure cookie,
   PKCE and encrypted server-side refresh token. No contacts/inbox scope.
   Disconnect erases the local grant; upstream consent can also be removed at
   https://myaccount.google.com/permissions. An old draft cannot target a
   newly connected account without explicit refresh and review.
4. Attachments: up to four of your own uploads (PDF/text/PNG/JPEG, 1 MiB each);
   the draft lists the immutable filenames, sizes and fingerprints. Uploads
   expire after one hour. Never put tokens or files into a model prompt.
5. The API remains the web service; the optional `deploy/render.worker.example.yaml`
   is **not** auto-deployed by the primary Blueprint. Provision only after
   checking hosting costs. Use the same MongoDB database, start
   `python -m app.personal.worker`; configure push/VAPID if that separate
   feature is enabled. Point a monitor at `/ready` (API) and
   `/api/operations/worker/ready` (worker heartbeat, 503 if missing or >120s old).
   The software does not subscribe anyone to an alert service. Configure an
   alert destination explicitly. Shutdown has a 30s drain window; expired
   plan leases resume only on another human confirmation.

## Shared limits

Set `VOICE_SHARED_RATE_LIMITS=true` and `VOICE_SHARED_BUDGETS=true` when
serving multiple instances. The sample Render web configuration enables both.
The HTTP fixed-window Mongo limiter fails closed if unavailable. Each user
has a versioned usage document with expiring leases: a crash cannot leave
a slot occupied indefinitely. Per-user/day limits (UTC) and defaults:

| Environment variable | Default |
| --- | --- |
| VOICE_CONCURRENT_SESSIONS | 2 |
| VOICE_DAILY_SECONDS | 7200 |
| VOICE_DAILY_TOOL_CALLS | 300 |
| VOICE_DAILY_TOKENS | disabled (0) |
| VOICE_DAILY_COST_CENTS | disabled (0) |
| VOICE_INPUT_USD_PER_MILLION / VOICE_OUTPUT_USD_PER_MILLION | unset |

Configure cost only after checking the selected model's current rates and
whether input/output usage deltas are reported. Pricing is a configurable
estimate, not a billing cap; mixed modalities, delayed or missing counts, and
provider changes can differ from the actual bill. Also set provider billing
alerts/quotas. Use duration and concurrency caps even without token telemetry.
`GET /api/usage` shows only the signed-in user's counters. Legacy process-local
HTTP limits remain for single-instance/offline development. No raw audio,
email body or transcript is written to usage counters.

## API and offline verification

- `GET /api/connections`, `POST /api/connections/google/{cap}/authorize`,
  `DELETE /api/connections/google/{cap}`; launch the returned authorization URL.
- `POST /api/calendar/availability` with start, end, calendar and minutes.
- `POST /api/actions` with a title and one to eight typed steps, e.g.
  `{"title":"Revision","steps":[{"kind":"note","payload":{"title":"Stacks","content":"LIFO"}}]}`.
- `GET /api/actions`, `GET /api/actions/{id}`; `POST .../confirm` with
  `{"confirmed":true}`, `POST .../cancel`, or `POST .../refresh` to review a
  refreshed account on an unexecuted draft. There is no generic tool-execution
  or arbitrary-URL proxy endpoint.
- Test: install project + development requirements (mongomock 4.3.0) and run
  `pytest -q tests/test_connected_actions.py`. Tests use an in-memory Mongo
  double and mocked non-routable provider fixtures. Run separate opt-in tests
  against an isolated Mongo deployment and Google test accounts before release;
  never test live sending against a real recipient without their approval.

Primary API references: [OAuth web flow](https://developers.google.com/identity/protocols/oauth2/web-server),
[Calendar free/busy](https://developers.google.com/workspace/calendar/api/v3/reference/freebusy/query),
[event insert](https://developers.google.com/workspace/calendar/api/v3/reference/events/insert),
[Gmail send](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/send).
