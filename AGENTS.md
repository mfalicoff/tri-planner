Tri Planner is a self-hosted triathlon planner. It builds a season plan counted back from race day and solves each week as a constraint problem, fitting swim, bike and run sessions around the athlete's other activities, strength training, facility hours and the weather. One Python app: FastAPI with server-rendered pages, SQLite, and OR-Tools CP-SAT.

The code is in `src/tri_planner/`, a folder per package, in this order. A package imports only itself and the ones before it, and no modules import each other in a circle (`tests/test_import_order.py`). What a module does, with its rules and the names to look for, is in its docstring: read it first, and update it when that changes.

| Package | What it is for |
| --- | --- |
| `core/` | The settings with their defaults (`settings.py`), units, zones, the pool, days off ill or injured, words, the log rules and the encryption for secrets |
| `planning/` | The plan and the solver, without a database or a network: the season's phases and weeks (`plan.py`, `races.py`), the athlete's plans, which comes first and how they share the hours (`plans.py`, `several_plans.py`), the week as a constraint problem (`planner.py` builds the request, `week_types.py` has its types, `venues.py` where a session can happen, `options.py` each way it can with what it costs, `week_rules.py` the rules between sessions and days, `solver.py` the model), why a week is as it is (`trade_offs.py`, `dropped.py`, `planner_details.py`, `decisions.py`), the workout library (`workouts.py`), several plans in one week (`several_plans.py`), a session the athlete adds on top of the plan (`added.py`), what a planned session scores (`planned_load.py`), the plan catalogues (`catalogue.py` what they share, `running.py` the running plans), races on the way, and what a forecast, daylight, a commute or a calendar event means for the plan |
| `storage/` | The SQLite store (`store.py`), the background jobs (`jobs.py`) and their status |
| `sources/` | Data from outside, each optional: Garmin, Apple Health, MacroFactor and CSV, the athlete's own calendars, the Open-Meteo forecast, place names, course files |
| `training/` | What was done and what it means: planned against done (`matching.py`, `links.py`), training load, readiness, intervals and suggested paces, workout stats and routes, how a session felt, nutrition, the race-day plan's data |
| `replanning/` | Keeping the stored weeks solved (`service.py`): after an edit, a draft (`draft.py`), a settings change, a change to the plans (`plan_changes.py`), a sync, a calendar or a forecast; the rules that change the plan (`adaptation.py`), a change shown before it is made (`proposals.py`) and what the athlete is told (`notices.py`) |
| `sending/` | What leaves the app: workouts for the watch (intervals.icu, Garmin Connect, FIT files), the calendar feed and notifications |
| `web/` | The pages: `app.py` puts the store, jobs, sign-in and pages together (`create_app`) and has the `tri-planner` command, `*_routes.py` are the routes, `agent_*.py` what an agent reads and changes over MCP, the rest is what the pages show and the forms they read (`web/__init__.py` says which is which) |

`version.py` (what is running, shown in Settings) stays outside the packages, since a workflow imports it by that name, and counts as `core`. A new module goes into a package, never beside it.

