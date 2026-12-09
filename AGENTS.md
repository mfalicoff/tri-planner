Tri Planner is a self-hosted triathlon planner. It builds a season plan counted back from race day and solves each week as a constraint problem, fitting swim, bike and run sessions around the athlete's other activities, strength training, facility hours and the weather. One Python app: FastAPI with server-rendered pages, SQLite, and OR-Tools CP-SAT.

| Path | What |
| --- | --- |
| `src/tri_planner/settings.py` | Every setting the plan and the solver use (Pydantic), with defaults, including the training windows (`Routine`), the commute (`Commute`) and the migration of settings saved with three fixed slots |
| `src/tri_planner/plan.py` | Phases, weekly hours (a late start ramps up from the athlete's recent training, measured by `service.recent_volume` with other cardio at a weight, or their own figure from Settings; running ramps more slowly than the week), the taper's caps on its long sessions (`_taper_caps`: never longer than the long sessions before it) and each week's sessions |
| `src/tri_planner/races.py` | Race types (legs, sport split, phases, session library, the minimum long run, the shortest useful length of each session and the fold of one too short into the rest of its sport, `fit_sport`), race week sized from the race and the athlete's hours (`race_week_sessions`), the race estimate from the thresholds, and the goal time: its split per leg, the race-pace effort, the leg furthest behind and the realism check |
| `src/tri_planner/scheduler.py` | The weekly CP-SAT model: sessions placed in the athlete's training windows, each with a start time (several to a window, with the changeover between them), hard rules, soft-rule penalties, `explain`; tests and key intervals on fresh legs (`_fresh_legs`, `not_fresh`); no strength that loads a test's muscles on its day, switched to other muscles or dropped (`_test_day_strength`, `loads_test`, `test_drops`); long sessions in the morning and before strength (`_long_first`); nothing hard or long the day before the race rehearsal brick, and why a hard session shares a long day (`hard_with_long_note`); race week's race-pace sessions early and its openers the day before (`race_week_cost`); outdoor sessions in daylight (`day_light`); easy runs and rides on the commute (`Leg`s at fixed times and lengths, the rest in a window that day, `_commute_options`); a draft's soft pins (`pinned`, `DRAG_PIN`) and why a pin wasn't kept (`not_kept`); a missed hard session made up (`retried`) never on the long-session day or after red readiness (`recover_days`); nothing new before now on today (`opens`) nor added to a red readiness day (`red_days`); days away from home, where only what is there counts (`away`, `place_ranges`) and a session's version for them goes instead (`swaps`, `SWAP_COST`) |
| `src/tri_planner/planner.py` | Builds a week's solver request from settings, the week's edits and the previous Sunday, and picks each session's workout version for the week (`variant_of`); the part of today that is over (`opens_at`: a session already started stays, nothing new starts before now); days away from home for one week (`Away`, what's there) and the versions of sessions for them (`away_swaps`); strength's versions for a threshold test, upper body and core or lower body and core (`strength_versions`) |
| `src/tri_planner/matching.py` | Planned against done: matches synced activities to the week's sessions and other activities (done, partly done, missed, unplanned), and a done session's FIT laps to its workout's steps (`step_completion`) |
| `src/tri_planner/draft.py` | Draft weeks: what can be moved where on the Week page (drop targets with their slots and reasons, for dragging and Move…; each slot at the start the re-plan uses, outdoors in daylight; rules across days against what can't move, `Holds`), one stored draft per week re-planned around the athlete's moves, Apply (the placements become `Keep` week edits, with Undo) and Discard |
| `src/tri_planner/service.py` | Keeps stored weeks solved after edits and settings changes; the evening re-plan that moves only what the forecast forces (`weather_replan`, `forced_by_weather`); runs the adaptation rules after each sync (`adapt`) and undoes their changes (`undo`) |
| `src/tri_planner/adaptation.py` | Rules that change the plan (missed key sessions, low readiness, deep fatigue, fast ramp, under-fuelling) as pure functions returning week changes, the signals they read, and the week page's "Changes the app made" rows |
| `src/tri_planner/store.py` | SQLite storage, and the one-time move of settings, week edits and solved weeks saved with slots to training windows |
| `src/tri_planner/auth.py` | Sign-in: the password hash, the signed session cookie, cross-site checks, the trusted proxy header and `tri-planner set-password` |
| `src/tri_planner/garmin.py` | Garmin sync (Personal API): the encrypted key, the hourly job, activities with FIT files and daily HRV, sleep (with its stages), resting heart rate, body battery, stress, steps, SpO2 and VO2 max per sport |
| `src/tri_planner/readiness.py` | Daily readiness (green, yellow, red) from HRV, sleep, resting heart rate and body battery against the athlete's baselines, its reason, and the stored results the Week page dots and the Today card read; its baselines (`normal_range`, `seven_day_baseline`, `usual_sleep`) are the ones the Health page shows |
| `src/tri_planner/health.py`, `src/tri_planner/health_chart.py` | The Health page: each Garmin metric against the athlete's own range (readiness's baselines), one metric over time with training load and hard days, readiness history, and the no-Garmin state; its charts as SVG |
| `src/tri_planner/load.py` | Training load: a stress score per activity (power, pace, heart rate or perceived effort, FIT files read with `fitdecode`), and fitness, fatigue and form per day, projected from the solved weeks |
| `src/tri_planner/workouts.py` | The workout library: each session's warm-up, main set and cool-down by name, scaled to its minutes, with zone targets (swims in metres from the CSS); `describe` puts it in the athlete's watts, paces, heart rate or RPE, with each swim repeat's time and Today's one-line `summary` of the main set; each session's `purpose`, and its `variants` (other versions at the same load). Pure, so sending workouts to a watch can reuse it |
| `src/tri_planner/watch_workouts.py` | Planned swim, bike and run sessions as watch workouts: steps with a duration or distance and numeric targets (watts, heart rate, pace) from the thresholds, a brick as a ride and a run, and the intervals.icu workout text. Pure |
| `src/tri_planner/fit_workout.py` | Watch workouts as FIT workout files (the FIT SDK's `workout` and `workout_step` messages), for the Download FIT file button |
| `src/tri_planner/send_workouts.py` | Sending workouts to the Garmin watch through intervals.icu (Garmin's Personal API only reads): the encrypted intervals.icu key, the send of the next 7 days (daily at 6:00 and after every re-plan, updating moved and removing dropped workouts), Send now, the FIT download and what the pages show |
| `src/tri_planner/form_refill.py` | A rejected Settings save or Week page edit (a day's windows, Away from home, other activities, blocked time) shown again as it was posted: each field refilled, the boxes holding a change opened, and the error next to its field (`FieldError` names the field) or at the top of its section. Pure |
| `src/tri_planner/commute_view.py` | How the pages show commutes: a session's parts and what happens between them, the Week's "To work" and "Home" rows, why a commute day has no leg, and what to do on a leg. Pure |
| `src/tri_planner/today.py` | What the Today page (the home page) and the session details page show: the day's sessions with their targets, readiness, fuelling (`nutrition.py`), the forecast for outdoor sessions, tomorrow, planned against done |
| `src/tri_planner/threshold_tests.py` | Thresholds read from the latest test week's synced test activities (best 20 minutes of power, best 30 minutes of running, the 400 m and 200 m swim laps), which Settings offers to use |
| `src/tri_planner/zones.py` | Training zones from the thresholds in Settings (bike power or heart rate, run pace, swim CSS), and pace formatting |
| `src/tri_planner/load_chart.py` | The Season page's fitness, fatigue and form chart as SVG |
| `src/tri_planner/hours_chart.py` | The Season page's weekly hours chart (planned against done, each week a link) as SVG |
| `src/tri_planner/health_import.py` | Apple Health import through Health Auto Export: the token (hash only), the tolerant parser, `nutrition_days` and `POST /api/health` |
| `src/tri_planner/macrofactor.py` | MacroFactor `.xlsx` export and workout CSV upload: daily values into `nutrition_days`, workouts as strength activities with their sets, leg sets per day (`strength_days`) |
| `src/tri_planner/nutrition.py` | Nutrition: daily carbohydrate and protein targets from the planned training, fuelling during sessions (with an optional sweat test), energy balance, energy availability, the weight trend and the Nutrition page. Every figure is in its table at the top |
| `src/tri_planner/secret_box.py` | Encryption for secrets entered in Settings, with the server secret `TRI_PLANNER_SECRET_KEY` |
| `src/tri_planner/sync_status.py` | Settings' Sync status panel: each job's last and next run in words |
| `src/tri_planner/daylight.py` | Sunrise and sunset at the athlete's location, computed in the app (no network). Pure |
| `src/tri_planner/weather.py` | The Open-Meteo forecast (coordinates only, every 3 hours), penalties per forecast hour from the weather thresholds (an outdoor session takes the worst of its own hours), the week's forecast per day, and the 6 pm re-plan of the next 3 days |
| `src/tri_planner/jobs.py` | Background jobs run inside the app (syncs, the evening re-solve, sending workouts) and their JSON status at `/api/jobs`; a job can also run as soon as it is `due` |
| `src/tri_planner/app.py`, `templates/`, `static/` | Web pages. `templates/base.html` is the app chrome every signed-in page extends (header, Settings, the main tabs). `static/tokens.css` and `static/fonts/` are copies of the design system in `docs/design/` (a test keeps them the same) and the stylesheet of every page; `static/app.css` adds the few shared extras, and each page has its own stylesheet (`week.css`, `season.css`, `settings.css`, `today.css`, `nutrition.css`, `health.css`, `setup.css`) |
| `tests/` | pytest; `tests/rules.py` checks every hard rule on a solved week |
| `scripts/design_parity.py`, `scripts/design_scenario.py` | Design parity: the app's pages, seeded with the mockups' invented data, compared with the design renders; verdicts in `docs/design/parity.json` ([docs/design/README.md](docs/design/README.md#design-parity)) |
| `.github/workflows/` | CI: `tests.yml` (lint, format check, pytest), `pr-title.yml` (Conventional Commit titles, checked by `scripts/pr_title.py`) and `design-parity.yml` (every designed screen against its render) |
| `docs/development/agents/` | The agent pipeline ([README](docs/development/agents/README.md)) |

The design (goals, rules, data sources, adaptation) is in the Tri Planner design doc linked from the Linear project "Tri Planner".

Running an instance (Compose, the server secret, data sources, backups, upgrades) is in [docs/self-hosting.md](docs/self-hosting.md); a change to deployment, a setting or a data source updates it.

The science behind the plan, the scheduler's rules and the nutrition targets, with sources and evidence levels, is in [docs/training-science.md](docs/training-science.md). A change to a training or nutrition rule updates that file in the same pull request.

## Commands

```bash
uv sync                                  # install
uv run tri-planner                       # run at http://127.0.0.1:8000 (TRI_PLANNER_DB, _HOST, _PORT; TRI_PLANNER_JOBS=0 turns background jobs off)
uv run pytest                            # tests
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
