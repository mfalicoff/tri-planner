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

## First run

A new instance opens on a short setup: race, training start and hours, weaker sports and
strength, weekly routine, facilities and their opening hours, other activities, and location
and units. Nothing is saved until the last step, where you choose the password and create the
plan. Until a password exists, the setup is open to anyone who can reach the app, so finish it
before you expose the app. Settings can run the setup again; answers you don't change stay.

## Sign in

Every page, form and API call needs you to sign in; `/healthz` and the Health Auto Export
endpoint (which checks its own token) stay open. The setup sets the first password (at least
12 characters). To set or change it from the server:

```bash
uv run tri-planner set-password                 # asks twice
echo "$PASSWORD" | uv run tri-planner set-password --stdin
docker compose exec tri-planner tri-planner set-password   # in the container
```

It is stored as an Argon2 hash in the database. Changing it signs every browser out. A
browser stays signed in for 30 days with a signed, HTTP-only cookie. Forms posted from
another site are refused.

- `TRI_PLANNER_SESSION_KEY_FILE`: the key that signs session cookies (at least 32 bytes).
  By default it is `session.key` next to the database, created on first start. Keep it
  private: anyone with it can make a session cookie.
- `TRI_PLANNER_TRUSTED_USER_HEADER`: if an identity proxy (Authelia, Authentik, oauth2-proxy
  and the like) already signs you in, the name of the header it sets to the signed-in user,
  for example `Remote-User`. Any request with that header set is signed in, so only use it
  when the app can be reached through that proxy alone, and the proxy removes the header
  from incoming requests.

## Garmin

Garmin sync is optional. Create a Personal API key in Garmin Connect and paste it under
**Settings → Data sources**. The key is encrypted before it is stored, and only its last 4
characters are shown again. Every hour the app pulls new activities (with their FIT files)
and daily HRV, sleep, resting heart rate and body battery; the first sync goes back 8 weeks.
**Settings → Sync status** shows each job's last and next run, with **Run now**.

- `TRI_PLANNER_SECRET_KEY`, or `TRI_PLANNER_SECRET_KEY_FILE` naming a file that holds it: the
  server secret that encrypts keys entered in Settings (at least 32 characters, for example
  `openssl rand -base64 48`). Without it, Settings refuses to save a key. Keep it out of the
  database and its backups: a stolen database without it doesn't reveal the key. Changing it
  means pasting the key again.

## Apple Health (Health Auto Export)

Nutrition (from MacroFactor or any app that writes to Apple Health) and body weight arrive
through [Health Auto Export](https://help.healthyapps.dev/en/health-auto-export/automations/rest-api), an iPhone app that posts Apple
Health data to a URL. It is optional. Under **Settings → Data sources**, copy the URL and
create a token, then add a REST API automation in Health Auto Export:

- URL: the one Settings shows (`https://<your host>/api/health`); format JSON, data type
  Health Metrics;
- metrics: Dietary Energy, Carbohydrates, Protein, Total Fat and Weight & Body Mass (others
  are ignored);
- header: `Authorization` with the value `Bearer <token>`;
- Summarize Data on, Time Grouping by day, so each request carries whole days.

Posting a day again replaces that day's values for the metrics in the request. The token is
shown once; only its SHA-256 hash and last 4 characters are stored, and a new token stops the
old one. The endpoint checks the token itself, so it is open without a session. Kilojoules,
pounds and milligrams are converted.

## MacroFactor export

MacroFactor's data export (an `.xlsx` file) is uploaded under **Settings → Data sources**. It
brings strength workouts with their sets (matched to the day's planned strength session, and
counted toward training load whether planned or not), leg sets and volume per day from the
muscle-group sheets, and each day's expenditure estimate, trend weight, scale weight, intake
and steps. Importing an export that overlaps an earlier one replaces the overlapping days.
Units come from the column headers and are stored in metric. Warm-up sets don't count.

When a day has values from both MacroFactor and Apple Health, MacroFactor's are used and the
day is counted once. When a watch also recorded the workout, the watch's activity is kept for
matching and load and the import's sets stay with it.

Lifts logged in another app can be uploaded as a CSV with a header row: `date` (YYYY-MM-DD)
and `exercise`, and optionally `sets`, `reps`, `weight (kg)` or `weight (lb)`, `workout` and
`duration` (minutes). Without a duration a workout counts 3 minutes a set.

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
openssl rand -base64 48 > secrets/secret.key   # encrypts the Garmin key entered in Settings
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

## Develop with Nix

`nix develop` gives a shell with Python 3.12, uv, and the Chromium the design renders use. It runs `uv sync` on entry. On NixOS it also sets the library path that uv's prebuilt packages (OR-Tools, cryptography, argon2) need.

```bash
nix develop
uv run tri-planner
uv run pytest
```

## Develop

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```
