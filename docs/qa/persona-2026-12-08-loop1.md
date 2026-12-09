# Persona QA, 2026-12-08: rolling loop, run 1, persona D (the apartment traveller)

## The persona

**D, the apartment traveller.** Synthetic, 61 kg. Lives in an apartment in an invented coastal town in the Southern
Hemisphere (Australia/Sydney time; the geocoder is stubbed). Different from every earlier persona on purpose:

- **Race:** an Olympic, "Côte Sud Olympic 🌊 — Ōtaki", Sunday April 18, 2027, goal 2:45. The local daylight-saving
  time ends two weeks before (April 4). Set up on a **Tuesday evening, December 8, with the plan starting the same
  day**. In week 6 the race is moved four weeks earlier (an earlier race in the series), then back.
- **Hours:** 5–7 h, bike the weaker sport, one strength session (no gym: bodyweight at home).
- **No indoor kit at all:** no trainer, no treadmill, no gym (an apartment: no riding indoors, nowhere to put one). So
  every ride and run is outdoors, in daylight.
- **A pool that opens only some days:** Monday, Wednesday and Friday 6:00–7:30, Saturday 8:00–10:00, closed Tuesday,
  Thursday and Sunday.
- **Windows:** weekdays 5:30–7:30 and 18:00–20:00, a lunch window 12:15–13:00 on Tuesday and Thursday only,
  weekends 6:00–11:00.
- **Other activities:** bouldering Tuesday and Thursday 18:30–20:00.
- **Travel:** a work trip every few weeks (hotel with a gym and a treadmill, no pool, no bike); Christmas Day blocked.
- **Data:** no Garmin, no watch. Apple Health through Health Auto Export (food and weight), posted by a phone app.
- **Screens:** an iPad mini in portrait (744 px) and a small Android phone (360 px); the server runs in UTC.

The run was done in a real browser (Playwright on Chromium) on a throwaway instance with synthetic data only, against
master at `a4ebe4c` and, after #102 and #104 merged, re-checked on `60e3f83`. Screenshots and scripts are in
[`persona-2026-12-08-loop1/`](persona-2026-12-08-loop1/).

## How it was run

- **Instance.** From this worktree: `TRI_PLANNER_DB=/tmp/qaL1/d/tri.db`, port 8471 (intervals.icu stub on 8472),
  `TRI_PLANNER_JOBS=0`, a synthetic password and `TRI_PLANNER_SECRET_KEY`. The **server ran in UTC** (`TZ=UTC`, like a
  small cloud host) under libfaketime, restarted at each simulated time; the browser ran in Australia/Sydney with
  Playwright's clock set to the same moment. A second throwaway instance (port 8473, fresh database) re-tested setup's
  "today" from two time zones and a mid-week start on the new master.
- **Scripts.** [`drive/run.sh`](persona-2026-12-08-loop1/drive/run.sh) (and `run_e.sh` for the second instance)
  starts the server at a fake UTC time. [`drive/step.py`](persona-2026-12-08-loop1/drive/step.py) opens one page as
  the persona and runs a snippet; every snippet used is in
  [`drive/snippets/`](persona-2026-12-08-loop1/drive/snippets/) (each setup step with its fuzzing, the trip, the
  Christmas block, drags, the phone Move…, Undo chains, race-date moves, odd activities, the weeks around the time
  change). [`drive/health_post.sh`](persona-2026-12-08-loop1/drive/health_post.sh) posts a Health Auto Export payload.
- **Stubs.** [`serve_with_stubs.py`](persona-2026-12-08-loop1/serve_with_stubs.py): intervals.icu, the forecast and
  the town lookup (every town is an invented place at about −33.9, 151.2 in Australia/Sydney). No network, no real
  keys. No seed: this persona has no watch, so everything came from the pages and the Apple Health posts.
- **Sweep.** [`sweep.py`](persona-2026-12-08-loop1/sweep.py) captured every page on a 360 px phone (light and dark),
  an iPad mini in portrait (744 px, light and dark) and landscape, and desktop dark, timing each load
  ([`sweep/`](persona-2026-12-08-loop1/sweep/)). Its overflow check compares with the device width.

