# Tri Planner designs

Every screen is designed here before it is built. Each screen is one static HTML file in [`screens/`](screens/), drawn with the shared design system in [`tokens.css`](tokens.css), and rendered to PNG at phone width (390 px) and desktop width (1280 px), in light and dark, in [`renders/`](renders/). The owner approves a design by merging it; from then on it is the target for that screen ([AGENTS.md](../../AGENTS.md), "Screens follow the designs").

All data in the designs is invented: a generic athlete training for "Lakeshore 70.3" on June 13, 2027, living in "Springfield", 74 kg, FTP 245 W, run threshold 4:45 /km, swim CSS 1:52 /100 m. The design date is Tuesday, February 16, 2027 (week 12 of 28, Base).

## Screens

Status is **draft** until the owner merges the pull request that adds or changes the screen, then **approved**.

| Screen | File | What it is for | States | Status |
| --- | --- | --- | --- | --- |
| Today | [today.html](screens/today.html) | The phone home screen in the morning: what to do today and how. Sessions by training window, each with its start time, targets and where it happens, readiness with its reason, fuelling targets, the forecast for outdoor sessions, other activities, tomorrow. | `default` (one done, one changed with undo, an other activity, yesterday missed), `long-day` (fuelling during a long session), `low-readiness` (red: the hard session became easy), `rest-day` | draft |
| Week | [week.html](screens/week.html) | The solved week. A grid on desktop (days across, the athlete's training windows down, each window with its times and its sessions in order with their start times) and a day-by-day list on phone. Free windows read "Free", a day without a window reads "No evening window on Fridays", and blocked time can cover part of a window. Done, partly done and missed; the forecast and readiness per day; changes the app made with their reason and undo; trade-offs; other activities and blocked time for this week only. Rearranging the week: dragging a session on the desktop grid, or Move… on phone, makes a draft week under this one that the app re-plans around the moves; the athlete applies or discards it. | `default` (two sessions in one window, a window partly blocked, a day without an evening window), `overfull` (a week that drops and shortens sessions, a weekend away from 9:45), `drag` (a session picked up on the desktop grid: windows it can go into, the one under the pointer with before and after and their times, and windows it can't, with the reason; on phone, a session's menu with Move…), `move` (Move…: the day, then the time in that day's windows; a page on phone, a dialog on desktop), `draft` (two moves: what the athlete placed, what the app moved to make room, hours and trade-offs against this week, each move with Undo, Reset draft), `not-kept` (a third move the draft couldn't keep: where it went and why), `apply` (what applying changes), `discard` | draft |
| Session details | [session.html](screens/session.html) | One session: warm-up, main set and cool-down with zone targets and a workout profile; when (start and end time) and where it was placed, in which window, and why; fuelling for sessions over 90 minutes; the forecast for outdoor ones; whether it is on the Garmin watch, with Send now and Download FIT file; planned against done once done. | `upcoming` (updated on the watch), `done` (planned against actual), `long` (outdoor, forecast and fuelling, not sent yet), `watch-failed` | draft |
| Season | [season.html](screens/season.html) | The whole plan: phases on a timeline with test weeks, weekly hours planned against done, fitness, fatigue and form (actual, then projected to race day), and the race-split estimate against the goal time. | `default` | draft |
| Nutrition | [nutrition.html](screens/nutrition.html) | The last 4 weeks: energy balance per day, carbohydrate against its target range, the 7-day weight trend, daily averages against targets, and the under-fuelling warning. | `default`, `empty` (no nutrition source connected) | draft |
| Health | [health.html](screens/health.html) | Garmin's health metrics over time: last night's values against the athlete's own range with 4-week trends (overnight HRV with its 7-day baseline, resting heart rate, sleep with stages and score, body battery, stress, VO2 max per sport, SpO2, steps), one metric over 7 days, 4 weeks, 3 months or the season with training load and hard days under it, and readiness history lined up with the signals behind it. Informational only: it describes the data and never gives medical advice. | `default` (yellow readiness after a short night), `metric` (overnight HRV, 4 weeks), `readiness` (4 weeks of readiness with its signals), `partial` (nothing from last night, a watch without stress or SpO2), `gap` (resting heart rate, 3 months, with days the watch wasn't worn), `no-garmin` | draft |
| Settings | [settings.html](screens/settings.html) | Everything the plan uses, in sections: race; hours and sports (with the Advanced split); thresholds and zones; strength; weekly routine (training windows for weekdays and weekends with days that differ, most sessions in a day, changeover); facilities and home equipment; other activities; location and units; data sources (Garmin key, entered in the form, and its expiry, Send workouts to Garmin, Health Auto Export URL and token, MacroFactor import, weather); sync status; rules (Advanced); export and delete. | `default`, `confirm-delete` | draft |
| First-run setup | [setup.html](screens/setup.html) | Seven steps with Back and Next, then a summary where the athlete sets the password and creates the plan. | `step-1` race, `step-2` start and hours, `step-3` sports and strength, `step-4` weekly routine (a common pattern or own times, the windows, most sessions in a day), `step-5` facilities, `step-6` other activities, `step-7` location and units, `summary` | draft |
| Sign-in | [sign-in.html](screens/sign-in.html) | The password screen in front of every page. | `default`, `wrong-password` | draft |
| Empty and error states | [states.html](screens/states.html) | States that cut across screens. | `no-sources` (a planner with no data sources), `key-expiring` (the Garmin key expires in 14 days), `sync-failing` (Garmin sync failing: the banner at the top of Settings) | draft |

