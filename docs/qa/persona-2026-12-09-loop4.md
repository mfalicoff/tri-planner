# Persona QA, 2026-12-09: rolling loop, run 4, persona G (the jet-lagged commuter)

## The persona

**G, the jet-lagged commuter.** Synthetic, 41 years old, 82 kg, a first triathlon. Different from every earlier persona
on purpose:

- **Lives in two time zones.** Home is an invented town on Europe/London time. Every week G flies out Monday morning to
  an invented client city on America/New_York time and flies back on Thursday's overnight flight. Away from home
  Monday to Thursday: a hotel gym with a treadmill, running outdoors, no pool, no bike.
- **Two daylight-saving changes in the season:** New York's on Sunday March 14, 2027 and London's on Sunday March 28,
  2027, two weeks in which the gap is 4 hours instead of 5.
- **Very small hours:** 3–4 h a week, the bike the weaker sport, one strength session. A sprint, "Fenmouth Sprint"
  (invented), Sunday April 25, 2027, no goal time.
- **Misses a lot.** Most trip days end with nothing done. Whole weeks go by with one or two sessions. Leans on the
  missed-session and adaptation rules and on logging by hand (often after midnight, from a hotel bed, some sessions the
  watch also synced).
- **Jet lag shows up in readiness:** poor nights after each flight, so red and yellow days come in a row.
- **Fiddles with Settings.** Once a week changes the time zone to wherever G is, and one bored Sunday tries 20–24 h a
  week, three strength sessions and every other setting to "see what happens", then puts them back.
- **Data:** Garmin (a stubbed Personal API), no intervals.icu, no imports.
- **Screens:** a laptop (1366×768) in hotels, a 390 px phone at home.

Run on master at `ecef453` (December 9 to April 25), and at `a79f11f` for the re-test of #119, which merged during
the run. Screenshots and scripts are in [`persona-2026-12-09-loop4/`](persona-2026-12-09-loop4/); the images attached
to the issues are in [`issues/`](persona-2026-12-09-loop4/issues/).

## How it was run

- **Instance.** From this worktree: `TRI_PLANNER_DB=/tmp/qaL4/g/tri.db`, port 8497 (stubs on 8498),
  `TRI_PLANNER_JOBS=0`, a synthetic password and `TRI_PLANNER_SECRET_KEY`. The server ran in UTC under libfaketime,
  restarted at each simulated time; the browser ran in Europe/London or America/New_York with Playwright's clock set to
  the same moment. Syncs were started from Settings › Sync status › Run now, as an athlete can. A second, fresh
  instance (`/tmp/qaL4/g2`, same port while the first was stopped) timed a first Garmin sync and re-tested #119.
- **Every outside service stubbed, the app's own code paths kept.** [`serve_with_stubs.py`](persona-2026-12-09-loop4/serve_with_stubs.py)
  (from loop run 3) passes the app a fake Garmin client (activities from `$QA_DIR/garmin.json`, synthetic HRV, sleep,
  resting heart rate and body battery, with poor and middling nights on the dates in `poor.txt`), an intervals.icu
  calendar (not used this run) and a town lookup with two invented places: home on Europe/London time and the client
  city ("Port Halvard") on America/New_York time. No forecast.
- **Data.** [`seed.py`](persona-2026-12-09-loop4/seed.py): `pre` (6 weeks at about 3 h, mostly weekends), `done`
  (each planned session as recorded where the week placed it; by default only Friday to Sunday, since trip days are
  missed), `add` (one activity at a local time in any time zone, for hotel sessions) and `poor` (jet-lagged nights).
