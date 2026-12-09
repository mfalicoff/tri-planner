# Persona QA, 2026-12-08: rolling loop, run 2, persona E (the returning masters swimmer)

## The persona

**E, the returning masters swimmer.** Synthetic, 63 years old, 70 kg. Different from every earlier persona on purpose:

- **A strong swimmer and a weak runner.** A former club swimmer (CSS about 1:28/100 m), cycles a little, and is coming
  back from an Achilles injury: **run-walk only**, runs no longer than 25–30 minutes, never more than two runs a week
  for now.
- **Two races, one after the other.** Signs up for a local **sprint** first (Sunday February 21, 2027, ten weeks
  out). In week 4, the swim club talks them into the **Olympic** at the end of May instead (Sunday May 30, 2027):
  the race distance and date change mid-season.
- **Retired, wide windows**: weekdays 9:00–12:00 and 14:00–17:00, weekends 7:00–10:00. 4–6 hours a week.
- **Masters swim** at the pool: weekdays 7:00–8:30 and 11:00–13:00, weekends 8:00–10:00. A gym and an indoor
  trainer at the community centre, no treadmill.
- **Other activities:** picking up a grandchild Tuesday and Thursday 15:00–16:30; choir Wednesday 19:00–21:00. In
  week 3 the pickups change days (deleted and added again).
- **Desktop only, keyboard only.** A 27-inch monitor (2560×1440) and a repetitive-strain injury in the mouse hand:
  everything is done with Tab, Shift+Tab, Enter, Space and the arrow keys. Never on a phone.
- **Data:** a Garmin watch (stubbed: synthetic activities and health stored the way the sync does), intervals.icu
  (stubbed). Lives in an invented lakeside town on Eastern time; the server runs in UTC.

The run was done in a real browser (Playwright on Chromium) on throwaway instances with synthetic data only.
Screenshots and scripts are in [`persona-2026-12-08-loop2/`](persona-2026-12-08-loop2/).

The run was against master at `023c273` (with #103 and #104 merged). After #106 (Settings saves re-plan less, the rest
in the background) and #107 (logging a session by hand) merged, the crash ([MAZ-424]) and the save times were checked
again on `9045463`.

## How it was run

- **Instances.** From this worktree, two throwaway instances: **E** (the persona) at `TRI_PLANNER_DB=/tmp/qaL2/e/tri.db`,
  port 8481 (intervals.icu stub 8482), and **F** (fuzzing and re-tests: season lengths, a fresh Olympic, an Ironman and a
  70.3) at `/tmp/qaL2/f/tri.db`, port 8483 (stub 8484). `TRI_PLANNER_JOBS=0`, a synthetic password and
  `TRI_PLANNER_SECRET_KEY`. The **server ran in UTC** under libfaketime, restarted at each simulated time; the browser
  ran in America/Toronto with Playwright's clock set to the same moment.
- **Keyboard only.** [`drive/pw.py`](persona-2026-12-08-loop2/drive/pw.py) adds `tab_to` (press Tab until a named
  control has focus), `walk` (every Tab stop of a page, with its label and whether a focus ring shows), `focused` and
  `date_type`. Every persona step is a snippet in [`drive/snippets/`](persona-2026-12-08-loop2/drive/snippets/) (`k1`
  to `k8` for setup, `kweek`, `kmenu`, `kmove*`, `kapply`, `kthr`, `kdel`, `kadd*`, `kswitch`), run by
  [`drive/s.sh`](persona-2026-12-08-loop2/drive/s.sh) through [`drive/step.py`](persona-2026-12-08-loop2/drive/step.py).
  [`drive/run.sh`](persona-2026-12-08-loop2/drive/run.sh) starts, stops and seeds an instance at a fake time
  (`QA_WHO=e` or `f`).
- **Several tabs.** [`drive/tabs.py`](persona-2026-12-08-loop2/drive/tabs.py) (moves from two tabs, one opened before
  the other's draft existed) and [`drive/tabs2.py`](persona-2026-12-08-loop2/drive/tabs2.py) (Apply from one tab, then
  Apply and Undo from stale ones).