Renders are named `renders/<screen>/<state>-<phone|desktop>-<light|dark>.png`. Open a screen file in a browser to see all its states one after another, each under a label; add `?state=<name>` to see one.

## Design system

[`tokens.css`](tokens.css) holds the tokens and the components, and becomes the app's stylesheet when the screens are built. Light and dark follow the system setting.

- **One accent colour** (indigo) for links, primary buttons, the current tab and today. Nothing else uses it.
- **Sport colours**: swim cyan, bike orange, run green, strength slate, other activities pink. Each has a fill token (`--bike`) for bars, dots and icons and an ink token (`--bike-ink`) for text. A brick is bike over run on the card's edge.
- **Hard sessions are marked by more than colour**: a black "Hard" badge with a bolt, and a filled sport icon. Moderate gets an outlined "Moderate" badge; easy gets nothing. **Key** sessions get a star badge.
- **Session states**: done is a check and the actual time; partly done is a half-circle and "35 of 60 min"; missed is a cross, a struck-through title and a dashed card; a session the app changed has an accent outline and a line saying why, with Undo.
- **On the watch**: a small watch icon on swim, bike and run sessions; accent when the workout is on the watch, red when sending failed, grey when not sent yet.
- **Readiness**: a green, yellow or red light with an icon and a sentence, never colour alone, and the signals behind it.
- **Type**: Inter (OFL, [`fonts/`](fonts/)), 12 to 36 px, tabular numbers for figures. **Spacing**: 4 px steps. **Tap targets**: at least 44 px on phone.
- **Contrast**: every text colour meets WCAG AA (4.5:1) on the surfaces it is used on, in both appearances; `tests/test_design.py` checks the token pairs.
- **Navigation**: phone has bottom tabs (Today, Week, Season, Nutrition, Health) and Settings in the header on every screen; desktop has the same tabs in the top bar, with Settings on the right. Setup and sign-in have no navigation. The fifth column of the phone tabs is set in each screen's own styles, and in the app's `static/app.css`: moving it into `tokens.css` means redrawing every render.

## Rendering and the check

```bash
# Render every screen (or name some: today week). Needs Chromium; on NixOS point at the Nix one:
TRI_PLANNER_DESIGN_CHROME=$(nix build --no-link --print-out-paths nixpkgs#chromium)/bin/chromium \
  uv run docs/design/render.py

# Check the renders match the HTML (no browser; also runs in uv run pytest):
python docs/design/render.py --check
```

`render.py` is a uv script: `uv run` installs Playwright for it without touching the project's dependencies. `renders/manifest.json` records a hash of each render's sources (the screen, `tokens.css`, the font and the render settings) and of the PNG, so the check fails when a screen changes without being rendered again, a PNG is edited, or a render is left over.

