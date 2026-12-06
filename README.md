# Tri Planner

A personal planner for a half Ironman. It builds a season plan counted back from race
day and solves each week as a constraint problem, fitting triathlon sessions around
hockey, strength training, facility hours and (later) the weather.

The design is in the Tri Planner — Design doc. This first milestone covers the plan
generator, the weekly scheduler and the web screens. Garmin, Apple Health, strength
imports and weather come next.

## Run it

```bash
uv sync
uv run tri-planner            # http://127.0.0.1:8000
```

- `TRI_PLANNER_DB`: SQLite file (default `data/tri-planner.db`)
- `TRI_PLANNER_HOST`, `TRI_PLANNER_PORT`: where to listen (default `127.0.0.1:8000`)

Everything else is set in the app under **Settings**: race, weekly hours, sport split,
time slots and what is open in each, the default hockey week, strength style, outdoor
riding months, rule penalties and weather thresholds. Saving re-solves every week that
is not over yet. Each week's page can change hockey or block times for that week only.

## How it works

- `plan.py`: phases (Prep, Base, Build, Peak, Taper), weekly hours with a recovery week
  every fourth week, and each week's sessions.
- `scheduler.py`: OR-Tools CP-SAT model. Hard rules are constraints; soft rules are
  penalties; any session can be dropped at a cost equal to its priority, so a week always
  solves and lists what it gave up.
- `planner.py`: builds a week's request from settings, that week's edits and the
  previous Sunday. Days already past keep their sessions.
- `app.py`, `templates/`: FastAPI with server-rendered pages.

## Develop

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```
