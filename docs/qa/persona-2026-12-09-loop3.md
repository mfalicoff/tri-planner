# Persona QA, 2026-12-09: rolling loop, run 3, persona F (the desert long-course athlete)

## The persona

**F, the desert long-course athlete.** Synthetic, 26 years old, 68 kg, very fit (about 14.6 h a week of synced
training before the plan). Different from every earlier persona on purpose:

- **A hot summer race:** "Cholla Basin 70.3" (invented), Sunday June 13, 2027, goal 4:25, in an invented desert town
  on America/Phoenix time (no daylight saving). Afternoons reach 42–46 °C (108–115 °F) by late May.
- **High volume, high intensity:** 13–16 h a week, swim the weaker sport, two upper/lower strength sessions.
- **Two other sports, both fixed:** a cycling club's hard 3 h ride every Saturday at 6:00 (tires the legs) and a
  masters swim squad Tuesday and Thursday at 5:30 (75 min).
- **Windows:** weekdays 5:00–8:00, a lunch window 11:30–13:00 and 18:30–21:00; weekends 5:00–11:00 and 17:30–20:00.
  Pool weekdays 5:30–8:00, 11:00–14:00 and 18:00–20:00, weekends 6:00–12:00. A gym, a trainer and a treadmill.
- **Miles and °F.**
- **Data:** Garmin (a stubbed Personal API, connected, broken and reconnected), intervals.icu (connected,
  switched off and on with a rotated key), MacroFactor exports with gaps (cutting toward race weight).
- **Screens:** a phone in **dark mode at 200% zoom** (320 CSS px wide), a laptop at 200% zoom (640 px), and a slow
  phone connection that sometimes drops.
- **The season after:** the day after the race, enters the next race (an Olympic in October).

Run on master at `4e42327` (December to June 14) and, after #111 and #112 merged, `0be0e44` (June 21 on, re-tests).
Screenshots and scripts are in [`persona-2026-12-09-loop3/`](persona-2026-12-09-loop3/); the crops attached to the
issues are in [`issues/`](persona-2026-12-09-loop3/issues/).

## How it was run

- **Instance.** From this worktree: `TRI_PLANNER_DB=/tmp/qaL3/f/tri.db`, port 8493 (stubs on 8494),
  `TRI_PLANNER_JOBS=0`, a synthetic password and `TRI_PLANNER_SECRET_KEY`. The server ran in UTC under libfaketime,
  restarted at each simulated time; the browser ran in America/Phoenix with Playwright's clock set to the same moment.
  Background jobs were run from Settings › Sync status (Run now, Try now), as an athlete can.
- **Every outside service stubbed, the app's own code paths kept.**
  [`serve_with_stubs.py`](persona-2026-12-09-loop3/serve_with_stubs.py) passes the app a **fake Garmin client**
  (activities from `$QA_DIR/garmin.json`, synthetic HRV, sleep and resting heart rate, a 401 or 503 on demand), so the
  real `garmin.sync` runs on Sync now and Try now; an **intervals.icu calendar** that keeps its events and logs every
  call (404 for unknown events, 503 on demand); a **forecast** read from a file by the app's own forecast job; and a town
  lookup that always returns the invented desert town.
- **Data.** [`seed.py`](persona-2026-12-09-loop3/seed.py): `pre` (8 weeks of history), `done` (each solved week's
  sessions as recorded, with **duplicates**: a run recorded by the watch and the phone, a ride recorded by a head unit
  and a virtual-ride app), `heat` (an Open-Meteo-shaped desert forecast with a monsoon storm and a dust storm), `poor`,
  and `mf` (a MacroFactor export with missing days, a week with nothing logged, and weigh-ins skipped).
  [`race_activity.py`](persona-2026-12-09-loop3/race_activity.py) adds the race as Garmin records a triathlon (a
  multisport activity and its three legs).