## Summary

Setup on an iPad in the evening, a plan starting the same day, a work trip, a Christmas block, race-date moves and the
weeks around the end of daylight saving all worked without a single 500 or traceback (the server log stayed clean all
run). Setup now keeps everything typed through rejected steps, and offers Remove on windows; the trip editor, the
Christmas block and the drag and Move… refusals all explain themselves; outdoor sessions follow the later sunrise
before April 4 and move to 6:10–6:15 after it. Every page loads in 0.6–1.8 s (Settings up to 2.9 s).

What this athlete runs into:

- **The first week starts before the plan does**: set up on a Tuesday evening with the plan starting that day, week 1
  holds a run test on Monday (yesterday) and a swim at 6:00 that morning ([MAZ-411]; still on the new master).
- **The app assumes the Northern Hemisphere**: "Rides go outdoors May–October" puts every summer ride of a
  December–April season on the trainer ([MAZ-412]).
- **No gym means no strength, all season**, with reasons that point elsewhere ([MAZ-413]).
- **The pool is open only some days**, which can't be entered, so swims land on closed days ([MAZ-421]).
- **Apple Health** takes impossible numbers at face value (fuelling "at 3353 kg"), and a double-clicked token is dead
  on arrival ([MAZ-414], [MAZ-415]).
- **Trips keep home activities** ([MAZ-420]), and Undo still works on finished weeks and leaves them contradictory
  ([MAZ-419]).

| Severity | Count | Issues |
| --- | --- | --- |
| Blocker | 0 | |
| Major | 3 | [MAZ-411], [MAZ-412], [MAZ-413] |
| Minor | 9 | [MAZ-414], [MAZ-415], [MAZ-416], [MAZ-418], [MAZ-419], [MAZ-420], [MAZ-421], [MAZ-422], [MAZ-423] |
| Cosmetic | 1 | [MAZ-417] |

Evidence added to [MAZ-409] (Settings saves of 2.5–6.4 s with no progress shown).

### Issues filed

| Issue | Severity | Type | Title |
| --- | --- | --- | --- |
| [MAZ-411] | major | Bug, backend | A plan that starts mid-week puts week 1's sessions on days before the start and earlier today: the run test lands on yesterday |
| [MAZ-412] | major | Bug, backend | Southern Hemisphere: every summer ride goes on the trainer, because "Rides go outdoors" defaults to May–October whatever the location |
| [MAZ-413] | major | Improvement, backend, web | With no gym, strength is dropped every week of the season, and the week says "No window fit it" and "What else is on this week leaves 7.0 h of the 7 h planned" |
| [MAZ-414] | minor | Bug, backend | Apple Health import keeps impossible values (0 kg, 9999 kg, 1e308 kcal, a day a year ahead): Today then says "Fuelling at 3353 kg" |
| [MAZ-415] | minor | Bug, web, backend | Double-clicking "Create token" (or reloading after it) shows a Health Auto Export token that has already been replaced |
| [MAZ-416] | minor | Bug, web | On a 360 px phone, Settings is still 23 px wider than the screen: the sport split table and the phase bar |
| [MAZ-417] | cosmetic | Bug, web | A long activity name with no spaces runs across the Week grid and pushes its Remove button off the panel |
| [MAZ-418] | minor | Bug, web, backend | An activity that runs past midnight shows as "23:30–23:59" in the Morning row, and the next morning's intervals start four hours after it ends |
| [MAZ-419] | minor | Bug, web, backend | Undo on a finished week erases the trip but leaves its sessions where the trip put them |
| [MAZ-420] | minor | Improvement, backend, web | Days away keep the athlete's home activities, shown in the "Hotel morning" row |
| [MAZ-421] | minor | Improvement, backend, web | A pool open only on some days can't be entered, so swims land on days it's closed |
| [MAZ-422] | minor | Bug, web, backend | "Weeks start on Sunday" is saved but changes nothing |
| [MAZ-423] | minor | Bug, web | Form errors in programmer words ("invalid literal for int() with base 10: '1.5'"), and Settings shows each error twice |