## Design parity

The **Design parity** check (`.github/workflows/design-parity.yml`, on every pull request that changes the app or the designs) shows each screen state in the app and compares it with its render:

1. `scripts/design_scenario.py` seeds a throwaway instance with the mockups' invented data: the athlete, the thresholds, Lakeshore 70.3, weeks 12, 14 and 15 exactly as drawn, and synthetic activities, health, nutrition and forecast around them. Each state's scenario fixes "today" (February 16, 2027 for most) and freezes the clock there.
2. `scripts/design_parity.py` runs the app on a free port, signs in, and captures each state at the renders' sizes (390 px at 2x and 1280 px, light and dark) with the same Chromium the renders use: the Nix dev shell's (`TRI_PLANNER_DESIGN_CHROME`), in CI too. Another Chromium build places glyphs a little differently, which alone moves the difference by a few percent. Before each capture the viewport grows to the page's height, so the phone tab bar (sticky at the bottom of the screen) sits at the end of the page, where the renders draw it, instead of over the middle.
3. Each capture is compared with its render: the share of pixels that clearly differ, after padding both to the same height and softening anti-aliasing.

[`parity.json`](parity.json) holds one verdict per state:

| Verdict | Meaning | The check |
| --- | --- | --- |
| `matches` | Every capture is within the tolerance (0.5% of pixels). | Fails when it no longer is. |
| `deviates` | The page differs from its design by the recorded difference (in %). | Reports it. Fixing the page and running `update` flips it to `matches`. |
| `accepted` | The owner accepted the deviation. Only the owner sets this: the check fails when a pull request labelled `agent` adds one. | Fails when it differs more than recorded. |
| `not-built` | The app can't show this state yet. | Skips it. |

Verdicts are read from the base branch, so a pull request can't loosen its own check. The check also fails when a design state has no verdict, or when the app serves a page that `parity.json`'s `pages` doesn't map to a designed screen: a new page needs a design first.

```bash
# In the Nix dev shell (nix develop), which sets TRI_PLANNER_DESIGN_CHROME to the renders' Chromium
uv run scripts/design_parity.py check              # as CI does; images and summary.md in build/design-parity/
uv run scripts/design_parity.py check --only week  # one screen, or one state: week/overfull
uv run scripts/design_parity.py update             # record the measured differences and verdicts
uv run scripts/design_parity.py lint               # no browser: every state and page is covered
```

`build/design-parity/<screen>/<state>-<width>-<appearance>-compare.jpg` shows the design, the app and the difference side by side. After fixing a screen, run `update` and commit `parity.json` with the fix. A new design state needs a way to show it in `STATES` in `scripts/design_parity.py` (and any data it needs in the scenario), or the verdict `not-built`.

## Decisions to review

Choices the issues left open, made in these drafts:

- Session details is its own page (`/session/...`), reached from any session card, with a back link, rather than a dialog over the week.
- Settings saves per section (a Save button on each card), and sections are one long page with a side menu on desktop and a scrolling chip row on phone.
- The password is set on the setup's summary step, since sign-in says it is set during first-run setup and the seven steps don't include it.
- Readiness shows on Today and as a dot under each past day and today on the week grid.
- The send-to-watch job runs after every re-plan and once a day at 6:00, for the next 7 days. The send issue doesn't fix a time.
- The sync status table folds "next run" under "last run", so it fits a phone.
- Health is a fifth main tab after Nutrition, with a heart icon, rather than a section inside Nutrition: the two read different sources and answer different questions. Five tabs still fit a phone at 390 px.
- On Health, "your range" is the middle of the athlete's own last 60 days and a baseline is the average of the last 7, as readiness uses them. Values outside the range get an outlined marker and words ("Below usual", "Shorter than usual"), never colour alone, and no advice.
- Each overview card opens that metric over time. The metric page and readiness history start at 4 weeks; readiness history has no 7-day view, since the Health overview already shows the last 14 days.
- Missing data is never filled in: gaps are hatched and labelled "No data", the latest value shows its date, and a metric the watch doesn't record gets a dashed card that says so.

