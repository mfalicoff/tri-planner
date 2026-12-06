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

## Deploy

Tri Planner runs as one container. Every push to `master` publishes
`ghcr.io/mfalicoff/tri-planner:latest` (and a `sha-<commit>` tag). On the server, next to
a copy of `compose.yaml`:

```bash
mkdir -p secrets              # secret files, mounted read-only at /run/secrets/tri-planner
docker compose up -d          # http://<server>:8000
```

- The SQLite database lives in the `tri-planner-data` volume (`/data` in the container).
  Back it up by copying `/data/tri-planner.db` out of the volume.
- `TRI_PLANNER_PUBLISH` changes the host port (default `8000`).
- `docker compose pull && docker compose up -d` updates to the latest image.
- The container runs as a non-root user and reports its health from `/healthz`.
- `docker compose up -d --build` builds from this checkout instead. With Podman, build with
  `podman build --format docker` so the health check is kept.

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