Each was checked against every open Tri Planner issue before filing (MAZ-385 to MAZ-410, and the merged fixes since
pass 3). The "Next" on a session long over (seen at 21:30 on a 6:00 swim, and at 7:00 on the 6:00–6:30 swim) is
[MAZ-393], being fixed in #103, so it wasn't filed again.

## Re-tests of what merged since pass 3 (PR #101)

| Issue | Verdict | What was checked |
| --- | --- | --- |
| MAZ-389, phone overflow | **Fixed at 390 px, not at 360 px** | Setup step 6, Week and every other page are 390 wide on a 390 phone and 360 on a 360 phone. Settings is still 383 px on a 360 px phone: filed as [MAZ-416]. |
| MAZ-396, setup's "today" | **Fixed** | Server in UTC. Sydney browser on Monday December 14 at 7:00 (still Sunday in UTC): step 2 says "Today" for Monday 14. Toronto browser on Sunday December 13 at 20:00 (already Monday in UTC): "Next Monday". Step 7's time zone was preset to the browser's (Australia/Sydney). |
| MAZ-398, setup step 4 | **Fixed** | A refused Next (25:00, then overlapping windows) kept every time typed, with "Weekdays: 25:00 is not a time of day" and "Weekdays: Morning and Evening overlap". Each window now has Remove. |

## What happened, in order

### Setup on an iPad, Tuesday December 8, 21:30 (Sydney)

- **Step 1.** Olympic, "Côte Sud Olympic 🌊 — Ōtaki", April 18. A goal of "99:99" is refused clearly; "2:45" is read
  as 2:45:00. The emoji and macrons show fine everywhere afterwards.
- **Step 2.** Start today (Tuesday). Fuzzing the hours: 7 to 5 → "The fewest hours must not be more than the most";
  −1 or 0 → "Input should be greater than or equal to 3" ([MAZ-423]); a start in 2030 → "This plan would be −141
  weeks" and refused; a start five weeks in the past (November 1) is **accepted without a word** ("25 weeks before the
  race"). Going Back after a refused step asks the browser to resubmit the form.
- **Step 3.** Bike weaker, 1 strength session. "1.5" sessions → "invalid literal for int() with base 10: '1.5'"
  ([MAZ-423], [56](persona-2026-12-08-loop1/56-setup-raw-error.png)).
- **Step 4.** Weekdays 5:30–7:30 and 18:00–20:00, weekends 6:00–11:00, the weekend evening removed with its new
  Remove button, at most 2 sessions a day. MAZ-398 re-test above ([07](persona-2026-12-08-loop1/07-setup-step4-rejected.png)).
  A 5-minute window (18:00–18:05) and a 0:00–23:59 window are both accepted without a word.
- **Step 5.** The pool is open Monday, Wednesday, Friday and Saturday only: "Mon, Wed, Fri 6:00–7:30" is refused
  ("not Mon"), so it went in as every weekday ([MAZ-421], [10](persona-2026-12-08-loop1/10-setup-step5-perday.png)).
  Gym, track, trainer and treadmill all off: an apartment.
- **Step 6.** Bouldering 🧗 Tuesday and Thursday 18:30, 90 min (the second one through "Add an activity"; a
  double-click on Add adds one). The page fits at 360 and 390 px.
- **Step 7.** Time zone preset to Australia/Sydney. Weight 0, −5 and 500 refused in Pydantic's words, 61 accepted.
- **Create my plan** (double-clicked): one plan, 0.1 s, then Today. Week 1 is **December 7–13** and holds the run test
  on Monday the 7th and a swim at 6:00 on Tuesday, both before the plan existed ([MAZ-411],
  [19](persona-2026-12-08-loop1/19-week1-desktop.png), [18](persona-2026-12-08-loop1/18-after-create.png)).
  Strength is dropped "No window fit it" ([MAZ-413]).

