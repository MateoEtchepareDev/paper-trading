# F35 Web: Agents

Status: **done** (2026-12-08). Requirements: R14, R23 to R28 (design U23 to U27). Depends on F19, F20 and F31 to F34.

## Goal

The person can see and control everything agents do from the web app: start trade or supervisor sessions, watch decisions arrive beside the chart, read the reasoning, see the limits headroom and the cost, read the F34 report and compare, set the model connection, and pause every agent at once. No new backend logic: the pages use the existing REST routes. A small route is added only where the web needs data the API lacks (listed below).

## Decisions

- **Agents page** (`/agents`):
  - a list of sessions with kind, driver, symbols, status and pause reason, budget, equity, P&L, decisions today and last decision time, and model;
  - filters by status and kind;
  - **Start session** form for both kinds:
    - trade: symbols, budget, wake timeframe, driver, instructions, limits within their ranges;
    - supervise: allowed strategies (only qualified versions are offered, with the reason shown for the others), ranges, `min_run_hours`, `max_children`, `max_starts_per_day`;
    - the field errors come from the API codes with their hints;
  - **Pause all agents**: one button, which asks for confirmation. It pauses every running session (reason `person`) through a new `POST /api/agents/pause-all` (admin), and shows the number paused.
- **Session page** (`/agents/:id`):
  - **Header:** status and pause reason; Pause, Resume and Stop (Stop asks whether to close positions); budget, equity, P&L.
  - **Chart** (Lightweight Charts, as F19 and F20): the session's symbol, with a marker for each decision (buy, sell, start, stop, hold, no decision; colour and shape per action), and fills.
  - **Journal timeline** beside the chart:
    - each decision shows its time, action, confidence and reasoning, the linked orders or children, the refusals with their limit, the tool calls (built-in), tokens and latency, and the outcome once filled (F34: `hit_4h`, the moves, P&L);
    - clicking an entry highlights its marker, and the reverse;
    - the full briefing text opens in a dialog;
    - the timeline updates live from the F17 SSE feed (`agent_*` events), with no reload.
  - **Limits headroom:** each limit with used, left and allowed (orders this hour, daily loss left, position used, open orders, starts today, children). For admins, a Loosen action per limit (`PUT /api/agents/{id}/limits`) asks for confirmation and says it is journaled.
  - **Cost:** calls and tokens today against the caps, average latency, failures in a row.
  - **Report tab** (F34): metrics, hit rates, the calibration table, baselines, warnings in plain words, significance.
  - **Children tab** (supervisors): running and stopped children with links to their F20 live pages.
- **Compare modes** (`/agents/compare`): symbol and period pickers, then the F34 `GET /api/compare/modes` table, sortable, with "history" rows only when asked and labelled.
- **Model settings:** in Settings (F19), a Model section. It sets provider, base URL, model, API key (write-only; it shows "set" or "none" and never the key), context, temperature, timeout, concurrency and daily caps. A **Test connection** button shows latency and tool support. Admin only; others see it read-only.
- **New routes:** `POST /api/agents/pause-all` (admin), plus any missing list field, documented in the Progress section.
- **i18n:** en and es for all text; no English in Spanish; numbers and times per language. Decision reasoning is shown as the model wrote it, with no translation, and is marked `lang` unknown, not es.
- **Safety:** the model's reasoning, briefing text and tool arguments are untrusted text. They are rendered as plain text, never as HTML or markdown, and long text is clamped with "show more".

## Files

```
web/src/pages/{AgentsPage,AgentDetailPage,AgentComparePage}.tsx
web/src/components/agents/*                  # forms, timeline, headroom, cost, report, markers
web/src/pages/SettingsPage.tsx               # Model section
web/src/i18n/{en,es}.json, web/src/routes.tsx, web/openapi.json + schema.d.ts
backend: rest/routes/agents.py (pause-all), tests
web/tests/*, web/e2e/f35-*.spec.ts           # with PT_FAKE_MARKET and a scripted model (no real model)
```

## Tasks

1. Builder: the pages, routes, i18n, unit tests, and an e2e flow with the fake market and a scripted model endpoint (a tiny fake OpenAI-compatible server in the e2e setup), so that a built-in session runs in the e2e.
2. Tester: e2e on the full flow, axe, i18n, the untrusted-text rendering, live updates.

## Acceptance criteria

- **AC1** List and start: both kinds start from the form; unqualified strategies are not offered (the reason is shown); API errors show at their fields with their hints.
- **AC2** Session page: the numbers equal `GET /api/agents/{id}` (strings, formatted only); markers sit at the decision times; the timeline and the markers are linked both ways; the briefing dialog shows the stored text.
- **AC3** Live: a decision from the scripted model appears in the timeline and on the chart within 3 s, with no reload.
- **AC4** Controls: pause, resume and stop (with and without close) work and are reflected; pause-all pauses every running session and reports the count; Loosen is admin only and journaled.
- **AC5** Report and compare equal the F34 API.
- **AC6** Model settings: the key never appears in the DOM, network responses or local storage after saving; the test button shows latency and tool support from the fake server; non-admins cannot change anything.
- **AC7** Untrusted text: reasoning containing `<img src=x onerror=alert(1)>`, markdown and a 5,000-character line renders as inert plain text, clamped.
- **AC8** axe finds 0 violations on the three pages and the Model section in both themes; keyboard use works; no English in Spanish.
- **AC9** All web and backend gates pass; the gzipped JS stays under 400 KB.

