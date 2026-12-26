# Personal workspace and scheduled delivery

Mount the personal API with `app.include_router(router_for(current_user))` from `app.personal.api`, and register `register_personal_tools(registry)` inside the existing tool registry. Tools require a **server-injected** user id; do not expose it to the model. The browser module `public/personal-panel.js` mounts in the platform panel, after `platform.js`.

## What is stored

- Authenticated notes, tags, source conversation and selected message IDs; Markdown export, editing and deletion.
- Extractive chat summaries (not invented transcripts), example action suggestions, bounded keyword/synonym search across owned titles and content. No model embedding service required. A proposal does not schedule a task.
- Confirmed user preferences with source, timestamp and a forget control; private memory mode prevents creation and excludes previous memories from context. It is not a promise to disable normal transcript storage.
- Projects, user-approved milestones and progress updates. An on-demand weekly recap shows recent milestones, recorded progress streak and the next open task. Four specialized modes plus General have versioned behavior and preferred tools without changing access policy.
- Reminders, recurring occurrences, daily opt-in inbox briefings, quiet hours, separately controlled sources, scheduled time and receipt records.

## Scheduling

Run a **separate persistent process**, `python -m app.personal.worker`, with the same MongoDB settings as the API. No cron in the web process. The worker checks due jobs every five seconds; `worker_health` records observed successful ticks and per-pass failures. The polling interval is not a device delivery guarantee. Multiple worker processes race safely via a compare-and-set on the owned reminder/version. The same atomic update records the in-app notification and advances the occurrence. Cancellation or editing before that write invalidates the old candidate. A notification already dispatched cannot be retracted. Offline devices can read the persistent inbox later; receipt is recorded only when the user marks an item read. If configured, the optional Web Push service sends a generic notification after in-app delivery; push is best-effort and separate from inbox success.

Enter an IANA zone in settings (default UTC). Accepts concrete ISO datetimes, e.g. `2027-01-05T17:00`, supported weekday expressions like `Monday at 7 PM`, tomorrow/today, and `in 10 minutes`. No arbitrary language/date guessing. The authenticated voice tool asks the user to review the actual local time in Personal workspace → Inbox before saving. Proposals expire after ten minutes. Daily/weekly recurrence preserves local wall time; nonexistent DST occurrences are skipped; submitting an ambiguous/nonexistent initial wall time asks for an explicit offset. Missed intervals are coalesced, not replayed. Legacy free-text reminders have **no due_at**; users must edit and confirm a time before these are dispatchable. No destructive bulk migration.

Briefings use opted-in current sources: pending tasks, calendar busy intervals (no event titles), weather for the configured city. Each has a timestamp and independent availability. A missing consent or failed source does not block remaining content. Quiet hours delay a briefing, and at most one card is created per local date. Generic reminder notifications retain the latest 60 occurrences per reminder; briefings retain the latest 35. The inbox endpoint lists at most 80 cards.

## Validate

```bash
pip install -r requirements.txt
pip install "mongomock>=4.3,<5"  # test-only
python -m pytest -q tests/test_personal_api.py tests/test_personal_time.py
node --check public/personal-panel.js
# Optional Chromium exercise using a fixture-only app and browser (requires Playwright):
CHROMIUM_PATH=/path/to/chromium PYTHON=/path/to/dev/python node tests/personal_browser_smoke.cjs
```

The deterministic suite mounts the actual FastAPI router, uses two distinct authenticated owners with a mock MongoDB, and runs the same worker tick as production. It does not prove real MongoDB failover, real device push, third-party OAuth availability, production worker uptime, or any model's speech accuracy. Measure those on an isolated deployment.