### Settings the same evening

- **Summer rides.** With the trainer turned on, every ride of week 2 (mid-December, mid-summer here), including the
  80-min long ride on Sunday morning, goes on the trainer: "Rides go outdoors: May to October" ([MAZ-412],
  [22](persona-2026-12-08-loop1/22-w2-with-trainer-summer.png)). Turned back off for the rest of the run.
- **Apple Health.** "Create token" double-clicked: the page shows a token that was already replaced, and every post
  gets 401 ([MAZ-415]). A fresh token works. Posting kJ, lb and grams converts correctly; empty, non-JSON and
  5000-deep payloads get a clean 400. But 0 kg, 9999 kg, −500 kcal, 1e308 kcal and a date a year ahead are all stored:
  Today then says "Fuelling today at 3353 kg, 20120–33530 g carbohydrate" and Nutrition shows a 410-digit
  surplus ([MAZ-414], [28](persona-2026-12-08-loop1/28-nutrition-huge.png)). Posting the days again cleaned it up.

### Week 2: a work trip (Monday December 14, 7:00)

- Tuesday menu → Away from home…, Tuesday to Thursday, running outdoors, treadmill and gym there, one "Hotel
  morning" window 6:00–7:00. Saved in 1.5 s. The re-plan is sensible: the tempo run and (for once) gym strength go to
  the hotel mornings; the sweet-spot ride moves to Friday ("No bike where you are"), the swim to Sunday ("No pool
  where you are") ([31](persona-2026-12-08-loop1/31-w2-away.png)).
- The bouldering evenings stay on the trip days, drawn in the Hotel morning row ([MAZ-420]).
- Today at 7:00 still says "Next" on the 6:00–6:30 swim ([MAZ-393]).

### Week 3: Christmas (Monday December 21)

- Friday's Block time: 7:00 to 6:00 is refused ("blocked time ends after it starts", [MAZ-423]); 4:00 to 9:00 (wider
  than the window) removes the morning. Then both windows removed for Christmas Day: the CSS swim goes to Wednesday and
  the tempo to Saturday after the long ride, and Trade-offs says so
  ([35](persona-2026-12-08-loop1/35-w3-xmas.png)).
