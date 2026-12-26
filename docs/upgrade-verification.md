# Upgrade verification and feature map

This branch implements the forty feature areas in the 26 December 2026 blueprint. Review the code and evidence at this branch before moving the live deployment. A passing deterministic test is not a claim about provider latency, language quality or production infrastructure.

| Blueprint | Implementation area | Verification gate / limitations |
|---|---|---|
| 01–04 | AudioWorklet PCM capture, echo-aware interruption, PTT/pause settings, response & transcript identifiers | Unit fixtures and Chromium fake microphone; physical speaker, lag and multilingual turn trials still needed |
| 05–08 | Owned history restore and bounded context, confirmed memory, resume/rebuild and conversation summaries/search | Mocked persistence, user isolation, process-local resume handle + durable history fallback |
| 09–12 | Timezone-aware pending proposals, persistent inbox worker, recurrence, note CRUD and source/task links | Isolated worker tests; real notification receipt requires worker and optional push |
| 13–16 | English/Hindi/Marathi/mixed preferences, voices and speed, accessible controls and structured tool cards | Synthetic browser tests; provider voices and fluent-language review are live gates |
| 17–20 | PDF and text extraction/OCR, concept/hybrid retrieval, source-grounded model answers, optional web search and tutoring | PDF/OCR/retrieval tests with owned fixtures; real Gemini/Brave calls require configuration; broader embeddings optional |
| 21–24 | Image questions, user-selected screen snapshots, code review, interview practice | Browser screen stop/consent test, no raw frame storage; no automated repository modification or code execution, live vision requires model config |
| 25–28 | Calendar availability/event previews, email drafts, durable workflows/receipt validation | Mocked provider acceptance/failure/retry/ownership tests; no real messages/events sent; provider consent separate from sign-in |
| 29–32 | Opt-in briefing, projects/tasks, specialized assistant modes, foreground wake phrase | Worker and UI fixtures; background/locked-screen listening not supported, wake is opt-in |
| 33–36 | PWA support/push, bounded reconnect/backpressure, local-only offline content/drafts, device & data controls | Browser and isolated Mongo tests; offline cloud voice unsupported, actual push permissions required |
| 37–40 | Quality metrics, shared quotas and leases, worker health/readiness, deterministic tests and browser drills | Mocked counters & failure fixtures; no live p95 latency or spend claims, deployed worker must be separately configured |

## Run before promoting

```bash
pip install -r requirements-dev.txt
python -m compileall -q app
pytest -m 'not integration'
node --test tests/*.test.mjs
```

Browser smoke scripts under `tests/browser/` use fake microphone, screen and provider fixtures to avoid real user data and spending. A browser installed on the test machine is required; consult each script for its invocation and optional `CHROMIUM_PATH`. Browser support and OS permissions vary. The integrated assistant needs an isolated MongoDB deployment, a valid Gemini model/key, and the worker for full live evaluation. Enable OAuth, push and web research separately only if needed. Keep test credentials out of logs and Git.

## Live release gate (not run during implementation)

1. In two isolated accounts, speak, interrupt, switch language and resume/reload. Record p50/p95 first-audio and interruption-to-silence measurements. Compare before/after with the same device and network. Verify no echo triggers and no duplicate actions.
2. Upload text and scanned study PDFs. Check 20 questions including 5 absent answers; open every actual citation. Confirm note edits and document deletion update search; no second-user access.
3. Run/restart worker and deliver test reminders; verify cancellation, recurrence, in-app receipt and optional opt-in push. Record actual worker timing. Test quiet-hour briefing on selected sources.
4. With Google **test accounts only**, verify separate OAuth grants, availability, a human-reviewed event and explicit email send to an approved address; test ambiguous provider failure and no duplicate write.
5. Throttle/disconnect; verify stale output, bounded queues and explicit text retry. Check keyboard-only, screen reader, Android/iOS/desktop permissions, install and offline behaviors. Respect worker/hosting and provider budgets.

Do not merge/deploy based only on a green mocked test run. The published branch is a reviewable candidate for the next release, not a silently deployed change.

## Verified on the combined candidate

- 214 deterministic Python tests passed; 7 live-provider/integration tests deliberately excluded.
- All public JavaScript/MJS files passed syntax checks; 8 Node unit tests passed.
- Chromium verified fake-microphone AudioWorklet PCM capture and track release, consent-only screen snapshot transmission and stop, personal workspace note/memory/reminder/project flows, accessible mobile workspace and actual offline service-worker reload.
- The combined real application entrypoint authenticated a synthetic account into a local FastAPI/Mongo fixture, connected its WebSocket, opened the workspace, and created/read a scoped note. The integrated HTTP test used two accounts, verified route authorization and device revocation.
- No live Gemini, real Google account, external send, production database, paid worker or delivery was used. `tests/browser/integrated_fixture.py` is a mock-only backend; run with `PYTHONPATH=. .venv/bin/python tests/browser/integrated_fixture.py` and `CHROMIUM_PATH=/path/to/chromium python tests/browser/integrated_smoke.py` in the same local environment.