- **Training windows** replace the fixed morning, midday and evening slots. The design's athlete works 9 to 5: weekdays 5:45–8:30 and 17:30–21:00, weekends 7:00–12:00 and 16:00–20:00, Friday only 5:45–7:00, at most 3 sessions a day. Windows have names the athlete picks, and the Week grid has one row per name ("Morning", "Evening"), so weekday and weekend windows with different times share a row; each cell shows its own window's times. A window holds its sessions in order, each with its start time, with a changeover between them (10 minutes by default, in Settings).
- Start times show as the first line of a Week card ("6:00"), as "6:00 · Morning" on the phone week, and as a time range on Today and Session details ("6:00–7:00"), the same way other activities already showed theirs. Next sessions show "Next" beside the time instead of "Next · 12:00".
- Settings sets windows for every day, for weekdays and weekends (the default), or for each day, with a strip of the whole week above. Days that differ from their group are listed under "Days that differ". A day with no windows gets no sessions. Setup step 4 starts from one of four patterns ("Before and after work", "Mornings only", "Lunch and evening", "My own times") and shows the weekday and weekend windows; single days are left to Settings.
- Blocked time and other activities sit inside a window at their own times ("Busy until 19:00", then a session at 19:15). Later designs for commutes (fixed-length windows) and dragging sessions into windows build on these rows and cells.

- **Draft week.** Rearranging a week never changes it straight away: the first drag or Move… opens a draft under the week (on phone, behind a "This week / Draft" switch, listing only the days the draft can change), re-planned around every move so far. Applying replaces the rest of the week; Monday and the sessions already done stay as they are. Discarding leaves the week exactly as it was. While a draft is open, the panels under the grid are the draft's (its changes, the comparison with this week, its trade-offs); the week's own panels come back after Apply or Discard.
- **Marks in the draft**: a session the athlete placed gets an ink outline and "You placed · was Sun 8:00"; one the app moved to make room gets the accent outline every change by the app has, and "Moved · was Sat 8:00"; one the draft couldn't keep where it was put gets a dashed amber outline and "Not kept", with a struck-through placeholder where it was dropped and a banner saying why. Unchanged sessions look as they do on the week.
- **What dragging checks and what the re-plan finds.** While dragging, each window says straight away whether the session can go there, from that window and day alone: past days, facility hours ("Gym closed after 16:00", "Pool closed"), room in the window, the day's session limit, two hard sessions in a day, the same kind of session twice in a day. Rules across days (a hard session the day before a long one, leg strength the day before the long run) are found by the re-plan, so a move can be accepted and then not kept.
- **Dropping into a window that holds sessions** places the dragged one before or after them, at the start time the changeover gives ("After the swim · 7:10–8:10"); on Move… the same choices are listed with their times, and what shifts to make room is said ("the swim moves to 6:55").
- **Undo and Reset.** Each move by the athlete has Undo, which also undoes what the app moved for it; moves the app made have no Undo of their own. Reset draft undoes every move and keeps the draft open; Discard closes it. Applying updates the changed swim, bike and run workouts on the watch.
- **Move… on phone** is in a menu on each session card (a "…" button, 44 px), with Open session. Desktop has the same Move… dialog for the keyboard. Done sessions and past days have no Move….

## What keeps screens from matching

The design parity audit compared every screen as a whole. It closed what the page code and the design scenario could close. What follows still differs from the renders, per screen, with what closes it. [`parity.json`](parity.json) has the measured figures.

### Open questions for the owner

The plan, a training or nutrition rule, or the designs themselves differ here. The planner and the rules were left as they are; each needs a decision on whether the rule or the design changes.

