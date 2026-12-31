# Tri Planner

A self-hosted triathlon planner for one athlete. It builds a season plan counted back from race day, from sprint
to full distance, and solves each week as a constraint problem: swim, bike and run sessions fit around your other
activities, strength training, facility opening hours and the weather forecast. When life gets in the way it
re-plans, and it compares what you planned with what you did.

Every data source is optional. Garmin brings activities, HRV, sleep and body battery for training load and daily
readiness, and its health metrics over time on the Health page; planned workouts go to the watch through
intervals.icu or as FIT files; Apple Health (through Health Auto Export) and MacroFactor bring nutrition and
strength sets for fuelling targets. An agent such as Claude Code can read your progress and change the plan with you,
over MCP, once you give it a token.

![The Week page: sessions by day and time of day, readiness and weather, what was done and missed, and the changes the app made](docs/images/week.png)

*A week of the demo season (invented data).*

## Run your own

[docs/self-hosting.md](docs/self-hosting.md) covers everything: running it with Docker Compose or Podman, the
server secret `TRI_PLANNER_SECRET_KEY`, connecting Garmin, intervals.icu and Apple Health, what leaves the
server, and backing up, restoring and upgrading. In short:

```bash
mkdir -p secrets && openssl rand -base64 48 > secrets/secret.key
sudo chown 10001 secrets/secret.key && sudo chmod 400 secrets/secret.key
docker compose up -d --build     # http://<server>:8000, then finish the setup
```

## How it works

- `planning/plan.py`: phases (Prep, Base, Build, Peak, Taper), weekly hours with a recovery week every fourth week,
  and each week's sessions.
- `planning/options.py`, `planning/week_rules.py`, `planning/solver.py`: OR-Tools CP-SAT model. Hard rules are
  constraints; soft rules are penalties; any session can be dropped at a cost equal to its priority, so a week always
  solves and lists what it gave up.
- `planning/planner.py`: builds a week's request from settings, that week's edits and the previous Sunday. Days
  already past keep their sessions.
- `web/`, `templates/`: FastAPI with server-rendered pages.

[AGENTS.md](AGENTS.md) maps the packages in `src/tri_planner/`. The science behind the plan, with sources, is in
[docs/training-science.md](docs/training-science.md).

## Develop

`nix develop` gives a shell with Python 3.12, uv, and the Chromium the design renders use. It runs `uv sync` on
entry. On NixOS it also sets the library path that uv's prebuilt packages (OR-Tools, cryptography, argon2) need.
Without Nix, install [uv](https://docs.astral.sh/uv/) and run `uv sync`.

```bash
uv run tri-planner            # http://127.0.0.1:8000 (TRI_PLANNER_DB, TRI_PLANNER_HOST, TRI_PLANNER_PORT)
uv run pytest
uv run ruff check . && uv run ruff format --check .
```
