# F18 Web app setup: React, i18n, themes

Status: **done** (2026-12-08). Requirements: R14 (and the translation and theme rules in architecture.md). Depends on F13 and F17.

## Goal

The web app's foundation, so the pages in F19 and F20 are only page work:
- the project and its tooling;
- the app shell with navigation for every section;
- light and dark themes, and English and Spanish;
- a typed REST client generated from the API;
- live events;
- the person's admin session;
- the backend serving the built app.

## Decisions

- **Stack** (architecture.md): React 18, TypeScript (strict), Vite, `react-router` for pages, `react-i18next`, `@tanstack/react-query` for server data (caching, refetch, retries), and `openapi-typescript` to generate the API types from `/api/openapi.json`, plus a small `fetch` wrapper. No UI kit: plain CSS with tokens, as in the mockups. Charts (Lightweight Charts) come in F19.
- **Own identity.** The app copies Binance's sections and rules, not its brand. It has its own name ("Paper Trading"), its own simple logo mark (text), and no Binance logo, name or brand yellow. The accent is a blue (`#4c82fb` in dark, `#2f6fe4` in light); green and red are kept for up and down.
- **Themes.** `web/src/theme/tokens.css` defines light and dark colours as CSS variables, taken from `docs/mockups/style.css` with the accent changed. The theme follows the system the first time, then the person's choice is saved in `localStorage`. A test checks that text and background tokens have a contrast of 4.5:1 or more in both themes.
- **Languages.** `en` (default) and `es`, in `web/src/i18n/{en,es}.json`. Every visible string goes through `t()`; a lint rule rejects raw text in JSX. The backend sends codes and raw values; the web app maps codes (errors, warnings, event kinds, statuses, order types) to text, and formats numbers, money, percentages and dates with `Intl` in the chosen language. A test checks both files have the same keys.
- **Shell.**
  - A left navigation with: Markets, Spot, Wallet, Orders, Alerts, Strategies, Runs, Compare, Live, Data and Settings. Futures and Bots are shown disabled with "later".
  - A top bar with the stream status, the theme and language switches, and the admin state.
  - Each page is a placeholder with its title until F19 and F20.
- **API client.** `npm run api:types` regenerates `web/src/api/schema.d.ts` from a running backend, or from a saved `openapi.json`. The generated file is committed, so the build needs no backend. Errors keep the backend's `{code, message, hint, details}`; the UI shows the translated code text, with the message and hint as details.
- **Admin session.** The person opens the startup link (`/?token=...`), the backend sets the cookie and redirects (F13), and the UI shows "admin" in the top bar. Admin-only controls are hidden or disabled without it: `GET /api/settings` tells whether the cookie is valid. This needs a small backend addition, `admin: bool` in the settings response, based on the cookie only, never on the token.
- **Live events.** One `EventSource` on `/api/events/stream`, shared by the app, with reconnect and `Last-Event-ID`. It invalidates the affected react-query caches (orders, wallet, live runs) and keeps the last 100 events in memory for the Alerts page and the top bar. Browser notifications: the person turns them on in Settings (permission prompt); notifying kinds follow the F17 rule.
- **Served by the backend.** `npm run build` writes `web/dist/`. FastAPI serves it at `/`, with a fallback to `index.html` for page routes. Hashed assets are cached for a year; `index.html` is not cached. `/api`, `/mcp` and `/health` are untouched. In development, `npm run dev` proxies `/api` to `http://127.0.0.1:8710`. Docker packaging is F29.
- **Quality gates for the web:** `npm run lint` (ESLint and the i18n rule), `npm run typecheck`, `npm run test` (Vitest and Testing Library), `npm run build`, and one Playwright smoke test against the real backend serving the build (`npm run e2e`).

## Files

```
web/package.json, package-lock.json, vite.config.ts, tsconfig*.json, eslint.config.js, index.html
web/src/main.tsx, App.tsx, routes.tsx
web/src/theme/tokens.css, theme.ts
web/src/i18n/index.ts, en.json, es.json
web/src/api/schema.d.ts (generated), client.ts, errors.ts, queries.ts
web/src/live/events.ts                 # shared EventSource, cache invalidation, notifications
web/src/format/format.ts               # Intl helpers
web/src/components/Shell.tsx, Nav.tsx, TopBar.tsx, Placeholder.tsx
web/src/pages/*.tsx                    # placeholders
web/tests/*.test.ts(x), web/e2e/smoke.spec.ts
backend/src/papertrading/adapters/inbound/rest/static.py   # serve web/dist with SPA fallback and cache headers
backend/src/papertrading/adapters/inbound/rest/routes/settings.py  # + admin flag
backend/tests/adapters/rest/test_static.py
```

## Tasks

1. Builder: the web project, shell, themes, i18n, client, events, admin state, static serving, and the tests.
2. Tester: the build served by the real backend, checked in a browser (Playwright): navigation, themes, languages, admin state, live events, keyboard use.

## Acceptance criteria