- **Driving it.** [`drive/`](persona-2026-12-09-loop3/drive/): `run.sh` (start, stop, seed at a fake time), `s.sh` and
  `step.py` (open a page, run a snippet, print the page; `QA_PHONE`, `QA_ZOOM`, `QA_SLOW` for throttling), `pw.py`
  (helpers, `press` for Enter on a focused button), `snippets/` (each step), `weeks.py` (every week's hours and drops),
  `zoom_sweep.py` (every page's width at 320 or 640 px), `icu.py` (what the calendar was sent and holds).

## Summary

The basics hold up for a very different athlete: setup works on a 320 px dark phone (with one awkward step), the Week
page, Move…, drafts and Apply reflow cleanly at 200% zoom, the watch calendar follows moves, failing Garmin and
intervals.icu keys are explained and recover, a MacroFactor export with gaps imports cleanly, and logging by hand
(#107) works alongside Garmin. Applying a draft while the phone drops offline shows the browser's offline page; a
reload re-posts once and the draft applies cleanly.

What this athlete runs into is about the **season's shape around real life in a hot place**:

- **The club ride wrecks Build and Peak**: because a hard, leg-loading Saturday ride rules out Sunday's long session,
  8 of 10 Build and Peak weeks drop the long brick or the race rehearsal, and race week keeps the 3 h hard club ride the
  day before the race ([MAZ-433]). Underneath, a club ride or a swim squad can't count as riding or swimming at all
  ([MAZ-434]).
- **Duplicates are added together**: a run recorded twice shows "Done 119 min" of 60, and the race, recorded as a
  multisport activity and its legs, "Done 562 min" ([MAZ-435]).
- **No heat rule**: outdoor race-pace intervals at 17:30 in 115 °F with the morning free, threshold tests at 102–103 °F,
  and "Fine to ride outside" at 108 °F ([MAZ-436]).
- **Race day is fuelled like a rest day**: 3–5 g/kg of carbohydrate on the morning of a 4 h 25 race ([MAZ-437]).
- **The season after the race**: entering the next race gives 20 weeks of Taper with no recovery; moving the start
  date fixes the phases but hides the whole finished season ([MAZ-438]).
- Workouts left on the watch after switching to FIT files only, and no way to disconnect a source ([MAZ-439]); miles
  don't reach race distances or body weight ([MAZ-440]); three screens wider than 320 px (evidence on [MAZ-416]).

| Severity | Count | Issues |
| --- | --- | --- |
| Blocker | 0 | |
| Major | 6 | [MAZ-433], [MAZ-434], [MAZ-435], [MAZ-436], [MAZ-437], [MAZ-438] |
| Minor | 1 | [MAZ-439] |
| Cosmetic | 1 | [MAZ-440] |

No 500 and no traceback in the server log all run.

### Issues filed

| Issue | Severity | Type | Title |
| --- | --- | --- | --- |
| [MAZ-433] | major | Bug, backend | A Saturday club ride that loads the legs drops the long brick from every Build week and the race rehearsal from both Peak weeks, and stays as a hard 3 h ride the day before the race |
| [MAZ-434] | major | Improvement, backend, web | A club ride or a swim squad can't count as riding or swimming: a 3 h club ride sits on top of a 2 h 40 long ride the day before and a 90-min long run straight after, and squad days get a second swim |
| [MAZ-435] | major | Bug, backend | Duplicate and overlapping synced activities are added together: a 60-min run recorded by the watch and the phone shows "Done 119 min", and a 70.3 recorded as a multisport activity and its legs shows "Done 562 min" |
| [MAZ-436] | major | Improvement, backend, web | Heat isn't a weather limit: outdoor race-pace intervals at 17:30 in 115 °F while the 5:00–11:00 window is free, a run time trial at 103 °F, and "Fine to ride outside" at 108 °F |
| [MAZ-437] | major | Bug, backend, web | Race day is fuelled like a rest day: 200–340 g of carbohydrate (3–5 g/kg) on the morning of a 4 h 25 70.3, the day before isn't raised, and nothing says what to take during the race |
| [MAZ-438] | major | Bug, backend, web | The season after the race: entering the next race says "Nothing you changed moves a session" and plans 20 weeks of Taper with no recovery, and moving the start date to fix it hides the whole finished season |
| [MAZ-439] | minor | Bug, backend, web | Switching to "FIT files only" leaves the workouts already sent on the watch, no longer updated or removed, and there's no way to disconnect Garmin or remove either key |
| [MAZ-440] | cosmetic | Bug, web | With miles chosen, race distances stay in km ("113 km", "1.9 km swim, 90 km bike, 21.1 km run") and body weight can only be kilograms |

Each was checked against every open Tri Planner issue (to MAZ-432) and the fixes merged since loop run 2 before filing.
Evidence added to [MAZ-416] (320 px: Settings 383 px wide, setup step 4 365 px with each window's Remove button off
screen, setup step 2 327 px).

## Re-tests of what merged since loop run 2 started

| PR | Issue | Verdict | What was checked |
| --- | --- | --- | --- |
| #106 | Settings saves | **Faster; one wrong message** | Saves took 0.9–3.7 s (3.6 s for an activity change on a throttled 3G connection, 400 ms latency, 50 kB/s); still nothing shows while a save runs. Entering the next race after the old one said "Nothing you changed moves a session" while 18 new weeks appeared (in [MAZ-438]). |
| #107 | Log a session by hand | **Fixed, works with Garmin too** | Session details of a missed swim test offers Log this session; "1:10", "abc", "0" and "9999" are refused with "Write the time in whole minutes, 1 to 720."; 70 min at effort 9 gives "Done · 70 of 75 min · Logged by you" and 105 TSS. A swim synced later for the same session replaced the log ("From Garmin"). |
| #111 | Test and recovery weeks within their hours | **Holds here** | Every week of the 17-week Olympic plan is at or under its hours (test week 1 "13.0 h planned of 13 h", recovery weeks 10 and 11 h). This athlete's hours are high, so the low-hours case wasn't re-run. |
| #112 | Apple Health impossible values, one token | **Fixed** | Create token submitted twice in a row: the token shown works; the redirect URL carries the form's id, not the token. A post with 0 kg and 1e308 kcal: `{"days":0,"skipped":2}`; 149.5 lb stored for the day; a wrong token gets 401. |
| #108, #110 | Drafts swap the weekend, sodium in the fuel box | **Not merged yet** | Still open when this run finished; not re-tested. |

## What happened, in order

### Setup on a dark phone at 200% zoom, Wednesday December 9, 20:00

- 320 CSS px, dark. Steps 1, 3, 5, 6 and 7 fit and read well ([01](persona-2026-12-09-loop3/01-setup-step1.png),
  [03](persona-2026-12-09-loop3/03-setup-step3.png), [06](persona-2026-12-09-loop3/06-setup-step6-added.png)).
- **Step 2** is 327 px wide: "hours" after the range is clipped ([02](persona-2026-12-09-loop3/02-setup-step2.png)).
- **Step 4** is 365 px wide: each window row's Remove button sits off the right edge and the browser zooms the page
  out, so a tap on Next once landed in the window list and the step went through with the pattern's default times
  ([05](persona-2026-12-09-loop3/05-step4-next-covered.png), [04](persona-2026-12-09-loop3/04-setup-step4-windows.png)).
  Redone with Enter on Next; evidence on [MAZ-416].
- Step 6 takes one usual day per activity; Thursday's squad was added in Settings afterwards. The summary shows
  "miles, °F … 68 kg" ([08](persona-2026-12-09-loop3/08-setup-summary.png), [MAZ-440]).
- Create my plan: Today, "Training starts on Monday, December 14"
  ([09](persona-2026-12-09-loop3/09-today-after-create.png)).

### Connecting Garmin and the first week

- Settings › Data sources: key saved, Sync now loaded 8 weeks of history. Season: "14.6 h a week over the last 6 weeks,
  1.8 h of it other cardio … Prep eases in at 12 h" ([12](persona-2026-12-09-loop3/12-season-after-sync.png)), and
  "113 km" for a race chosen in miles ([MAZ-440]).
- **Week 1** ([13](persona-2026-12-09-loop3/13-week1-phone.png)): 12 h planned on top of the club ride and the squad.
  Friday a 2 h 40 long ride, Saturday the 3 h club ride and then a 90-min long run at 9:10 ([MAZ-434]).
- **A slow, dropping connection.** Thursday's squad added in Settings over a throttled connection (3.6 s, nothing shown
  meanwhile, [14](persona-2026-12-09-loop3/14-settings-save-slow-in-flight.png)). A draft's Apply confirmed while the
  phone went offline: Chrome's offline page ([18](persona-2026-12-09-loop3/18-apply-offline.png)); a reload re-posted
  once and the draft applied, nothing doubled.

### The watch: send, move, disconnect, reconnect (Monday December 14)

- intervals.icu connected; Send workouts posted the week's 10 workouts. Move… on the long ride offered no day at all
  (every weekday window is full or too short, Saturday has the club ride). Tuesday's easy run moved to Wednesday evening
  ([16](persona-2026-12-09-loop3/16-move-long-ride.png), [17](persona-2026-12-09-loop3/17-draft.png)); the next send
  updated both moved workouts in place (two PUTs).
- **Switched to FIT files only**: the 10 workouts stayed on the calendar. The endurance swim was then moved (to Tuesday,
  straight after the squad: a squad day still takes a swim, [MAZ-434]); the watch kept the old time ([MAZ-439]).
- **Reconnected with a rotated key**: the next send updated the two moved workouts. With intervals.icu answering 503,
  Settings showed "Failing: intervals.icu is not answering properly (503). The next send tries again." and Today "Not
  sent: failed"; the next send recovered.
- **Garmin key rejected (401)**: Settings › Data sources "Failing … Garmin refused the key (401)", with Try now. A new key
  saved still showed the old failure until Try now (with jobs on, the save syncs at once), then "Connected … 9 weeks of
  history loaded".

### Duplicates and the MacroFactor export (Thursday December 17)

- Synced: Monday's run recorded by the watch and the phone, Wednesday's ride by two apps. Week 1: "Tempo or hills · 60
  min · Done 119 min", "Sweet-spot intervals · 80 min · Done 170 min", and the squad's swim merged into the endurance
  swim ("Done 135 min") ([23](persona-2026-12-09-loop3/23-week1-after-dupes.png), [MAZ-435]).
- MacroFactor export with gaps: "Imported 0 workouts and 37 days of nutrition." Nutrition copes with the gaps (a day
  with weight but no food is skipped, "6 of the 6 days logged in the last 7") and flags the deliberate deficit: "You ate
  well under what you burned … next week's hours won't go up" ([25](persona-2026-12-09-loop3/25-nutrition.png)). The
  y-axis labels are clipped at 320 px ("·1000", "300 g").
- Thresholds on a laptop at 200% zoom: FTP 290, run 6:20 /mi, CSS 1:25; zones in /mi; saved in 2.5 s.

### Peak in the heat (Monday May 24, 2027)

- Week 24 "9.9 h planned of 14 h", "Dropped: race rehearsal brick, 4 h 05"
  ([27](persona-2026-12-09-loop3/27-peak-week-heat.png)). The sweep ([`weeks.py`](persona-2026-12-09-loop3/drive/weeks.py))
  shows every Build week but the recovery weeks dropping the 250-min brick, and both Peak weeks the rehearsal
  ([MAZ-433]).
- Saturday's race-pace intervals at 17:30 outdoors in 115 °F, Sunday's ride at 17:30 in 108 °F, mornings free; session
  details: "108 °F, feels like 111 °F … Fine to ride outside", "drink about 400–800 ml an hour"
  ([28](persona-2026-12-09-loop3/28-session-heat.png), [MAZ-436]).

### Race week, race day, the day after (June 7–14)

- Race week: 5.0 h, race-pace sessions early, openers and a shakeout on Saturday, after the 3 h hard club ride. Trade-offs:
  "Hard days back to back: Sat and Sun." ([29](persona-2026-12-09-loop3/29-race-week.png), [MAZ-433]).
- Race eve: carbohydrate 410–680 g; race morning: 200–340 g, no fuelling for the race, the race card not a link
  ([30](persona-2026-12-09-loop3/30-today-race-eve.png), [31](persona-2026-12-09-loop3/31-today-race-morning.png),
  [MAZ-437]).
- The day after: "Nothing planned. The plan ended with the race on June 13."
  ([33](persona-2026-12-09-loop3/33-after-race-today.png)). With the race synced: "Done 562 min", race week "19.9 of 5.0 h
  done" ([34](persona-2026-12-09-loop3/34-race-week-after-race.png), [MAZ-435]).

### The season after (June 14–22)

- Next race entered (Olympic, October 17): "Nothing you changed moves a session", Taper 20 weeks, the day after the 70.3
  is "Week 27 of 44, Taper" with a 2 h race-pace ride two days later
  ([36](persona-2026-12-09-loop3/36-nextseason.png), [36b](persona-2026-12-09-loop3/36-nextweek20270614.png)).
- Training starts moved to June 21: Base 6 · Build 8 · Peak 2 · Taper 1, but the old season's weeks redirect to the new
  week 1 and Season starts on June 21 ([38](persona-2026-12-09-loop3/38-season.png),
  [38b](persona-2026-12-09-loop3/38-week20270621.png), [MAZ-438]).
- #107 and #112 re-tests (above), and the evening re-plan on Tuesday June 22, 18:00 with the desert forecast: nothing
  moved; the run time trial stays at 18:30 outdoors (about 103 °F) and the FTP test at 11:30 outdoors (about 102 °F)
  ([43](persona-2026-12-09-loop3/43-replan-heat.png), [MAZ-436]).

### Zoom sweep

[`zoom_sweep.py`](persona-2026-12-09-loop3/drive/zoom_sweep.py) at 320 px, dark
([`zoom/`](persona-2026-12-09-loop3/zoom/)): Today, Week, Move…, Season, Nutrition, Health, Session details and setup
steps 5–7 fit; Settings (383 px), setup step 4 (365 px) and step 2 (327 px) don't ([MAZ-416]). At 640 px
([`zoom640/`](persona-2026-12-09-loop3/zoom640/)) everything fits.

## Not filed

- **A deliberate weight cut.** The athlete cuts on purpose (about −0.3 kg a week, 800 kcal a day under). The app's
  under-fuelling rule holds the hours and says so, with a pointer to a dietitian. That's defensible for 13+ h a week;
  whether to let an athlete state a planned cut and a race weight is a product decision.
- **A replaced Garmin key still shows the old key's failure** until the next sync. With background jobs on, the save
  starts a sync at once, so it lasts seconds.
- **Prep starts below the range**: 12 h in week 1 for a 13–16 h plan and 14.6 h measured. Prep easing in is by design.
- Nutrition's charts clip their y-axis labels at 320 px, and the 7-day weight line drops sharply just before a week with
  no weigh-ins. Cosmetic, left for the next Nutrition change.
- Today shows "Not sent: failed" on an 11:30 run at 18:10 that is already over; harmless.

## Not covered

- **intervals.icu's real API and Garmin's**: both stubbed (the app's own sync and send code ran against them).
- **Apple Health through the app**: only re-tested through the API (#112).
- **Real browser zoom**: emulated as a 320 or 640 CSS px viewport; text-only scaling (Android's font size) wasn't.
- **Seed limits**: `seed.py done` records every planned session as done where it was placed; club rides and squads
  were recorded as rides and swims, which is what makes them merge into planned sessions.

[MAZ-416]: https://linear.app/mfalicoff/issue/MAZ-416
[MAZ-433]: https://linear.app/mfalicoff/issue/MAZ-433
[MAZ-434]: https://linear.app/mfalicoff/issue/MAZ-434
[MAZ-435]: https://linear.app/mfalicoff/issue/MAZ-435
[MAZ-436]: https://linear.app/mfalicoff/issue/MAZ-436
[MAZ-437]: https://linear.app/mfalicoff/issue/MAZ-437
[MAZ-438]: https://linear.app/mfalicoff/issue/MAZ-438
[MAZ-439]: https://linear.app/mfalicoff/issue/MAZ-439
[MAZ-440]: https://linear.app/mfalicoff/issue/MAZ-440