| Path | What |
| --- | --- |
| `src/tri_planner/templates/` | The pages' HTML. `base.html` is the app chrome every signed-in page extends (header, the main tabs, then Settings: Tab reaches the tabs first) |
| `src/tri_planner/static/` | Styles, scripts and fonts. `tokens.css` and `fonts/` are copies of the design system in `docs/design/` (a test keeps them the same) and the stylesheet of every page; `app.css` adds the few shared extras, and each page has its own stylesheet (`week.css`, `season.css`, `settings.css`, `today.css`, `nutrition.css`, `health.css`, `setup.css`, `workout.css`). `week-add.js` is Add a session on the Week page's calendar. `replan-busy.js` and `replan-busy.css` hold the page while a form that re-plans waits for its answer: a new route that re-plans gets a line in the script's `ACTIONS` |
| `tests/` | pytest, in a folder per package (tests of the designs, the scripts and the order of the code at the top); `tests/rules.py` checks every hard rule on a solved week; `tests/browser/` the pages, key flows and keyboard in Chromium, Firefox and WebKit, on a desktop and a phone (an engine not installed is skipped, saying why; `tests/browser/conftest.py`); `tests/test_import_order.py` that every module is in a package and imports only point down their order, without circles |
| `scripts/design_parity.py`, `scripts/design_scenario.py`, `scripts/design_week.py` | Design parity: the app's pages, seeded with the mockups' invented data, compared with the design renders; verdicts in `docs/design/parity.json` ([docs/design/README.md](docs/design/README.md#design-parity)); the example week, solved by the scheduler with one worker and a fixed seed, that the Week designs are drawn from (`design_week.py`) |
| `.github/workflows/` | CI: `tests.yml` (lint, format check, pytest), `browsers.yml` (the browser suite, one job per engine and device, with whole-page captures as an artifact; each browser cached and its install retried), `pr-title.yml` (Conventional Commit titles, checked by `scripts/pr_title.py`), `release-please.yml` (the release pull request with the next version and `CHANGELOG.md`, from those titles; never edit the version by hand) and `design-parity.yml` (every designed screen against its render) |
| `renovate.json` | Dependency updates by Renovate, once a month on the 1st: pull requests for a person to merge, titled `chore(deps): …` |
| `docs/development/agents/` | The agent pipeline ([README](docs/development/agents/README.md)) |

The design (goals, rules, data sources, adaptation) is in the Tri Planner design doc linked from the Linear project "Tri Planner".

Running an instance (Compose, the server secret, data sources, backups, upgrades) is in [docs/self-hosting.md](docs/self-hosting.md); a change to deployment, a setting or a data source updates it.

The science behind the plan, the scheduler's rules and the nutrition targets, with sources and evidence levels, is in [docs/training-science.md](docs/training-science.md). A change to a training or nutrition rule updates that file in the same pull request.

## Commands

```bash
uv sync                                  # install
uv run tri-planner                       # run at http://127.0.0.1:8000 (TRI_PLANNER_DB, _HOST, _PORT; TRI_PLANNER_JOBS=0 turns background jobs off)
uv run pytest                            # tests (`-n auto`: one process per CPU, as CI runs them)
uv run playwright install --with-deps firefox webkit   # the browsers for tests/browser (where they run)
TRI_PLANNER_BROWSERS=webkit TRI_PLANNER_DEVICES=phone uv run pytest tests/browser   # one engine and device
uv run ruff check . && uv run ruff format --check .
```

Run the tests, lint and format check before declaring a change done. Several sessions may share a machine: run the app on a free port (`TRI_PLANNER_PORT`) and a database under your own worktree.

## Rules

- **Any athlete, any race.** Nothing about one person, one race, one weekly routine or one place is hard-coded. Race distance and date, start date, hours, other activities (hockey is only one example), facilities, units and location are settings. One athlete per instance.
- **Hard rules stay hard.** A change to the scheduler keeps every check in `tests/rules.py` passing on every week of the default season. New rules get a check there.
- **Every data source is optional.** The app works as a planner with no Garmin key, no Apple Health and no imports.
- **No real personal data** in code, fixtures, tests, logs, screenshots or pull requests: no activities, heart rate, sleep, weight, nutrition, locations or keys. Tests build synthetic data.
- **Secrets.** Keys the athlete pastes into Settings (the Garmin and intervals.icu API keys) are stored encrypted with the server secret (`TRI_PLANNER_SECRET_KEY`), shown afterwards only as their last 4 characters, and never logged, returned by a page or API, or committed. Server-side secrets (that encryption key, tokens) live in environment variables or files, never in the database or the repository.
- **Screens follow the designs** in `docs/design/` (once approved), checked by the Design parity check: a screen state that matches its render stays matching. A screen, page, dialog or state that no design covers is not built: the issue is handed over until it has one. Small additions inside a designed screen in its style (a settings field, a row, a tag) are fine.