- **Driving it.** [`drive/`](persona-2026-12-09-loop4/drive/): `run.sh` (start, stop, seed at a fake time), `s.sh` and
  `step.py` (open a page, run a snippet, print the page), `pw.py` (helpers, `drag` with real mouse moves), `day.sh` (a
  morning: start, sync, Today), `ff.sh` (weeks of mornings), `wk.sh` (a Week page as text), `snap.py` (every week's
  text, to diff before and after a change), `weeks.py` (every week's hours), `snippets/` (each step).

## Summary

The planner copes well with an athlete who misses a lot. The missed-session rule puts key sessions back into the
weekend week after week, red and yellow days ease hard sessions with a clear row and Undo, logging by hand works at
midnight and alongside Garmin, and churning every setting and putting it back leaves the finished weeks exactly as
they were. The 3 h weeks hold up (#111): folded minutes stay easy and each trade-off is explained. Daylight saving on
a session's night is handled. #108, #112, #116 and #119 hold in every case re-tested, but one: a swap the drop target
promises in a Peak week.

What this athlete runs into is **travel and time zones**, plus two rules that work against a jet-lagged beginner:

- **Days away have no time zone** ([MAZ-441]). A run at 19:30 hotel time lands at 0:30 the next day in home time: the
  app says it "was missed", moves it, and shows "Done at 0:30". Morning runs read "6:00–6:50 · Done at 11:05".
  Switching Settings' time zone, the only workaround, moves activities near midnight to another day.
- **Low readiness eats the threshold tests** ([MAZ-442]): red and yellow days turned all three tests into easy
  sessions in week 1 and again in week 4, and they're never made up.
- **A swap that isn't kept** ([MAZ-443]): in a Peak week, dragging the long run onto the rehearsal brick's day says
  "Swaps with the race rehearsal brick", then the draft refuses it and puts the long run on Friday at dawn, saying it
  "stays on Friday".
- **A starting figure mid-season** ([MAZ-444]): Season says "The plan starts from the 20 h a week you set" while it
  changes nothing.

| Severity | Count | Issues |
| --- | --- | --- |
| Blocker | 0 | |
| Major | 1 | [MAZ-441] |
| Minor | 3 | [MAZ-442], [MAZ-443], [MAZ-444] |
| Cosmetic | 0 | |

No 500 and no traceback in the server logs I kept: the logs were overwritten at each restart until mid-April and
appended to from then on, so earlier runs were only checked through what the pages showed (none showed an error page).

### Issues filed

| Issue | Severity | Type | Title |
| --- | --- | --- | --- |
| [MAZ-441] | major | Bug, backend, web | Days away have no time zone: a hotel run at 19:30 New York time lands on the next day at 0:30, so the app calls it missed, moves it and shows "Done at 0:30" |
| [MAZ-442] | minor | Improvement, backend, web | Low readiness turns threshold tests into easy sessions and they're never made up: two test weeks in a row end with no test, and nothing says when the tests come back |
| [MAZ-443] | minor | Bug, backend, web | Peak week: dragging the long run onto the rehearsal brick's day promises a swap the re-plan refuses; the draft puts the long run on Friday at dawn and says it "stays on Friday" |
| [MAZ-444] | minor | Bug, backend, web | Mid-season, a starting-fitness figure changes nothing, yet Season says "The plan starts from the 20 h a week you set": a 20–24 h range gives a 4.5 h week with no reason shown |

Each was checked against every open Tri Planner issue (to MAZ-440) and the fixes merged since loop run 3 before
filing. Evidence added to [MAZ-390] (test weeks at 3 h: 25 min over, explained).

## Re-tests of what merged since loop run 3 started

| PR | Issues | Verdict | What was checked |
| --- | --- | --- | --- |
| #108 | MAZ-386 | **Not fixed for the rehearsal brick** | Peak week: the long run dropped on the rehearsal brick's day is offered as a swap, then refused ([MAZ-443]). |
| #108 | MAZ-387 | **Fixed** | The long run dropped back on its own slot: no draft. |
| #108 | MAZ-400 | **Fixed** | Race-pace intervals dragged Thursday → Wednesday and applied: "You applied a draft: race-pace intervals to Wed 6:00 · The app moved threshold intervals (CSS) to make room", which matches the draft. |
| #108 | MAZ-406 | **Fixed** | Week 18: Away Tuesday to Wednesday, then Undo: the week's text is identical to before the trip. |
| #108 | MAZ-408 | **Fixed** | A draft made on Saturday of week 17 is gone on Monday; no Apply offered. |
| #111 | MAZ-390 | **Better, not quite** | At 3 h a week every test week (also the recovery week) is "3.4 h planned of 3 h", 25 min over and explained under Trade-offs; the week before is 3.0 h. Evidence on [MAZ-390]. |
| #111 | MAZ-391 | **Fixed** | Folded minutes go to "the threshold intervals (CSS)'s easy warm-up and cool-down"; main sets stay at their length (2 × 300 m at CSS in 35 min). |
| #111 | MAZ-395 | **Fixed** | The long run is on a weekend morning every week and is the week's longest run (tempo dropped into it at 3 h). |
| #111 | MAZ-401 | **Fixed** | Tests sit on separate days; no test after a run the same day. |
| #112 | MAZ-414 | **Fixed** | A post with 0 kg, 1e308 kcal and a day a year ahead: `{"days":1,"skipped":3}`, the real day kept; a wrong token gets 401. |
| #112 | MAZ-415 | **Fixed** | Create token submitted twice in a row: the token shown works. |
| #116 | MAZ-416 | **Fixed** | Settings on a 360 px phone: page 360 px wide (only the section tabs scroll inside themselves). |
| #116 | MAZ-423 | **Fixed** | "1.5" hours: "Hours a week: 3 to 30 h."; "25:00": "Weekdays: 25:00 is not a time of day. Write it like 6:30."; a race before the start, a negative FTP: each in plain words, once, under "Not saved. See what to change."; each save comes back to its own section. A strength count of 9 is stopped by the browser ("Value must be less than or equal to 6"). |
| #119 | race change mid-season | **Fixed** | Fresh instance in Build week 10: Sprint → Olympic on May 30 gives "Base 8 · Build 1 · Base 4 · Build 8 · Peak 2 · Taper 1" with "Build stopped after 1 week when your race changed…"; then the race moved to March 21 at 6:25 on a weekday: saved, no 500. |
| #120 | | Tests only | Not re-tested. |

## What happened, in order

### Setup on a laptop, Wednesday December 9, 21:00 London

- Sprint "Fenmouth Sprint", April 25, 2027, no goal; 3–4 h; bike the weaker sport; 1 full-body strength session;
  weekdays 6:00–7:30 and 18:30–21:00, weekends 7:00–11:00 and 16:00–18:00, at most 2 sessions a day; pool weekdays
  6:00–7:30 and 18:30–20:30, weekends 7:00–11:00; gym, trainer; home town on London time
  ([01](persona-2026-12-09-loop4/01-setup-step1.png), [03](persona-2026-12-09-loop4/03-setup-summary.png)). The time zone
  step guessed Europe/London from the browser.
- Garmin key saved; the first Run now took **31 s** with nothing on screen (18.7 s on a fresh instance; 1–3 s after
  that). See Not filed.
- Season: "The plan starts from your recent training: 3 h a week over the last 5 weeks." Base 8 · Build 8 · Peak 2 ·
  Taper 1 ([04](persona-2026-12-09-loop4/04-season.png)). Test weeks 3.4 h of 3 h, explained
  ([05](persona-2026-12-09-loop4/05-week1-test.png)).

### Week 1: the first trip

- Week page › Monday › Away from home: Monday to Thursday, running outdoors, treadmill, gym. The editor shows the
  home windows as "removed while away" with Restore; nothing says which clock a window is in
  ([06](persona-2026-12-09-loop4/06-away-editor.png)). G restores both (the hotel's are the same clock times). The
  bike test moved to Friday, the swim test to Sunday, the run test to Tuesday 6:00 on the treadmill
  ([07](persona-2026-12-09-loop4/07-week1-away.png)).
- Tuesday 6:00 in New York (11:00 in London), after a poor night: "Red: recover today … today's hard session is now
  easy", the run test became an easy run ([08](persona-2026-12-09-loop4/08-today-tue-ny.png)). Run at 6:05 hotel time,
  synced: matched, but **"6:00–6:50 · Done at 11:05"** ([10](persona-2026-12-09-loop4/10-session-run.png), [MAZ-441]).
- Settings › Time zone → America/New_York: "Done at 6:05". Friday at home, still on New York time: Today is right by
  luck (2:00 in New York is still Friday). Back to London on Saturday morning.
- Red Friday and red Saturday: the bike and swim tests became easy too. **Week 1 ends with no test**
  ([14](persona-2026-12-09-loop4/14-week1-sat.png), [MAZ-442]).

### Holidays, then a week of nothing (weeks 2–5)

- Weeks 2–3 done in full: "3.0 of 3.0 h done".
- Week 4 (test and recovery week): a trip G doesn't enter, nights poor then middling. The missed swim test moved to
  Friday ("It was missed"), then "Readiness was yellow two days running" eased the bike, swim and run tests one by
  one; all were then missed ([16](persona-2026-12-09-loop4/16-week4-tue.png),
  [18](persona-2026-12-09-loop4/18-week4-after.png), [MAZ-442]). Week 5 is unchanged ("None this week"): with hours
  already at the bottom of the range there's nothing to cut.
- **Logging at midnight**: Wednesday 23:59:40, the morning's CSS intervals opened, 35 min at effort 7, Save pressed
  at 00:00:05. Saved on Wednesday's session ("Logged by you at 0:00"), counted in week 5's hours
  ([20](persona-2026-12-09-loop4/20-midnight-log.png)).
- **Logged and synced**: Saturday's long run logged by hand (60 min, effort 4), then a 58-min run synced: "Done 58 min,
  From Garmin". Sunday's long ride logged as Skipped at 7:00, then ridden at 16:00 and synced: Done 85 min
  ([21](persona-2026-12-09-loop4/21-skip-then-synced.png)). Strength logged Skipped stays "It counts as missed".

### Settings churn on a bored Sunday (January 17, 19:00)

- Five saves in a row (1.5–2.1 s each): hours 20–24 with every sport weaker; 3 upper/lower strength sessions; Olympic;
  miles, °F, weeks starting Sunday; wider windows. Season explained the ramp: "At that rate the plan reaches 10 h in
  week 18: too few weeks before the taper to reach 20 h" ([22](persona-2026-12-09-loop4/22-season-churn.png)). The
  current week (Sunday evening) was re-planned to "3.0 h planned of 3.5 h", strength dropped.
- All put back (1.3–1.9 s each). [`snap.py`](persona-2026-12-09-loop4/drive/snap.py) diff before and after: weeks 1–5
  identical, week 6 has its CSS swim on Wednesday instead of Monday. Finished weeks survive churn.

### Weekend-only weeks to late March

- [`ff.sh`](persona-2026-12-09-loop4/drive/ff.sh): Monday and Friday visits, training Friday to Sunday only. The
  missed-session rule moved one or two key sessions a week into the weekend ("Wednesday: threshold intervals (CSS)
  moved to Sunday 7:00 · It was missed"), or said why it couldn't ("no open day fits a hard session: it isn't made up
  on the long-session day or after red readiness"). Most weeks ended "3.0 of 3.0 h done" or "4.0 of 4.0 h done".
- Week 8's bike and run tests were done, its swim test missed; Settings' thresholds stay empty (the stub's FIT files
  have no laps to read, so that's not a finding) ([23](persona-2026-12-09-loop4/23-settings-thresholds.png)).

### Daylight saving, Sunday March 28 (London 1:00 → 2:00)

- A "Night" window 0:30–2:30 added for that Sunday; the trainer race-pace intervals dragged into it with the mouse,
  draft applied ([24](persona-2026-12-09-loop4/24-dst-week.png), [26](persona-2026-12-09-loop4/26-draft-night.png)).
- Today at 0:20 GMT: "Night window 0:30–2:30 · Race-pace intervals 0:30–1:35"
  ([27](persona-2026-12-09-loop4/27-today-dst-0020.png)); 1:35 doesn't exist that night (the ride ends at 2:35 BST).
  Ridden 0:30–1:35 GMT, synced at 3:00 BST: matched, Done ([29](persona-2026-12-09-loop4/29-today-dst-done.png)).
  "Today" stayed Sunday across the jump.

### Moving to New York time mid-plan

- Settings › Place → "Port Halvard": time zone America/New_York, "Saved. The remaining weeks were re-solved." Every
  finished week is unchanged except the 0:30 ride, now "Synthetic bike · Not planned · 20:30" on Saturday; Sunday's
  session lost its Done ([30](persona-2026-12-09-loop4/30-today-after-move.png), [MAZ-441]). Moved back home.
- Week 16: away Monday to Thursday again. The run test, Tuesday 18:30, run at 19:30 hotel time (00:30 Wednesday in
  London): "Tuesday: run test … moved to Wednesday 18:30 · It was missed", and Wednesday's run test "Done at 0:30"
  ([33](persona-2026-12-09-loop4/33-week16-after-nightrun.png), [MAZ-441]).

### Re-tests and the end of the season (March 31 to April 25)

- Settings at 360 px and its errors (#116), the Apple Health token and impossible values (#112): above
  ([34](persona-2026-12-09-loop4/34-settings-360.png), [35](persona-2026-12-09-loop4/35-settings-error-hours.png)).
- Week 17 (Peak), drafts (#108): the swap that isn't kept ([37](persona-2026-12-09-loop4/37-drag-swap-hover.png),
  [38](persona-2026-12-09-loop4/38-draft-swap.png), [MAZ-443]); own-slot drop, Apply, a draft past its week
  ([39](persona-2026-12-09-loop4/39-applied.png), [40](persona-2026-12-09-loop4/40-week17-after-draft.png)); week 18's
  trip and Undo ([41](persona-2026-12-09-loop4/41-week18-away.png)).
- 20–24 h with a 20 h starting figure in week 18: "4.5 h planned of 4.5 h" while Season says "The plan starts from the
  20 h a week you set" ([42](persona-2026-12-09-loop4/42-week18-22h.png), [43](persona-2026-12-09-loop4/43-season-22h.png),
  [MAZ-444]). Put back.
- Race week 2.5 h, race-pace sessions early, openers Saturday at 16:00 ([44](persona-2026-12-09-loop4/44-race-week.png)).
  Race morning on the phone: "Yesterday's short shakeout run was missed", "Yesterday's ride with race-pace openers was
  missed", the race at 7:00–8:25 and 250–410 g of carbohydrate
  ([45](persona-2026-12-09-loop4/45-race-morning-phone.png); the fuelling is [MAZ-437]).

## Not filed

- **The first Garmin sync takes 19–31 s** with nothing on screen (the season is re-planned around the history it
  measures); later syncs take 1–3 s. The stub answers at once, so a real account is slower. Worth a progress sign, like
  Settings' saves got; left for the owner to decide.
- **Missed-row wording** in a test week: "Monday: easy swim moved to Thursday 18:30 · It was missed" names the session
  as it became (eased), not the swim test that was missed.
- **Times without a day**: "Logged by you at 0:00" for a log saved just after midnight, "Done at 0:30" (in [MAZ-441]).
- **Daylight saving**: "0:30–1:35" on the night 1:00–2:00 doesn't exist. A night window across the change is rare.
- **Race morning nags**: "Yesterday's … was missed" twice above the race card.
- **The year on a week across New Year** ("December 28 – January 3, 2026") is still there: already [MAZ-429].
- **Weeks starting Sunday** change the Week page's URLs but not the week: already [MAZ-422].

## Not covered

- **Garmin's real API and intervals.icu**: Garmin stubbed (the app's own sync ran against it); intervals.icu wasn't
  connected this run, so where the watch puts a trip session wasn't checked.
- **The forecast and weather re-plan**: no forecast this run.
- **Apple Health through the app**: only re-tested through the API (#112).
- **The athlete's browser time zone** is the only signal of where they are; a real phone switching zones mid-page
  wasn't emulated.
- **Seed limits**: `seed.py done` records each session where the week placed it, at the planned length.

[MAZ-390]: https://linear.app/mfalicoff/issue/MAZ-390
[MAZ-422]: https://linear.app/mfalicoff/issue/MAZ-422
[MAZ-429]: https://linear.app/mfalicoff/issue/MAZ-429
[MAZ-437]: https://linear.app/mfalicoff/issue/MAZ-437
[MAZ-441]: https://linear.app/mfalicoff/issue/MAZ-441
[MAZ-442]: https://linear.app/mfalicoff/issue/MAZ-442
[MAZ-443]: https://linear.app/mfalicoff/issue/MAZ-443
[MAZ-444]: https://linear.app/mfalicoff/issue/MAZ-444