## Progress

- 2026-12-08: spec written.
- 2026-12-08: built.
  - Gates: 194 web unit tests; 67 e2e (full suite, including F35 with a scripted fake model); 1,571 backend tests; lint, typecheck, ruff and pyright are clean; 226.75 KB of gzipped JS.
  - New routes: `POST /api/agents/pause-all` (admin) and `GET /api/agents/{id}/fills` (the chart's fills); `AgentOut` gains supervisor, decisions today and the last decision; `DecisionOut` gains the briefing text, tool calls, children and outcome.
  - Deviations:
    - "Stop session" label;
    - daily loss shows "left" only.
  - Not accepted: strategy qualification was reimplemented in the web from `/api/runs`; it must come from the backend's qualification (one source). This goes to the fix round.
  - The builder reported a "double-encoded" `Loading…` in en.json; the lead checked: it is the valid escape `…`, so no bug.
  Tester started.
- Tester: 22 tests (10 of 13 e2e, 9 of 9 unit).
  - Passed:
    - numbers equal the API, and timeline to marker is linked;
    - briefing dialog;
    - admin-only controls (non-admins get 401);
    - Loosen is journaled;
    - pause-all count;
    - report and compare equal the API;
    - the key is absent from the DOM, responses and storage;
    - untrusted text stays inert (`window.__pwned` undefined) and is clamped;
    - keyboard use; no English in Spanish (except "Driver").
  - Bugs:
    - **supervisors could never be started from the web**: the form asked `/api/runs` with limit 200 (max 100), got 400, and offered no version;
    - a `symbol` field error showed only as a generic notice;
    - axe found two landmarks named "Cost" on the session page;
    - `POST /decisions` returned decision_id 0 instead of the stored id;
    - a decision whose bar is not loaded was drawn on the newest bar;
    - the web qualification ignored the holdout rule.
  Fix round 1 sent: qualification moves to a backend route that uses the same code as start, with a parity test.
- Fix round 1 done:
  - `GET /api/agents/qualification` uses the Supervisor's own test, with a parity test, holdout off and on; the web copy was deleted;
  - every start error location maps to its field (16 tested);
  - "Model cost" and "Report cost" landmarks;
  - `POST /decisions` returns the stored id;
  - markers are never drawn at a wrong time;
  - reverse-link DOM hooks;
  - "Modo de control";
  - long briefing text and tool arguments are clamped.
- Fix 1b: an e2e starts a supervisor from the form with a qualified version, then checks the session page and the API.
  - It found a **product bug in F33**: with the holdout off, every real run carries the `holdout_off` notice, which qualification counted as a guard warning, so **no version could ever qualify with the holdout off**. The F33 tests missed it because their fake registry had no notices.
  - Lead fix: the holdout notices are not guard warnings in qualification (the holdout has its own rule).
  - The fake registry now gives records real-like notices, and a behavioural test covers a clean run with the `holdout_off` notice.
  - The builder also added an "Allowed strategies" card to the session page.
- Gates after the last edit: 1,576 backend tests; 221 web unit tests; 81 e2e; lint, typecheck, ruff and pyright are clean; 226.90 KB of gzipped JS. Done.

## Result

**Finished:** 2026-12-08.

**How to test it:**

```
cd web; npm run build; npx playwright test e2e/f35-agents.spec.ts e2e/f35-tester.spec.ts e2e/f35-supervisor-start.spec.ts
npx vitest run tests/agents.test.tsx tests/f35-tester.test.tsx tests/agents-start-form.test.tsx
uv run pytest backend/tests/adapters/rest/test_f35_rest.py backend/tests/application/test_f35_qualification.py
```

Manual check: open `/agents`. Start a session (trade, or supervise with a qualified version), open it, and watch decisions arrive beside the chart. In Settings, set the model and use "Test connection".

**How it was tested:**

- e2e with the fake market and a scripted fake OpenAI-compatible model:
  - a built-in session's decision appears in the timeline and on the chart within 3 s, with no reload;
  - pause, resume, stop with and without close, and pause-all;
  - a supervisor started from the form.
- Every number equals `GET /api/agents/{id}`; the report and compare equal the F34 API.
- Admin-only controls (non-admins get 401), and Loosen is journaled.
- The API key never appears in the DOM, responses or storage.
- Untrusted text (`<img onerror>`, markdown, long lines) renders inert and clamped.
- axe finds 0 violations on all agent pages in both themes; keyboard use works; no English in Spanish.

**Known limits and notes:**

- A canvas click on a marker is covered by unit tests (`decisionAtBar`), not driven in the e2e.
- Daily loss shows "left" only.
- Qualification is the backend's (`GET /api/agents/qualification`).