- **Accessibility.** [`drive/a11y.py`](persona-2026-12-08-loop2/drive/a11y.py) checks text contrast, controls without
  a name, repeated button names, heading levels, chart names and page width on every page, light and dark, at
  2560×1440 ([`a11y/`](persona-2026-12-08-loop2/a11y/)).
- **Data.** [`seed.py`](persona-2026-12-08-loop2/seed.py) stands in for the Garmin sync (no key, no network): 8 weeks of
  swim-heavy history before the plan, each week's sessions as done with a missed long run (week 2), missed hard
  sessions (week 3), an unplanned swim, two poor nights, and a stubbed snowy forecast followed by the evening re-plan.
  [`serve_with_stubs.py`](persona-2026-12-08-loop2/serve_with_stubs.py) stubs intervals.icu, the forecast fetch and the
  town lookup (an invented lakeside place on Eastern time).

## Summary

Setup, the Week page, Move…, drafts and Apply all work from the keyboard alone, every control has a visible focus ring
and a name, and contrast passes everywhere but one bar. Two tabs moving sessions into the same draft merge correctly,
and a sync arriving while a draft is open leaves the draft intact and Apply keeps the synced sessions. The evening
re-plan moved only the session the snow forced, with a row saying so. The fixes merged since loop run 1 hold (table
below).

What this athlete runs into:

- **A Settings save can crash and stick**: moving the race date so this week becomes Prep, on a morning after a session
  has started, gives a 500, stores the date anyway and makes every later save fail ([MAZ-424]).
- **The plan ignores how little they run**: 6 h a week of mostly swimming means no run ramp at all, so 45 minutes of
  running a week becomes 2 h 20 in week 1, with a 30-minute run time trial ([MAZ-425]); and there's no way to say
  "back from injury, run-walk only" ([MAZ-428]).
- **Switching to a longer race mid-season** turns the rest of the season into one 21-week Build with no Base ([MAZ-426]).
- Keyboard and screen reader gaps ([MAZ-427]), a stale tab saying "Not saved" after a successful Apply ([MAZ-430]),
  strength silently halved ([MAZ-431]), a strength move pushing the brick to a weekday "to make room" ([MAZ-432]), and
  the wrong year on a week across New Year ([MAZ-429]).

| Severity | Count | Issues |
| --- | --- | --- |
| Blocker | 0 | |
| Major | 3 | [MAZ-424], [MAZ-425], [MAZ-426] |
| Minor | 5 | [MAZ-427], [MAZ-428], [MAZ-430], [MAZ-431], [MAZ-432] |
| Cosmetic | 1 | [MAZ-429] |

