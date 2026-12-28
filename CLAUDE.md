# FPL Mini-League Planner

A web app that gives Fantasy Premier League managers transfer plans optimized to beat **their own mini-league rivals**, with a plain-English reason for every move.

Full spec: `docs/SPEC.md`. Lessons from the old prototype: `docs/v0-lessons.md`. Screen designs: `docs/design/`.

## Working with Nikhil

- Nikhil is the PM and reviewer. He decides features; you write the code. Explain what you changed and why in plain language after each task.
- Work in the current phase only (see `docs/SPEC.md` → Phases). Don't start the next phase until its gate passes and Nikhil says go.
- Before a large change, show a short plan and wait for a yes.
- Keep commits small, one logical change each, with clear messages.

## Non-negotiable rules

1. **The solver decides, the AI explains.** Transfers, captain and lineup come only from the optimizer. The Claude API only writes explanations from numbers the solver produced. Never let an LLM pick players.
2. **Never ask for an FPL password or log in to FPL.** Only public endpoints, with team ID and league ID.
3. **No FPL calls from the browser.** All FPL requests go through the backend, cached.
4. **Be polite to the FPL API.** Set a clear User-Agent, throttle bulk calls, cache per gameweek, never fetch per-player data inside a request handler.
5. **No secrets in code or the frontend.** `ANTHROPIC_API_KEY` lives in `backend/.env` (git-ignored).
6. **Tests never hit the live API.** Use saved JSON fixtures in `backend/tests/fixtures/`.

## Stack

- `backend/`: Python 3.11+, FastAPI, httpx, pydantic, pandas/numpy, HiGHS (via `highspy`) or PuLP for the MILP, pytest. Anthropic Python SDK for explanations (phase 5).
- `frontend/`: Next.js (App Router) + TypeScript + Tailwind. Mobile-first, dark mode default. Built in phase 4.
- Hosting: frontend on Vercel (root `frontend`, env `BACKEND_URL`); backend on Render Starter via `render.yaml` (free tiers are too slow for the solver; a Docker/Hugging Face alternative is in `backend/Dockerfile`). Steps: `docs/deploy.md`.

## Layout

```
backend/
  app/
    fpl/          # API client, caching, link parsing (team/league IDs)
    model/        # expected-points model + backtest
    optimizer/    # MILP, plans, league effective ownership
    explain/      # Claude API explanations (phase 5)
    api/          # FastAPI routes
  scripts/        # CLI tools (snapshots, backtests)
  tests/
    fixtures/     # saved FPL JSON for tests
  data/cache/     # local cache, git-ignored
frontend/
docs/
```

## Commands

Fill these in as they're created, and keep them current:

- Set up backend: `cd backend && python -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt` (Windows: `.venv\Scripts\activate`)
- Run tests: `cd backend && pytest`
- Run API: `cd backend && uvicorn app.api.main:app --reload`
- Refresh test fixtures (calls the live FPL API, ~10-20 throttled requests; finished GWs come from the cache after the first run): `cd backend && python -m scripts.snapshot --team 5179483 --league 1883627`. Tests read `tests/fixtures/manifest.json`, so they follow whatever GW was snapshotted. Update `docs/fpl-api-notes.md` if field names change.
- Backtest the xPts model: `cd backend && python -m scripts.backtest` (offline from fixtures; `--live` uses the cached API; `--from 4 --to 9`). Results and method: `docs/model.md`.
- Injury news archive: `.github/workflows/archive-news.yml` runs `cd backend && python -m scripts.archive_news` every 4 hours and commits `backend/data/news/gw{N}.json` (the news managers saw before each deadline, for fair backtests). Pull before working on that folder.
- Plan backtest (what following the planner each week would have scored; ~150 cached FPL requests the first time, ~10 min): `cd backend && python -m scripts.backtest_plans --leagues 1883627 1863820 1145494 --from 5 --to 9`. Results: `docs/backtest-plans.md`.
- Transfer plans: `cd backend && python -m scripts.plan --team 5179483 --league 1883627 --strategy balanced --horizon 4 --max-hits 0` (`--offline` uses saved fixtures; strategies `protect` / `balanced` / `risky`; max hits is over the whole horizon). Method: `docs/optimizer.md`.
- Plan explanations (Claude): put `ANTHROPIC_API_KEY=...` in `backend/.env`. Preview the facts Claude gets: `cd backend && python -m scripts.explain --team 5179483 --league 1883627 --offline`; add `--call` (and drop `--offline`) for a real, billed Claude call. Method and guardrails: `docs/explanations.md`.
- Run the app locally (two terminals): `cd backend && uvicorn app.api.main:app --port 8000`, then `cd frontend && npm install && npm run dev` and open http://localhost:3000. Next.js proxies `/api/*` to the backend (`BACKEND_URL`, default http://127.0.0.1:8000).
- Frontend checks: `cd frontend && npm run typecheck && npm run build`.
- Tracking privacy check (PostHog events must carry no team/league IDs): `cd frontend && NEXT_PUBLIC_POSTHOG_KEY=phc_dummy NEXT_PUBLIC_POSTHOG_DEBUG=1 npm run build && E2E_PRIVACY=1 npx playwright test e2e/privacy.spec.ts`, then rebuild normally. Feedback and tracking setup: `docs/deploy.md`.
- Phase 8 (analysis and what-if): `GET /api/analysis`, `GET /api/analysis/explain`, `POST /api/what-if`, `GET /api/players`. Core logic in `backend/app/optimizer/analysis.py` and `whatif.py`; plan and decisions in `docs/plans/phase-8.md`.
- This week page: `GET /api/week` (top transfers, fixture ticker, flags, team of the week; no extra FPL calls), screen at `/team/[id]/week`. Plan questions: `keep=` / `ban=` on `/api/plans`, answered by templates in `frontend/components/AskPlan.tsx` (no LLM).
- Rivals tab: `GET /api/league` (projected table, what separates you from each rival), screen at `/team/[id]/rivals`. Gameweek review: `GET /api/review` (last finished gameweek against the projection made before its deadline). Captain options are part of `/api/week`. Compare players (`/team/[id]/compare`) and the deadline calendar file are frontend only.
- Phase 7 (chip planner): `GET /api/chips` (each chip left, scored for every week to the end of its window, up to 9 weeks) and `GET /api/chips/explain` (Claude's reason); page at `/team/[id]/chips`; core logic in `backend/app/optimizer/chipplan.py`. `/api/plans` also takes `bboost=` / `tcap=` (a chosen Bench Boost week builds the bench). Backtest: `cd backend && python -m scripts.backtest_chips --from 5 --to 10 --workers 4` (about 8 minutes; `--report` reprints the tables). Results and the gate: `docs/chip-planner.md`.
- Add new gameweeks to the tuning sample: `cd backend && python -m scripts.collect_managers --extend --to 16` (only the missing picks, one request a second; ~50 min for 6 weeks). Tuning: `python -m scripts.tune --from 4 --to 16 --configs base "transfer margin 1"` (results in `data/cache/tune/`; earlier runs in `tune-v1/` to `tune-v3/`). From GW11 the base replays the injury news saved before each deadline (`app/model/saved_news.py`).
- Past season (2025-26) from the public vaastav/Fantasy-Premier-League dataset (MIT; offline backtests only, never served): `cd backend && python -m scripts.history_season --download` once (~40 CSVs from GitHub, no FPL calls; `--check` rescores every match with today's rules). The planner followed from GW1 against real managers' 2025/26 season totals: `python -m scripts.backtest_season --seeds 30 --workers 10` (~40 min; `--report` reprints). Results in `data/cache/backtest-season/`; write-up in `docs/backtest-plans.md`.
- Phase 9 (drafts): saved in the browser (`frontend/lib/drafts.ts`, key `drafts:v1`); list and comparison at `/team/[id]/drafts`; each draft is re-scored through `POST /api/what-if`. Server-side saving waits for the phase 6 database.
- League preview (29 Nov 2026): `GET /api/league-preview?league=` (no team needed), shared as `/l/[league]` (page + link image in `frontend/app/l/[league]/`, fetched server-side by `frontend/lib/preview-server.ts`).
- Top-1k template: `cd backend && python -m scripts.template_snapshot` (once per GW after the deadline; ~17 min at one request a second; `--top 60` for a quick test, then delete the file). Normally run by `.github/workflows/template.yml`, which commits `backend/data/template/gw{N}.json`; the This week tab reads it (`app/fpl/template.py`).
- Usage stats go through `/rly` on our own domain (rewrites in `frontend/next.config.ts`), so ad blockers don't hide visitors.
- News panel (This week): `backend/app/news/` fetches BBC Sport's Premier League RSS (and the Guardian API if `GUARDIAN_API_KEY` is set) every 30 minutes in the background, tags players and clubs (`match.py`, strict: a surname needs its club in the same item) and `/api/week` returns `news`. Headlines with links only; the model never uses them (rule 1). Only add sources whose terms allow showing their headlines; never scrape pages. Tests use made-up feeds (`tests/test_news.py`).
- Live check after a deploy (same journey against the deployed site; may write a few Claude reasons): `cd frontend && npm run screenshots:live`.
- Screenshot journey (Playwright, phone-sized; starts both servers itself; uses live cached FPL data for team 5179483 / league 1883627): `cd frontend && npx playwright install chromium` once, then `npm run build && npm run screenshots`. Images land in `frontend/e2e/screenshots/` (git-ignored). Claude is switched off in this run (free); `E2E_CLAUDE=1 npx playwright test -g reasons` screenshots real reasons for the Balanced plans (billed the first time, then cached).

## Code style

- Type hints everywhere; pydantic models for FPL responses we depend on.
- FPL prices are integers in tenths of a million (e.g. 95 = £9.5m); keep them as ints internally, format only for display.
- Small, pure functions for model and optimizer logic so they're easy to test.
- Every model or optimizer change gets a test, including the sanity checks in `docs/SPEC.md`.