- **AC1** `npm ci`, `npm run lint`, `npm run typecheck`, `npm run test` and `npm run build` pass from a clean checkout on Windows. The build is under 400 KB of gzipped JavaScript for this step.
- **AC2** With the backend running and serving `web/dist`:
  - `/` and every page route load (a deep link refresh works);
  - `/api/...` still answers JSON;
  - hashed assets have long cache headers and `index.html` has none;
  - the host and origin checks also apply to these routes.
- **AC3** Themes: switching changes all colours with no hard-coded colours left (a lint or test check); the choice survives a reload; the contrast test passes for both themes.
- **AC4** Languages: switching between English and Spanish changes all visible shell text; the key sets of `en` and `es` are equal; numbers and dates follow the language (`1,234.5` and `1.234,5`).
- **AC5** Admin: without the cookie, the top bar shows "not admin" and admin controls are disabled. After opening the startup link it shows "admin". The settings response never contains the token.
- **AC6** Live events: an event recorded in the backend shows up in the top bar within 2 s and invalidates the related query. After the backend restarts, the client reconnects and resumes without losing or repeating events.
- **AC7** Accessibility basics: everything in the shell works by keyboard with a visible focus ring; the navigation has landmarks and labels; there is no axe-core violation in the shell (Playwright plus axe).
- **AC8** All backend gates are still clean, and the web gates pass.

## Progress

- 2026-12-08: spec written. Builder started.
- 2026-12-08: built. Web: 88 Vitest tests, 8 Playwright tests, 110.9 KB of gzipped JS. Backend: 1,138 tests pass. Accepted deviations:
  - React 18.3 with react-router 7 (router 8 needs React 19);
  - Vitest 4.1 (Vitest 5 failed to install);
  - `openapi.json` is exported by `web/scripts/export-openapi.py` (no running server needed);
  - the default language is `en`;
  - the e2e backend uses a random port.
  The builder left Playwright browser processes behind; they had exited by the time the lead checked. Testers must close what they start.
- Tester started.
- Tester (17 Playwright tests, 3 backend tests). Passed:
  - all 11 routes, with reload and back/forward;
  - JSON 404s under `/api`;
  - 5 traversal encodings blocked;
  - cache headers;
  - theme following the system and persisting, with 0 off-token colours in either theme;
  - 0 English words left in Spanish;
  - the startup link: HttpOnly, SameSite, and the token dropped from the URL and history;
  - live events within 2 s, exactly once across a backend restart;
  - full keyboard use with visible focus;
  - axe: 0 violations on 12 routes in both themes.
  One finding: a wrong startup link showed a raw JSON 401 page instead of the app.
- Fix (lead): with the web app, a wrong link now redirects to `/?admin=invalid` with no cookie. The shell shows "The admin link was not valid." and removes the mark from the address bar. API-only mode keeps the JSON 401. The F13 and security tests now accept either mode, because they no longer depend on whether `web/dist` was built. 1,142 backend tests, 88 Vitest tests and 25 Playwright tests pass. Done.

## Result

**Finished:** 2026-12-08.

**How to test it:**

```
cd web
npm ci
npm run lint && npm run typecheck && npm run test && npm run build
npx playwright install chromium   # once
npm run e2e                        # smoke and tester specs against the real backend serving web/dist
uv run pytest backend/tests/adapters/rest/test_static.py backend/tests/adapters/rest/test_f18_tester.py   # from the repo root
```

Manual check: `npm run build`, start the app, and open the startup link it prints. The shell shows Admin. Switch the theme and language, then reload.

**How it was tested:**

- 88 Vitest tests:
  - the contrast of every text and background token pair in both themes;
  - no colour outside `tokens.css`;
  - equal `en` and `es` key sets;
  - `Intl` formats (`1,234.5` and `1.234,5`);
  - the event store: deduplication, cache invalidation, a 100-event cap and reconnect state;
  - the shell's language, theme and admin state.
- 25 Playwright tests in Chromium against the real backend:
  - every route, a deep-link reload, and back/forward;
  - API 404s stay JSON;
  - traversal is blocked;
  - immutable caching for assets and no-store for `index.html`;
  - computed colours all come from tokens;
  - no English is left in Spanish;
  - the admin startup link (cookie flags, token not in the URL, history or settings), and a wrong link;
  - live events within 2 s that survive a backend restart without loss or repeats;
  - keyboard and focus;
  - axe: 0 violations on 12 routes in both themes.
- 1,142 backend tests; ruff and pyright are clean. 110.9 KB of gzipped JS.

**Known limits and notes:**

- Pages are placeholders until F19 and F20; Futures and Bots are disabled.
- React 18 and react-router 7. `web/openapi.json` and `schema.d.ts` are regenerated with `npm run api:types`, which reads the exported OpenAPI file.
- `web/dist` is not committed. Without it the backend serves the API only, as before. Docker packaging (F29) will build it.
- Browser notifications need the person's permission in Settings.