Evidence added to [MAZ-390] (a test week "85 min over its 3.58333 h"), [MAZ-423] ("Invalid isoformat string:
'12027-02-02'"), [MAZ-409] (save times before and after #106, still no progress shown) and [MAZ-407] (re-test, below).

### Issues filed

| Issue | Severity | Type | Title |
| --- | --- | --- | --- |
| [MAZ-424] | major | Bug, backend | Moving the race date so this week becomes Prep, on a morning after a session has started, gives a 500 and every later Settings save fails |
| [MAZ-425] | major | Bug, backend | Running doesn't ramp from the athlete's own running when their total hours already reach the range: a swimmer who runs 45 min a week gets 2 h 20 of running in week 1 |
| [MAZ-426] | major | Bug, backend | Switching to a longer race once Build has started makes the rest of the season Build: 21 weeks of Build and no Base, where a fresh plan has Base 10 and Build 8 |
| [MAZ-427] | minor | Bug, web | Keyboard and screen reader gaps: Week menus ignore arrow keys and Escape, three "Remove" buttons share one name, no skip link, and a Settings save drops focus at the top |
| [MAZ-428] | minor | Improvement, backend, web | No way to say running is limited (back from injury, run-walk only): the plan still sets a 30-minute run time trial, race-pace runs and a 55-minute long run |
| [MAZ-429] | cosmetic | Bug, web | A week across New Year shows the wrong year: "December 28 – January 3, 2026" |
| [MAZ-430] | minor | Bug, web, backend | Applying a draft already applied in another tab says "Not saved: no draft", and a stale Undo says "Not saved: no such move" |
| [MAZ-431] | minor | Improvement, backend, web | Two strength sessions asked for, one planned every Build week, and nothing says why |
| [MAZ-432] | minor | Bug, backend, web | Moving strength to Saturday pushes Sunday's brick to Thursday "to make room", though Sunday is then empty |

Each was checked against every open Tri Planner issue (to MAZ-423) and the fixes merged since loop run 1 before filing.

## Re-tests of what merged since loop run 1 started

| Issue | PR | Verdict | What was checked |
| --- | --- | --- | --- |
| MAZ-385, Ironman taper | #102 | **Fixed** | Ironman, 9–13 h: Peak long runs 85 and 75 min, taper long runs 80 and 70 (never longer); taper's long rides on Sundays; no stacked day. |
| MAZ-407, 70.3 Peak | #102 | **Fixed, with a note** | The day before the race rehearsal is now free. The stacking moved to the day after it (Sunday: the long run and 60-minute race-pace intervals); evidence added to the issue. |
| MAZ-402, Ironman race week | #102 | **Fixed** | "4.0 h planned of 4 h", a 70-minute race-pace ride on Monday, openers and a shakeout on Saturday. A sprint's race week is 2.5 h. |
| MAZ-393, "Next" | #103 | **Fixed** | Thursday 16:30 with nothing synced: no "Next" on the 14:00 run or the 14:50 strength. At 15:00, "Next" sits on the strength session already under way (it might say "Now"). |
| MAZ-394, swim test CSS | #103 | **Fixed** | Settings › Thresholds: 400 m 5:40 and 200 m 2:45 typed by keyboard gave CSS 1:28 and swim zones. |
| MAZ-397, beginner wording | #103 | **Fixed where seen** | Setup step 3 says "Your split in Build" for a plan with no Base. This persona has a (stubbed) watch, so the no-watch wording wasn't re-checked. |
| MAZ-404, evening re-plan | #104 | **Fixed** | Tuesday 18:00, snow forecast Friday 15:05–15:30 and a red day: only Friday's easy run moved (indoors), with the row "Friday: Easy run moved indoors · Heavy snow forecast"; nothing moved onto the day after the red day. |
| MAZ-399, starting fitness | #104 | **Not contradicted** | Set up on a Sunday and on a Monday: 6.1 h measured, matching the seeded 6.1 h. A Tuesday setup wasn't repeated. |
| MAZ-405, override at the range | #104 | **Fixed** | Override 15 h on a 9–13 h Ironman: "The plan starts from the 15 h a week you set in Settings; your synced training measured 6.1 h. Prep eases in at 8 h in week 1 and builds to 9 h." |
| MAZ-409, slow saves | #106 | **Faster, no progress shown** | 13.2 s for a race change before #106; 2.5–3.4 s after. The Save button still shows nothing while it runs. |
| MAZ-403, sodium | #104 | **Fixed** | The 4-hour race rehearsal: "Take about 300–600 mg of sodium an hour, from drinks or salt tabs; more if you're a salty sweater." |

## What happened, in order

### Setup by keyboard, Sunday December 13, 19:30

- **Sign-in**: the password field has focus on load; type, Enter.
- **Step 1.** Tab order: the distance radios (one stop), name, date, goal, Next. Sprint with the arrow keys. The date
  field is day-first in this browser; typed month-first, it became year 12027 and Next said "Invalid isoformat string:
  '12027-02-02'" ([02](persona-2026-12-08-loop2/02-setup-step1-year-12027.png), evidence on [MAZ-423]). Retyped:
  February 21, goal 1:35 ([01](persona-2026-12-08-loop2/01-setup-step1.png)).
- **Steps 2–5.** Every field and button has a name ("Fewest hours a week", "Morning from", "Remove Evening", "One
  more"). Remove on a window reloads the step with focus lost at the top. Pool hours typed with plain hyphens
  ("7:00-8:30, 11:00-13:00", "8-10") were read correctly.
- **Step 6.** Add: the time field is 24-hour here, so "0300P" stored 3:00 (my mistake, fixed by Tabbing to each Edit).
  After each Add, the form folds back into "Add an activity" and focus drops to the page; Enter inside the name field
  submits the step's Next, and the activity being typed is kept ([07](persona-2026-12-08-loop2/07-setup-step6.png)).
- **Create my plan** (5.7 s, nothing shown meanwhile): Today, "Training starts on Monday, December 14"
  ([10](persona-2026-12-08-loop2/10-today-after-create.png)).

### Week 1 (December 14): the run test, keyboard moves, two tabs, a sync mid-draft

- **The plan** ([11](persona-2026-12-08-loop2/11-week1.png)): a run time trial, a bike test and a swim test, a 55-minute
  long run and a brick: 2 h 23 of running for an athlete who runs 45 minutes a week ([MAZ-425], [MAZ-428]). One
  strength session of the two asked for ([MAZ-431]). Swimming, this athlete's strength, is 75 minutes.
- **Keyboard on the Week page**: 9 Tab stops before the first day; every card and menu has a name and a ring. The menus
  ignore arrow keys and Escape ([MAZ-427], [12](persona-2026-12-08-loop2/12-week-menu-keyboard.png)). Move… works
  fully by keyboard: the refused days aren't Tab stops, each says why ("Tuesday already has 2 sessions, the most in a
  day", "The pool closes at 13:00"), and the day links take Enter, not Space
  ([13](persona-2026-12-08-loop2/13-move-keyboard.png), [15](persona-2026-12-08-loop2/15-draft-keyboard.png)).
  Endurance swim to Monday, draft in 1.3 s, Apply through its confirmation in 2.1 s
  ([16](persona-2026-12-08-loop2/16-applied.png)).
- **Two tabs.** B opened Move… for strength before A drafted a move of the endurance ride; both moves landed in one
  draft, correctly. Moving strength to Saturday sent the Sunday brick to Thursday "to make room" ([MAZ-432],
  [20](persona-2026-12-08-loop2/20-tabs-b-draft.png)). A applied; a stale confirmation's Apply said "Not saved: no
  draft" and a stale Undo "Not saved: no such move" ([MAZ-430], [21](persona-2026-12-08-loop2/21-tabs-second-apply.png),
  [22](persona-2026-12-08-loop2/22-tabs-stale-undo.png)).
- **Sync mid-draft** (Tuesday evening): a draft open (strength back to Sunday, the brick with it), then Monday and
  Tuesday synced. The draft stayed, Monday showed "Done", and Apply kept the done sessions
  ([23](persona-2026-12-08-loop2/23-draft-before-sync.png), [24](persona-2026-12-08-loop2/24-week-after-sync-mid-draft.png)).

### Weeks 2–3: thresholds, deleting and re-adding activities, the evening re-plan

- **Thresholds** (December 21): the swim test's 400 m and 200 m gave CSS 1:28; FTP 150 W, run pace 6:45. Each save
  4.3 s ([26](persona-2026-12-08-loop2/26-thresholds.png)).
- **Week 2** ([27](persona-2026-12-08-loop2/27-week2.png)): four runs (a 45-minute race-pace run, an easy run, the long
  run, the brick's run) and one 45-minute swim.
- **The pickups change days** (December 28): both "Grandchild pickup" activities deleted (the "Delete this activity"
  boxes, 6.6 s), one added again on Monday 15:00 and Wednesday added to it through Edit › "Add a usual day". Getting
  back to Other activities after each save takes 93 Tab presses ([MAZ-427]). Week 3 re-planned around them
  ([29](persona-2026-12-08-loop2/29-week3.png)).
- **Evening re-plan** (Tuesday December 29, 18:00, two poor nights, snow forecast Friday and Saturday): Monday's missed
  race-pace run went to Thursday ("It was missed"), Friday's easy run moved indoors ("Heavy snow forecast
  15:05–15:30"), each with Undo; Trade-offs flags "Hard days back to back: Thu and Fri"
  ([30](persona-2026-12-08-loop2/30-week3-after-replan.png)). Saturday's snow was beyond the three days the re-plan
  looks at.

### Week 4: from the sprint to the Olympic

- Settings › Race by keyboard: Olympic, May 30, goal 3:20 ([32](persona-2026-12-08-loop2/32-settings-race-switch.png)).
  Saved in **13.2 s** with nothing shown on `023c273`; on `9045463`, after #106, a race-date save takes 2.7 s and a
  goal-time save 2.5–3.4 s (evidence on [MAZ-409]).
- Season: "Week 4 of 24 · Build 21 wk" with no Base ([MAZ-426], [33](persona-2026-12-08-loop2/33-season-after-switch.png));
  a fresh plan for the same race on instance F has Base 10 and Build 8. Finished weeks kept their sessions and marks.
- Week 4 became a recovery test week: "5.0 h planned of 3.6 h" and "85 min over its 3.58333 h" (evidence on [MAZ-390]).
- Week 3, seen in 2027: "December 28 – January 3, 2026" ([MAZ-429], [51](persona-2026-12-08-loop2/51-week3-header-year.png)).

### Fuzzing season lengths (instance F, Monday January 4)

| Race date | Weeks | Result |
| --- | --- | --- |
| January 4 (the start date) | 0 | "Not saved: The race must be after the training start." |
| January 10 | 1 | "Not saved: Training must start 6 to 52 weeks before the race. This plan would be 1 weeks." ("1 weeks") |
| January 24 | 3 | The same, "3 weeks" |
| November 7 | 44 | **500**, stuck until the date is put back; still on `9045463` ([MAZ-424], [45](persona-2026-12-08-loop2/45-f-500.png), [46](persona-2026-12-08-loop2/46-f-week-after-500.png)) |

A fresh setup with the same 44-week race works (Prep 5 weeks, Base 28, Build 8), but "Create my plan" took more than 15
seconds. Settings shows each refusal twice (already [MAZ-423]).

### Today, Thursday January 14

At 11:30, "Next" on the 14:00 race-pace run; at 15:00 on the strength session that started at 14:50; at 16:30 none
([50](persona-2026-12-08-loop2/50-today-thu-1130.png)).

### Accessibility sweep

Every page at 2560×1440, light and dark ([`a11y/`](persona-2026-12-08-loop2/a11y/)): no page wider than the screen,
`lang="en"`, charts named ("Weekly hours: planned and done, 24 weeks", "HRV, last 28 days"), every visible control
named. Only the Settings split bar's white labels fail contrast in light mode (2.8–3.7:1). No skip link anywhere;
headings skip levels on Week, Today, Season and Settings ([MAZ-427]).

## Not filed

- **A strong swimmer gets one swim a week.** With bike and run as the weaker sports, swimming is 12% of 6 h: one
  45-minute CSS session, and Trade-offs drops technique and the endurance swim every week. That follows the weaker-sport
  rule as designed, but a former club swimmer may want to keep their swimming; an "I want to keep swimming" floor could
  be worth a product decision.
- "1 weeks" in the too-short refusal is a small plural slip.
- The Settings Tab order puts Settings (drawn at the far right of the header) before Today; folded into [MAZ-427].

## Not covered

- **Phones and tablets**: this persona is desktop-only, on purpose; loop run 1 covered 360–744 px.
- **The watch export and intervals.icu**: stubbed, not exercised this run.
- **Seed limits**: the seed stores a brick as one "other" activity and the pickups and choir as "Other" activities, so
  finished weeks show the brick missed with an unplanned activity beside it, and the pickups "Partly · 60 min". Those
  marks come from the seed, not the app.
- **MAZ-399 on a Tuesday setup** (see the re-test table).

[MAZ-390]: https://linear.app/mfalicoff/issue/MAZ-390
[MAZ-407]: https://linear.app/mfalicoff/issue/MAZ-407
[MAZ-409]: https://linear.app/mfalicoff/issue/MAZ-409
[MAZ-423]: https://linear.app/mfalicoff/issue/MAZ-423
[MAZ-424]: https://linear.app/mfalicoff/issue/MAZ-424
[MAZ-425]: https://linear.app/mfalicoff/issue/MAZ-425
[MAZ-426]: https://linear.app/mfalicoff/issue/MAZ-426
[MAZ-427]: https://linear.app/mfalicoff/issue/MAZ-427
[MAZ-428]: https://linear.app/mfalicoff/issue/MAZ-428
[MAZ-429]: https://linear.app/mfalicoff/issue/MAZ-429
[MAZ-430]: https://linear.app/mfalicoff/issue/MAZ-430
[MAZ-431]: https://linear.app/mfalicoff/issue/MAZ-431
[MAZ-432]: https://linear.app/mfalicoff/issue/MAZ-432
