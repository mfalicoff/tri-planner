# Tri Planner designs

Every screen is designed here before it is built. Each screen is one static HTML file in [`screens/`](screens/), drawn with the shared design system in [`tokens.css`](tokens.css), and rendered to PNG at phone width (390 px) and desktop width (1280 px), in light and dark, in [`renders/`](renders/). The owner approves a design by merging it; from then on it is the target for that screen ([AGENTS.md](../../AGENTS.md), "Screens follow the designs").

All data in the designs is invented: a generic athlete training for "Lakeshore 70.3" on June 13, 2027, living in "Springfield", 74 kg, FTP 245 W, run threshold 4:45 /km, swim CSS 1:52 /100 m. The design date is Tuesday, February 16, 2027 (week 12 of 28, Base).

## Screens

Status is **draft** until the owner merges the pull request that adds or changes the screen, then **approved**.

| Screen | File | What it is for | States | Status |
| --- | --- | --- | --- | --- |
| Today | [today.html](screens/today.html) | The phone home screen in the morning: what to do today and how. Sessions by slot with targets and where they happen, readiness with its reason, fuelling targets, the forecast for outdoor sessions, other activities, tomorrow. | `default` (one done, one changed with undo, an other activity, yesterday missed), `long-day` (fuelling during a long session), `low-readiness` (red: the hard session became easy), `rest-day` | draft |
| Week | [week.html](screens/week.html) | The solved week. A grid on desktop (days across, morning, midday and evening down) and a day-by-day list on phone. Done, partly done and missed; the forecast and readiness per day; changes the app made with their reason and undo; trade-offs; other activities and blocked time for this week only. | `default`, `overfull` (a week that drops and shortens sessions) | draft |
| Session details | [session.html](screens/session.html) | One session: warm-up, main set and cool-down with zone targets and a workout profile; where and why it was placed; fuelling for sessions over 90 minutes; the forecast for outdoor ones; whether it is on the Garmin watch, with Send now and Download FIT file; planned against done once done. | `upcoming` (updated on the watch), `done` (planned against actual), `long` (outdoor, forecast and fuelling, not sent yet), `watch-failed` | draft |
| Season | [season.html](screens/season.html) | The whole plan: phases on a timeline with test weeks, weekly hours planned against done, fitness, fatigue and form (actual, then projected to race day), and the race-split estimate against the goal time. | `default` | draft |
| Nutrition | [nutrition.html](screens/nutrition.html) | The last 4 weeks: energy balance per day, carbohydrate against its target range, the 7-day weight trend, daily averages against targets, and the under-fuelling warning. | `default`, `empty` (no nutrition source connected) | draft |
| Settings | [settings.html](screens/settings.html) | Everything the plan uses, in sections: race; hours and sports (with the Advanced split); thresholds and zones; strength; weekly routine and slot times; facilities and home equipment; other activities; location and units; data sources (Garmin key, entered in the form, and its expiry, Send workouts to Garmin, Health Auto Export URL and token, MacroFactor import, weather); sync status; rules (Advanced); export and delete. | `default`, `confirm-delete` | draft |
| First-run setup | [setup.html](screens/setup.html) | Seven steps with Back and Next, then a summary where the athlete sets the password and creates the plan. | `step-1` race, `step-2` start and hours, `step-3` sports and strength, `step-4` weekly routine, `step-5` facilities, `step-6` other activities, `step-7` location and units, `summary` | draft |
| Sign-in | [sign-in.html](screens/sign-in.html) | The password screen in front of every page. | `default`, `wrong-password` | draft |
| Empty and error states | [states.html](screens/states.html) | States that cut across screens. | `no-sources` (a planner with no data sources), `key-expiring` (the Garmin key expires in 14 days), `sync-failing` (Garmin sync failing, as Settings shows it) | draft |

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
- **Navigation**: phone has bottom tabs (Today, Week, Season, Nutrition) and Settings in the header on every screen; desktop has the same tabs in the top bar, with Settings on the right. Setup and sign-in have no navigation.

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
2. `scripts/design_parity.py` runs the app on a free port, signs in, and captures each state at the renders' sizes (390 px at 2x and 1280 px, light and dark) with the same Chromium the renders use: the Nix dev shell's (`TRI_PLANNER_DESIGN_CHROME`), in CI too. Another Chromium build places glyphs a little differently, which alone moves the difference by a few percent.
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