- **Week 12 is a recovery and test week.** With 4 Prep and 12 Base weeks the planner makes week 12, the design week, a recovery and test week of 8 hours. Season, Today and Settings now say so, but the Week, Today and Session details designs still draw week 12 as a normal Base week of 10.9 hours, without test sessions. Either the design week moves to a normal week (for example week 13) or these screens are redrawn as a test week.
- **Carbohydrate targets (Today, Nutrition, Session details).** The rule gives 6–10 g/kg on days of 1 to 4 hours, 8–12 g/kg on long days and 3–5 g/kg on rest days, and 400–800 ml of fluid an hour; the designs draw 5–7, 8–10 and 5–7 g/kg and "500–750 ml an hour indoors". On Nutrition this is almost all of the remaining difference (the bands, the chart's top at 1000 g, "In range on 9 of 28 days"). Fuelling during a session starts at 60 minutes (30–60 g an hour) where Session details says "Under 90 min: water is enough".
- **Training zones (Session details, Settings).** The zone edges in `zones.py` differ from the drawn ones: swim zone 2 is 2:00–2:10 (design 2:00–2:08), run zone 2 5:26–6:08 /km (design 5:35–6:10), and the bike zones are 135–183, 184–219 and 220–257 W.
- **Training load (Season, Session details).** Planned sessions are scored by intensity and length (`load.placement_tss`) and the hockey activities add about 200 a week, so the projected fitness and form, the load chart's scale (180, design 90) and the planned load on Session details (101, 42, 81; design 72, 55, 68) differ. The scenario's past days carry the design's daily load, so today's fitness, fatigue and form are the design's 65, 72 and −6.
- **Bike estimate (Season).** The speed model gives 32.9 km/h at 190 W (design 31.4 km/h), so the bike, the total and the badge differ (5:20:50 and 24 min under goal; design 5:28:50 and 16).
- **Goal-time details (Season).** When a leg is behind its goal or out of reach, the race estimate shows each leg's goal, the race-pace targets, what "reachable" assumes and the estimate at each test week. On track, as drawn, these are hidden. No design draws them.
- **Suggested hours (setup step 2, Settings).** A 70.3 suggests 12–15 hours a week; the designs say 8–14.
- **Date fields (setup steps 1 and 2, Settings).** Native date inputs show the browser's format and a calendar button; the designs draw "Monday, November 30, 2026" or "2027-06-13" as text.
- **The missed session (Today).** The design explains a dropped missed session ("No other window this week has the pool open, so it was dropped."); the app only re-places missed key sessions and shows the title alone.
- **Sending to the watch (Session details).** The send covers the next 7 days counting today, so a session on Monday, February 22 is sent from Tuesday the 16th's view as "goes on Monday"; the design says Sunday, February 21.
- **The intervals.icu key (Session details, Settings).** The designs say "key file" and draw a server path; the app takes the key in a form field and stores it encrypted, as the project rules require. Settings shows the field and its hint, about 85 px the design doesn't have.
- **Settings the designs don't draw.** Body fat and the sweat test (now a closed "optional" disclosure under body weight), the Garmin key's expiry date (in the key's row) and three penalties (hard session on a long day, long session shortened, long run moved indoors) in Rules. They are real settings, kept where the design puts the nearest thing; together they move Settings down by about 400 px. ("Most sessions in a day" is now drawn, in the Weekly routine.)
- **The designs disagree with each other:** the change line on Today reads "Changed from a tempo run: …" in `default` and "Was …. Readiness is red." in `low-readiness`; tomorrow's ride is "On watch" on Today and "Updated on your watch" in Session details; strength and some swims have no target box in `no-sources` and `key-expiring`; the key-expiring date shows the year and no-sources' doesn't; done pace on Session details `done` (2:01 /100 m) doesn't follow from its 2,750 m in 58 minutes (2:07); `watch-failed` says the send failed "Tue 18:00", later than the design's time of day; Week 12's done hours on Season (2.2 h) are more than the Today and Week designs' activities hold (58 minutes); Sync status writes "Mon 18:00" and "yesterday 21:00" for the same day.

### Health

The app's shell has the fifth tab, so Nutrition `empty` and Settings `confirm-delete` match again. The Health page matches its `default`, `readiness` and `no-garmin` renders. The scenario seeds the mockup's four weeks of health data (January 20 to February 16) and, before them, nights that give the drawn ranges; readiness reads a 60-day window and counts resting heart rate up from 4 bpm, as the mockup does, so its green, yellow and red days are the drawn ones. Three states differ because the designs disagree with each other:

- **Training load (`metric`, `gap`).** The bars under the chart are the day's load from the synced activities. The scenario's activities give the load the Season mockup draws; the Health mockup draws different daily loads and hard days, so the bars, and the "Nights below your range" lines, differ.
- **Resting heart rate before January 20 (`gap`).** The gap mockup draws calm days (49 to 51 bpm) back to November, but its range is 48–53: a range that wide needs days that spread more, so the scenario's earlier days do, and some of them sit outside the range.
- **`partial`.** Steps are drawn on 28 days here and on 27 on the overview; the card says HRV 62 and baseline 63 where the data says 61 and 62, "Yesterday was green" next to a yellow dot, and a 7-day steps average of 10,900 where the drawn days average 11,600. Body battery's usual morning is 70–92: the drawn mornings spread too much for 72–90.
- **Everywhere:** "synced 7:10" (the scenario's sync ran at 7:00) and body battery on February 1 (24, not 36: the mockup marks it low, and readiness's limit is 25).

### Waiting on training windows

Week, Today, Session details, Settings (Weekly routine), setup step 4 and the Today-like cross-screen states now draw training windows with a start time for each session. The app still has three fixed slots and no start times until the training-windows build, so every one of those states differs from its render by that, on top of what is listed below. Setup `step-4` matched on master and is now `deviates` (8.6% on phone) for that reason alone; the Week layout issue (MAZ-341) follows the build. Settings on phone now fits 390 px (the page grid and form grids have a `minmax(0, 1fr)` column; wide tables scroll inside their card); the app's stylesheet gets the same rule with the build.

### Per screen

| Screen | States | What still differs | Closed by |
| --- | --- | --- | --- |
| Today | all four, `states/no-sources`, `states/key-expiring` | Training windows and start times; week 12's line wraps on phone ("Base, recovery week"); the zone edges in the one-line summaries (they follow the workout library's structures as drawn); the strength line on a red-readiness day ("Keep the loads, drop the last set…"); carbohydrate targets; the missed-session explanation; the designs' disagreements above. | The open questions above; the training-windows build |
| Week | `default`, `overfull` | Not part of the audit: rows by training window with start times, the grid's cards, day heads, legend, panels and summary, and the overfull banner. | The training-windows build, then MAZ-341 (Week layout) |
| Session details | all four | A CSS swim's warm-up and cool-down distances (700 m and 500 m: the design's 400 m and 300 m don't fill 60 minutes at a 1:52 CSS, so the easy swims take up what the 6 × 200 m set leaves); zone edges; planned load; a per-session purpose badge and per-step completion marks; the long run's length and slot in week 13 (75 minutes at midday, design 100 minutes in the morning, so no Fuelling card); fuelling under 90 minutes; the send window; "key file"; the start time and window (on phone the start time wraps the hero line). | The purpose badge and per-step completion from laps (the second part of the workout library work); the open questions above |
| Season | `default` | Training load projection; the bike estimate; Week 12's done hours. Phases, test weeks and the weekly hours chart follow the planner. | The open questions above |
| Nutrition | `default` | Carbohydrate targets; the weight trend reads −0.7 kg (the design's own weigh-ins give −0.7; it writes −0.8). | The carbohydrate question above |
| Settings | `default`, `states/sync-failing` | The Weekly routine card (training windows); the phone width (390 px in the design); the settings the designs don't draw; zones; suggested hours; the thresholds note ("Set Feb 14", design "From week 8's tests"); the parity run has no background jobs, so Sync status has no "Next …" lines. `states/sync-failing` is the Settings page with the failing-sync banner at the top, as the app shows it, so it differs as `default` does. | The training-windows build; the open questions above |
| First-run setup | `step-2`, `step-4` | `step-2`: the date field and the suggested hours. `step-4`: training windows (the training-windows build). Every other step matches; step 3's Base split is 24/50/26 where the design shows 24/48/28, within the tolerance. | The open questions above |
