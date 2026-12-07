# F18 Web app setup: React, i18n, themes

Status: todo. Requirements: R14 (and the translation and theme rules in architecture.md). Depends on F13 and F17.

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

- 2026-12-08: spec written.

## Result

_Not finished._
