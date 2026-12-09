# Persona QA, 2026-12-09: rolling loop, run 5, persona H (the comeback power user)

## The persona

**H, the comeback power user.** Synthetic, 36 years old, 71 kg, a fifth season of triathlon. Different from every
earlier persona on purpose:

- **Four years of Garmin history.** H has worn a Garmin since late 2022: about 1,900 activities (8–9 a week, outdoor
  rides in summer, the odd hike or ski) and four years of daily HRV, sleep and resting heart rate. H ran an older
  instance and restored its database on a new server, so the history is already stored; a second instance pulls the
  same four years through the app's own sync after a long gap.
- **Back from a calf strain.** No running for the 5 weeks before the plan; running is limited (run-walk, 4 min run,
  1 min walk, longest run 20 min from the plan's first Monday). No Settings control yet, so it is set through the
  stored settings, as are the next two.
- **An apartment.** A trainer at home usable only 7:00–21:00 on weekdays and 9:00–20:00 at weekends (neighbours);
  no treadmill. A gym open only Monday, Wednesday and Friday (6:00–8:00 and 17:00–20:00), closed at weekends; a pool
  open Tuesday and Thursday 6:00–7:30 and Wednesday 12:00–13:00, Saturday 8:00–10:00.
- **A bike commute,** 25 min each way, Monday to Thursday, at most 3 days a week, both legs, a shower at work; a
  winter of snow, wind chill, freezing rain and spring storms on the way (the evening re-plan).
- **A race cancelled and moved twice.** An Olympic ("Rivière-Grise Olympic", invented) on Sunday June 6, 2027;
  cancelled in week 3, so H switches to a 70.3 ("Pointe-Nord 70.3", invented) on July 25; in week 9 that race moves
  two weeks earlier, to July 11.
- **Coach-like.** H plans like a coach: every week moves three to five sessions by dragging, applies drafts, blocks
  time, takes days away (a conference in Port Halvard, an invented city three time zones west) and presses Re-plan.
  Workouts go to the watch through intervals.icu, so every move goes through the send queue.
- **Hours:** 8–11 h a week, swim the weaker sport, two upper/lower strength sessions; a pickup ultimate game
  Thursday 19:30 (hard, legs).
- **Screens:** a 2560 px monitor at the desk, a 390 px phone in the morning.

Run on master at `a93216b` until week 3, at `51a3f81` (after #121 and #123 merged) from December 30 to February 22
(week 11 of 30), then at `40c113c` (after #110 and #125 merged) from June 14 (Peak) to race morning, July 11. Screenshots and scripts are in [`persona-2026-12-09-loop5/`](persona-2026-12-09-loop5/); the images
attached to the issues are in [`issues/`](persona-2026-12-09-loop5/issues/).

## How it was run

- **Instance.** From this worktree: `TRI_PLANNER_DB=/tmp/qaL5/h/tri.db`, port 8597 (stubs on 8598), a synthetic
  password and `TRI_PLANNER_SECRET_KEY`, **background jobs on** (from the first send onwards), so the hourly sync, the
  3-hourly forecast, the 18:00 re-plan and the watch sends ran as in production. The server ran in UTC under
  libfaketime, restarted at each simulated time; the browser ran in America/Toronto with Playwright's clock set to the
  same moment.
- **Stubs** ([`serve_with_stubs.py`](persona-2026-12-09-loop5/serve_with_stubs.py), from loop run 4): a fake Garmin
  Personal API answering newest first, as Garmin does, with daily health matched to the stored history; an
  intervals.icu calendar that keeps its events in a file across restarts, so the watch calendar could be compared with
  the Week page after every move; a forecast from a file; two invented towns (home on America/Toronto, the conference
  city on America/Vancouver).
- **Data** ([`seed.py`](persona-2026-12-09-loop5/seed.py)): `store 4` (four years of activities and daily health saved
  as if synced over the years, 1,762 activities and 1,452 days), `done` (each planned session as recorded, commute legs
  included), `wx` (snow, cold, wind, rain, freezing rain, storm, heat or a mix on a chosen day).
- **Settings with no control yet** ([`drive/stored.py`](persona-2026-12-09-loop5/drive/stored.py),
  [`stored.sh`](persona-2026-12-09-loop5/drive/stored.sh)): home training hours, a pool and gym open some days, and
  running limited, saved through the app's own `service.save_and_replan`, as Settings' Save does.
- **Driving it** ([`drive/`](persona-2026-12-09-loop5/drive/), from loop run 4): `s.sh`/`step.py` (a page, a snippet,
  the page as text), `wk.sh` (a Week page), `weeks.py` (every week's hours), `mv.snippet` (drags with real mouse moves,
  then Apply), `icu.sh` (the watch calendar), `twotabs.py` (a draft in two tabs), `midnight.py` (a tab left open past
  the end of the week), `prof_sync.py` and `prof_health.py` (profiles).

## Summary

The planner copes with a lot at once: four years of history, a race cancelled and moved, running limited after an
injury, apartment hours, places open some days, a commute and a trip, and a week edited like a coach's. Pages stay
under a second with the history (but Health's long ranges), Settings saves take 1.4–3 s, a race change 2.4 s,
applying a draft 1–2 s, and the watch calendar caught up with every move within a minute. No 500 and no traceback
from the app in the server log.

What H runs into is **what the page says not matching what the plan did**, mostly around drafts:

- **Undo on one applied draft takes back the drafts applied after it** ([MAZ-445]): a ride moved to Friday lands on
  today as a commute and goes to the watch, while its row still says Friday.
- **A ride at the gym is labelled "Indoor trainer at home"** ([MAZ-446]): home hours start at 7:00, so the plan puts
  6:00 rides at the gym, but every page tells the athlete to ride the trainer in the apartment.
- **A session you moved loses the weather check** ([MAZ-447]) while its page still promises it.
- **The weather re-plan says "moved indoors" for a run still outdoors** ([MAZ-448]).
- **Commute sessions always say "Not sent yet"** ([MAZ-449]) though they're on the watch.
- **Running figures disagree** ([MAZ-450]): "35 min", "11 min this week" and "Run 24 min" in one week.
- **Health is slow with years of history** ([MAZ-451]): 3–9 s for three months of HRV.
- **A trip with no windows blames the gym and pool** ([MAZ-452]).
- **Heat "moves the rehearsal brick indoors"** with no treadmill ([MAZ-453]): its run off the bike stays outdoors at
  17:40 in 38 °C, with the cool-weather fluids.
- **Settings shows a pool open some days as closed, and an edit wipes its days** (evidence on [MAZ-421]).

| Severity | Count | Issues |
| --- | --- | --- |
| Blocker | 0 | |
| Major | 3 | [MAZ-445], [MAZ-446], [MAZ-453] |
| Minor | 6 | [MAZ-447], [MAZ-448], [MAZ-449], [MAZ-450], [MAZ-451], [MAZ-452] |
| Cosmetic | 0 | |

Plus the data loss in Settings added to [MAZ-421] (major while #117 has no Settings control).

### Issues filed

| Issue | Severity | Type | Title |
| --- | --- | --- | --- |
| [MAZ-445] | major | Bug, backend, web | Undo on one applied draft also takes back every draft applied after it: a ride moved to Friday lands on today as a commute, sent to the watch, while its "You applied a draft" row stays |
| [MAZ-446] | major | Bug, backend, web | A ride the plan puts at the gym because home training hours haven't started says "Indoor trainer at home" and "Trainer" |
| [MAZ-453] | major | Bug, backend, web | Heat "moves the race rehearsal brick indoors" for an athlete with no treadmill: its 35-min run off the bike is still outdoors at 17:40 in 38 °C |
| [MAZ-447] | minor | Bug, backend, web | A session moved by an applied draft is never moved by the weather again, yet its page says "The app moves it indoors if the forecast crosses a limit" |
| [MAZ-448] | minor | Bug, backend, web | The evening re-plan says "Sunday: Long run moved indoors" for a long run that only moved earlier and stays outdoors in the rain |
| [MAZ-449] | minor | Bug, backend, web | A commute ride or run always says "Not sent yet … in a few minutes", though each of its parts is on the watch |
| [MAZ-450] | minor | Bug, backend, web | For a 70.3, "your running is still building up (11 min this week)" gives the run minutes left after the brick's run, not the week's running |
| [MAZ-451] | minor | Improvement, backend | With years of synced activities, Health's HRV and sleep pages take 3–9 s |
| [MAZ-452] | minor | Bug, backend, web | A trip left with no windows says "No gym where you are" and "No pool where you are" though the athlete ticked Gym and Pool |

Each was checked against every open Tri Planner issue (to MAZ-452) before filing.

## Re-tests of what merged since loop run 4 started

| PR | Issues | Verdict | What was checked |
| --- | --- | --- | --- |
| #117 | MAZ-410 (home hours) | **Works, mislabelled** | No ride or run on home equipment outside 7:00–21:00 (weekdays) or 9:00–20:00 (weekends) in 11 weeks; "Long ride on Sat starts at 9:00: home training starts at 9:00" explained. A 6:00 ride at the gym is called the home trainer ([MAZ-446]). |
| #117 | MAZ-421 (places open some days) | **Planner fixed, Settings not** | Swims only Tue, Wed noon, Thu and Sat; strength only Mon, Wed, Fri at the gym, at the hotel gym on a trip. Settings shows those places "Closed" and an edit wipes the days (evidence on [MAZ-421]). |
| #117 | MAZ-413 (no gym) | Not re-tested | H has a gym. Strength went to the hotel gym on the trip. |
| #117 | MAZ-428 (limited running) | **Fixed** | Weeks 1–5: every run "Run-walk: 4 min run, 1 min walk", 20 → 22 → 24 min (10% a week), a rest day between runs, no run test in the test week, no race-pace run, the brick a ride, each said under Trade-offs. Lifted in week 6: runs come back. No run commute while limited (the 40-min leg is longer than the cap), but nothing says so. |
| #118 | MAZ-429 | **Fixed** | "December 28, 2026 – January 3, 2027". |
| #118 | MAZ-427 | **Fixed** | Skip to content is the first Tab stop and moves focus to main; a day's menu opens with ArrowDown on its first item, End goes to "Away from home…", Escape returns to "Menu for Wednesday". |
| #118 | MAZ-417 (long names) | Not re-tested | |
| #119 | race changes | **Fixed** | Olympic → 70.3 on July 25 in week 3 (Prep 2 → 8 weeks, finished weeks kept), then July 25 → July 11 in week 9 (Base 12 → 10): saved in 2.3 s, no 500. |
| #120 | | Tests only | Not re-tested. |
| #121 | run budget | **Partly** | The long run's floor follows the ramp and says so (week 6: "41 min of running … (41 min this week)"). For a 70.3 the figure is the run minutes after the brick's share, not the week's ([MAZ-450]). |
| #123 | MAZ-420 (days away drop activities) | **Fixed** | The trip's editor lists "Pickup ultimate · Thu 19:30 … Pick one to keep it on the trip"; Other activities marks it "off: you are away" with Restore. |
| #123 | MAZ-419, 430 (finished weeks, stale tabs) | **Fixed** | A tab open on week 7 at 23:59 Sunday, Undo pressed after midnight: "This week is over, so nothing changed: finished weeks stay as they were." A draft applied in one tab, then the other tab's Apply: lands on the applied week (Apply is a link to the confirm step, so no notice, but nothing applied twice). |
| #123 | MAZ-432 (moves name their rule) | Seen working | The draft said "Swaps with the long ride, which goes to Sunday 7:00"; "the app moved strength: upper to make room" where no rule applied. |
| #123 | MAZ-443 (rehearsal swap) | **Fixed** | Peak week: dragging the race-pace intervals onto Friday, the day before the rehearsal, says "Saturday's race rehearsal brick would move: nothing hard or long goes the day before it" on the drop target. |
| #125 | MAZ-436 (heat) | **Fixed, one gap** | Saturday at 38 °C (feels 42): the week shows "38° heat", the re-plan moves the rehearsal brick off the hot road with "Heat forecast 15:00–18:15". With no treadmill its run part stays outdoors and the fuelling is the cool one ([MAZ-453]). |
| #125 | MAZ-437 (race-day fuel) | **Fixed** | Race eve: "Carbohydrate loading for tomorrow's race: 10–12 g per kg" (710–850 g). Race morning, 34 °C: the race card has the pre-race meal (70–280 g, 1–4 h before), 60–90 g an hour (330–500 g), 600–1000 ml and 300–700 mg sodium an hour, "It's hot: drink from the start…", and the heat forecast; the day is "Race day, 8–12 g per kg". |
| #110 | sodium | **Fixed** | The 3 h 15 brick: "Take about 300–600 mg of sodium an hour"; the race card says sodium too. |
| — | MAZ-435 | Not merged | Still in progress when the run ended. |

## What happened, in order

### Setup and the four-year history (Wednesday December 9, 20:00)

- The four years were stored first (`seed.py store 4`): 1,762 activities, 1,452 days of health.
- Setup on a 2560 px monitor: Olympic June 6, 8–11 h, swim weaker, 2 upper/lower strength, weekdays 5:45–7:30 and
  17:45–21:00, weekends 7:00–12:00 and 15:00–19:00, at most 2 a day, pickup ultimate Thursday 19:30
  ([01](persona-2026-12-09-loop5/01-setup-race.png), [04](persona-2026-12-09-loop5/04-setup-summary.png)).
  "Tue, Thu 6:00–7:30; Wed 12:00–13:00" for the pool was refused ("not Tue",
  [03](persona-2026-12-09-loop5/03-setup-places-error.png)); plain hours were used, then the named days set through
  the stored settings with home hours and the run limit. Create my plan: 7.0 s.
- Garmin key, then Run now: **59 s** the first time, 1.0 s after; see Not filed. intervals.icu key saved: "Workouts for
  the next 7 days are on their way" (sent once the job loop ran).
- Season: "5.7 h a week over the last 6 weeks … Running builds from your 32 min a week"
  ([14](persona-2026-12-09-loop5/14-season-week1.png)). Health with four years: 0.6 s
  ([13](persona-2026-12-09-loop5/13-health.png)).
- Week 1 ([08](persona-2026-12-09-loop5/08-week1.png)): one 20-min run-walk, "Running is limited: … 45 min went to the
  bike", the long ride at 9:00 on Saturday "home training starts at 9:00". Monday's 6:00 sweet-spot ride "Indoor
  trainer at home" ([09](persona-2026-12-09-loop5/09-session-sweetspot.png), [MAZ-446]).

### Weeks 1–2: drafts, the watch and freezing rain

- Monday 5:35: three drags (sweet-spot to Tuesday evening, endurance ride to Wednesday, the run-walk onto Saturday,
  which swapped with the long ride). Draft: "4 sessions change: 4 you moved"; Apply 1.0 s
  ([11](persona-2026-12-09-loop5/11-week1-draft.png), [12](persona-2026-12-09-loop5/12-week1-applied.png)). The watch
  calendar had the new times within a minute (4 PUTs).
- Thursday 17:56, freezing rain on Saturday 8:00–9:00: the dragged run-walk stayed out, no line anywhere, and its page
  still said the app would move it ([15](persona-2026-12-09-loop5/15-week1-freezing.png),
  [16](persona-2026-12-09-loop5/16-session-runwalk-freezing.png), [MAZ-447]). Week 2, the same with a run not dragged:
  "outdoors despite a poor forecast" ([18](persona-2026-12-09-loop5/18-week2-freezing.png)).

### Week 3: the race is cancelled

- Settings › Race: 70.3 "Pointe-Nord 70.3", July 25; hours 9–13. Prep 2 → 8 weeks, "Week 3 of 32"
  ([19](persona-2026-12-09-loop5/19-season-after-cancel.png)). Week 3 then showed "6.5 h planned of 6 h", and three
  running figures ([20](persona-2026-12-09-loop5/20-week3.png), [MAZ-450]).
- Two tabs on a draft: applied in one, Apply in the other lands on the applied week
  ([21](persona-2026-12-09-loop5/21-stale-apply.png)).

### Weeks 4–7: the calf heals, commutes start, a conference

- Week 6: run limit lifted, the run commute shortened to 20 min; runs come back as a 40-min long run
  ([22](persona-2026-12-09-loop5/22-week6.png)). "Rides go outdoors" set to January–December (H commutes all winter).
- Settings › Facilities showed the pool and gym "Closed"; editing the pool's weekend hours wiped its weekdays (evidence
  on [MAZ-421]; [issues/settings-facilities-closed.png](persona-2026-12-09-loop5/issues/settings-facilities-closed.png)).
  Restored through the stored settings.
- Week 7: Wednesday's endurance ride "70 min: 25 to work · 25 home · 20 at 19:00"
  ([24](persona-2026-12-09-loop5/24-week7.png)). A trip Tuesday to Thursday (gym, pool, treadmill, running outdoors):
  without Restore, no windows and the wrong reasons ([26](persona-2026-12-09-loop5/26-week7-away.png), [MAZ-452]); with
  the windows restored the week fit 8.0 h, swims at the hotel pool, strength at the hotel gym, no commute on trip days,
  the game marked off ([25](persona-2026-12-09-loop5/25-away-editor.png),
  [27](persona-2026-12-09-loop5/27-week7-away-windows.png)).
- Sunday 23:59, week 7 open, Undo after midnight: refused with the finished-week notice
  ([28](persona-2026-12-09-loop5/28-finished-week-undo.png)).

### Weeks 9–11: the race moves, weather, many moves

- Week 9: the race moves to July 11 ([29](persona-2026-12-09-loop5/29-season-race-moved.png)).
- Week 10, Thursday 17:58, heavy snow Friday, 62 km/h wind Saturday, rain Sunday: the long ride and Sunday's ride moved
  indoors with their reasons; the long run "moved indoors" while outdoors
  ([32](persona-2026-12-09-loop5/32-week10-mixed.png), [33](persona-2026-12-09-loop5/33-session-longrun-rain.png),
  [MAZ-448]).
- Week 11: the commute ride on the watch as three workouts, marked "Not sent yet"
  ([36](persona-2026-12-09-loop5/36-week11-notsent.png), [37](persona-2026-12-09-loop5/37-session-commute.png),
  [MAZ-449]). Three drafts applied (2.0 s each), the calendar matched the week
  ([38](persona-2026-12-09-loop5/38-week11-moved.png)); Undo on the middle draft also undid the third
  ([39](persona-2026-12-09-loop5/39-week11-after-undo.png), [MAZ-445]). 136 calls to intervals.icu over 11 weeks (94
  POST, 31 PUT, 11 DELETE), none failed.
- Health over the season: 3–9 s ([41](persona-2026-12-09-loop5/41-health-hrv-season.png), [MAZ-451]). Today on a
  390 px phone fits ([40](persona-2026-12-09-loop5/40-today-phone.png)).

### Peak to race morning (June 14 to July 11), on the latest master

- Every session from February to June recorded as done, one sync. Week 27, Peak: the rehearsal brick Saturday 15:00
  ([43](persona-2026-12-09-loop5/43-week27-peak.png)); the drop target names the rehearsal rule
  ([44](persona-2026-12-09-loop5/44-drag-hard-before-rehearsal.png)).
- Thursday 17:57, Saturday at 38 °C: the brick "moved indoors" to the trainer, its run off the bike still outdoors
  ([45](persona-2026-12-09-loop5/45-week27-heat.png), [46](persona-2026-12-09-loop5/46-session-brick-heat.png),
  [MAZ-453]).
- Race eve and race morning on a phone: carbohydrate loading, then the race card's fuel box in heat
  ([47](persona-2026-12-09-loop5/47-today-race-eve-phone.png),
  [48](persona-2026-12-09-loop5/48-today-race-morning-phone.png)). The "Yesterday's … was missed" rows above the race
  are as in loop run 4.

## Not filed

- **The first Garmin Run now took 59 s** (the job's own record: 01:26:54–01:27:53), right after a commute save
  re-planned the season in the background. Not reproduced: 1.0 s later, 2.8 s right after another Settings save, and
  1.3 s profiled. Loop run 4 saw 19–31 s on a first sync. Left for the owner.
- **Weeks over their target after a race change**: week 3 "6.5 h planned of 6 h", then 6.7 after a drag added 15 min to
  two swims; week 9 "7.8 of 7 h" (the commute's 80 min for 60 is explained, the rest isn't).
- **No reason for no run commutes** while running is limited (a 40-min leg over a 20-min cap); Trade-offs only explains
  the bike commutes.
- **A stale tab's Apply** shows the applied week without saying it was already applied (it's a link, not a form).
- **The trip editor's Remove and Restore** are labels for a hidden checkbox, not buttons (in [MAZ-452]'s notes).
- **A draft whose only move is now done** lingers: dragged on Monday morning, the session then done where it was;
  on Thursday the week still shows the draft, "1 session change: 1 you moved", "You placed · was Mon 5:45".
- **"Below your range" lists nights inside today's range** (62 ms with a range of 61–67): each night is against its own
  range at the time; the page doesn't say so.

## Not covered

- **Real Garmin and intervals.icu**: both stubbed (the app's own sync and send code ran against them). A real 4-year
  backfill through the sync (up to `MAX_PAGES` × 50 = 2,000 activities a run) wasn't timed.
- **Weeks 12–26 lived day by day**: recorded as done in one jump, so no drafts, trips or weather in them.
- **Storms and wind chill**: in `seed.py wx` but not run. The `wx` forecasts keep winter temperatures outside the bad
  day (2 °C in June), so only the bad day is realistic.
- **A second athlete, imports, nutrition**: not part of this persona.

[MAZ-421]: https://linear.app/mfalicoff/issue/MAZ-421
[MAZ-445]: https://linear.app/mfalicoff/issue/MAZ-445
[MAZ-446]: https://linear.app/mfalicoff/issue/MAZ-446
[MAZ-447]: https://linear.app/mfalicoff/issue/MAZ-447
[MAZ-448]: https://linear.app/mfalicoff/issue/MAZ-448
[MAZ-449]: https://linear.app/mfalicoff/issue/MAZ-449
[MAZ-450]: https://linear.app/mfalicoff/issue/MAZ-450
[MAZ-451]: https://linear.app/mfalicoff/issue/MAZ-451
[MAZ-452]: https://linear.app/mfalicoff/issue/MAZ-452
[MAZ-453]: https://linear.app/mfalicoff/issue/MAZ-453
