# Platform features: operation and release evidence

The workspace is in the upper navigation after sign-in. Hold-to-talk uses the microphone button (pointer, Enter or Space); Alt+M mutes capture and Alt+T focuses text. Live transcript corrections and failed-action retries prepare a new message for review; they never silently rewrite history or repeat a write.

## Deployment
- Mount `app.routers.platform.build_router(current_user)`; initialize `init_indexes()` when Mongo is healthy. Allow PUT, PATCH and DELETE for the known frontend origins.
- After normal JWT verification use `ensure_session(token,user_id,expiry)` for each authenticated HTTP request and WebSocket login; periodically recheck open sockets. Issue a unique JWT ID per login. A device represents one login token, not a hardware fingerprint. DELETE /api/platform/devices/current revokes only that login.
- Worker: invoke `platform_sessions.run_retention_batch()` periodically for explicit, owner-scoped chat retention and durable account erasure. A deletion requires a fresh login plus the exact confirmation phrase and a final dialog. It immediately locks access. An idempotent second sweep handles late writes; incomplete work is retried. The notification worker and API must share Mongo. Owners should consider provider backup retention, replicas and separate disks: the worker can remove only scoped legacy files on a mounted shared volume. Operator-managed backups and already-sent messages/events are not recalled. For multi-volume deployments run owner-file deletion on each volume or move artifacts to a shared owner-scoped store.
- Opt-in push: install `pywebpush==2.5.0` on the worker and configure `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` and `VAPID_SUBJECT` on the appropriate services. Use a supported HTTPS push endpoint. A generic notification includes no transcript/note title. Browser registration is permission-gated; if absent/denied, in-app notification history is authoritative. Call `platform_push.deliver_notification(user_id, notification_id)` after a durable inbox write, and periodically `retry_pending()`. Retry attempts are leased and bounded. Push acceptance is **not** proof of device receipt; after a worker crash, the same notification tag can be retried. No exact-time or exactly-once background delivery guarantee.
- The service worker stores a fixed allow-list of public shell files, never bearer/API responses. Notes snapshots and unsent drafts are local, opt-in and owner-keyed; the browser does not replay them on reconnect. Do not use caching on a shared/untrusted device. Logout clears platform data on that device.
- Optional wake phrase requires on-device English recognition and a locally installed language pack. It is off by default, and refuses remote recognition. Hidden page, mute, or a match stops it. Wake recognition is not authentication or continuous lock-screen listening.
- Timing samples remain local unless explicitly shared and are limited to an allow-list of numeric events. The user dashboard reads only their last 200 batches over seven days. Privacy TTL indexes must be created on deployment.

## Reproduce deterministic checks

```sh
python -m pip install -r requirements.txt -r tests/platform-requirements.txt
python -m playwright install chromium
python -m pytest -q tests/test_platform_features.py
node --test tests/platform-core.test.cjs
python tests/e2e/platform_browser.py
# Optional installed browser: --chromium /path/to/chrome
```

| Scenario | Isolated evidence |
| --- | --- |
| Devices / account ownership | FastAPI + Mongo fixture: one account cannot revoke another token, export another transcript, see another user's metrics, or erase another user's files, notes, grant, budget or usage. Revoked tokens remain blocked. |
| Data deletion | Fresh-auth and exact-confirmation gates; durable two-pass cleanup covers a late write. Chat expiration defaults off and targets only the opted-in owner. |
| Push | Simulated push: opt in; deduplicate a delivered notification; retry transient failures; prune expired subscriptions. Invalid/unsupported endpoints and malformed keys rejected without contacting them. |
| Keyboard and mobile layout | Real headless Chromium at 390×844: open/close workspace by keyboard, change captions and contrast, mute, and review transcript correction without sending. Screenshot in [mobile fixture](evidence/platform-mobile-fixture.png). |
| Offline limitations | Disconnect/reconnect locally in Chromium: notes remain readable, draft remains unsent, logout clears both. Node test confirms worker doesn't intercept API, POST, authorization or external requests. |
| Output safety | Rendered harmless markup-looking text literally; duplicate tool IDs do not create another card. |
| Wake / metrics | Exact normalized phrase matcher checked against near-misses; bounded samples, nearest-rank p50/p95 and event allow-list verified. Physical speaker echo, Indian accents, device sleep, lock-screen and actual push receipts are **not** tested. |

## Real-device release gate (not claimed)
Record browser/OS, microphone and headphones/speaker, network and model version. Compare the same voice task on baseline and candidate. For 20 interruptions record correct handover, echo false-trigger count and p50/p95 stop delay; do not substitute fixture timings. Repeat on Wi-Fi and hotspot. Test screen reader, keyboard, network loss, offline reload, denied/restored permissions and language packs. Validate real iOS/Android installation and push from an isolated test subscription. Test actual VAPID, cloud provider, OAuth, physical devices and live costs only with separate credentials and explicit budget.

References: [MDN on-device recognition](https://developer.mozilla.org/en-US/docs/Web/API/SpeechRecognition/processLocally), [local language availability](https://developer.mozilla.org/en-US/docs/Web/API/SpeechRecognition/available_static), [pywebpush](https://github.com/web-push-libs/pywebpush).