- **Real mouse drags** ([36](persona-2026-12-08-loop1/36-drag-1-hover.png)): every refusal is clear and immediate
  ("already a hard session on Wednesday", "Too late for 45 min" for this morning's window at 7:00, "Saturday already
  has a run").
- **Phone, 360 px, Move…**: the endurance ride to Sunday ("Morning, after the run · 6:55–7:35"), draft in 1.1 s,
  Apply double-clicked (applied once), "The app moved threshold intervals (CSS) and long run to make room"
  ([38](persona-2026-12-08-loop1/38-phone360-move.png), [39](persona-2026-12-08-loop1/39-phone360-draft.png)).
- **Undo chains.** Three quick Undo presses undid the two rows in turn (the Christmas block first, then the applied
  draft), which is what was clicked; a true double-click on one Undo undid nothing. Christmas put back by hand.
- **Weeks start on Sunday** (Settings, Wednesday): saved in 3.5 s, changes nothing ([MAZ-422]).
- **Race-date moves**: to today and to before the start, refused (each message twice, [MAZ-423]); to January 24 (7
  weeks) and March 21, re-planned (2.5 s and 4.8 s, the Season phases redrawn, weeks 1–3 kept); back to April 18
  (6.4 s). Finished weeks kept their changes throughout.

### The end of daylight saving (April 4, 2027)

- Week 17 (before): mornings start at 7:10 after the late sunrise; the race-pace intervals on Monday evening run past
  the 18:56 sunset, and Trade-offs says so. Week 18 (after): sessions move to 6:00–6:15
  ([45](persona-2026-12-08-loop1/45-w17-before-dst-end.png), [46](persona-2026-12-08-loop1/46-w18-after-dst-end.png)).
- Today at 2:45 (daylight time) and 2:15 (standard time) the same night, on a 360 px phone: the same day and sessions,
  no error ([47](persona-2026-12-08-loop1/47-today-dst-before.png), [48](persona-2026-12-08-loop1/48-today-dst-after.png)).

### Week 5: fuzzing Settings (Wednesday January 6)

- **Other activities.** 0 and 10000 minutes are stopped by the browser (min 15, max 600); a 300-character name is cut to
  60, and 60 X's run across the Week grid ([MAZ-417]); "Late-night football ⚽" Sunday 23:30 for 2 h shows as
  23:30–23:59 in the Morning row ([MAZ-418], [51](persona-2026-12-08-loop1/51-w6-late-football.png)). The Other
  activities card has no Save of its own (the Settings form is one form; any card's Save keeps it). The design has it
  that way too, so not filed.
- **Run setup again** opens on the current settings; leaving it halfway changes nothing, and finishing it re-creates
  the plan in 9 s while keeping finished weeks and their trip and Christmas changes.
- **Undo on a finished week** (week 2's trip): the record goes, the trip's placements stay ([MAZ-419],
  [54](persona-2026-12-08-loop1/54-w2-finished-before-undo.png), [55](persona-2026-12-08-loop1/55-w2-finished-after-undo.png)).

### On the new master (#102, #104)

The mid-week start ([MAZ-411]: strength on Monday December 7 for a plan starting Tuesday the 8th,
[59](persona-2026-12-08-loop1/59-e-master-week1.png)) and the trip's bouldering ([MAZ-420]: week 7,
[60](persona-2026-12-08-loop1/60-w7-away-master.png)) were checked again after pulling and still happen.

### Screens and speed

[`sweep/`](persona-2026-12-08-loop1/sweep/), every page at six sizes, signed in:

| Page | Load (min–max, s) |
| --- | --- |
| Today | 0.6–1.0 |
| Week | 1.2–1.5 |
| Session | 1.1–1.2 |
| Season | 0.9–1.4 |
| Nutrition | 1.0–1.1 |
| Health | 0.8–1.8 |
| Settings | 1.3–2.9 |
| Sign-in | 0.7–1.0 |

Only Settings overflows, at 360 px ([MAZ-416]). The iPad in portrait gets the phone's day-by-day Week list, which
reads well at that width.

## Not covered

- **Garmin and intervals.icu**: this persona has neither (both stubbed off). The send of workouts and readiness were
  covered by earlier passes.
- **The forecast re-plan**: the forecast was stubbed off.
- **Living through weeks with data**: without a watch there is nothing to sync, so weeks only passed by the clock.
  Logging a session by hand is designed (#100) but not built yet.

[MAZ-393]: https://linear.app/mfalicoff/issue/MAZ-393
[MAZ-409]: https://linear.app/mfalicoff/issue/MAZ-409
[MAZ-411]: https://linear.app/mfalicoff/issue/MAZ-411
[MAZ-412]: https://linear.app/mfalicoff/issue/MAZ-412
[MAZ-413]: https://linear.app/mfalicoff/issue/MAZ-413
[MAZ-414]: https://linear.app/mfalicoff/issue/MAZ-414
[MAZ-415]: https://linear.app/mfalicoff/issue/MAZ-415
[MAZ-416]: https://linear.app/mfalicoff/issue/MAZ-416
[MAZ-417]: https://linear.app/mfalicoff/issue/MAZ-417
[MAZ-418]: https://linear.app/mfalicoff/issue/MAZ-418
[MAZ-419]: https://linear.app/mfalicoff/issue/MAZ-419
[MAZ-420]: https://linear.app/mfalicoff/issue/MAZ-420
[MAZ-421]: https://linear.app/mfalicoff/issue/MAZ-421
[MAZ-422]: https://linear.app/mfalicoff/issue/MAZ-422
[MAZ-423]: https://linear.app/mfalicoff/issue/MAZ-423
