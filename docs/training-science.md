# Training science

What the plan, the scheduler's rules and the nutrition targets rest on, and how strong that backing is. The overall shape follows well-supported research. The exact numbers inside it (penalty weights, session caps, readiness thresholds) are judgment calls, so they are settings, not constants. Change a rule here and in the code together.

Sources were checked against PubMed or the publisher on 2026-12-06; sources 52–62 on 2026-12-07.

## Plan and scheduler

| Part of the plan | Backing | Evidence |
| --- | --- | --- |
| About 80% of training easy | Elite endurance athletes do about 80% of sessions at low intensity [2]; runners who added easy volume raced faster [3]. Polarised training beat threshold training in small trials [4, 5], but across studies polarised and pyramidal splits come out about equal [6, 7]. The plan's split is pyramidal. | Good |
| Phases from general to race-specific; 3 loading weeks and 1 recovery week | Periodisation is long-standing coaching practice. The fitness–fatigue model [8] explains why recovery weeks let fitness show. The 3:1 rhythm itself is convention. | Moderate for phases; weak for 3:1 |
| Two-week taper, volume cut 40–60%, intensity and frequency kept | Meta-analysis of tapering [1]. | Good |
| Ramp and fatigue limits (fitness +7 a week, form below −30) | Built on the fitness–fatigue model [8]. The thresholds are rules of thumb; a related load ratio is unreliable for injury prediction [9]. How the plan reacts is in [Adapting the plan](#adapting-the-plan). | Weak: settings |
| Starting volume: a plan starts near the athlete's recent weekly hours (the average of the last 6 weeks, at least 4 weeks of history), or a figure the athlete sets in Settings (which always wins); the figure is measured again when a sync or import brings history before the end of the plan's first week, and kept from then on; with recent training under 75% of the lowest weekly hours, a short Base block comes before Build, taken from Build while Build keeps 3 weeks; the taper cuts from the athlete's own peak | Without synced history the plan starts at the low end of the athlete's own range. The 6-week window and 75% are judgment calls. The athlete's own figure is there because synced history misses training done without a watch. | Weak: settings |
| Other cardio counts toward the starting figure at a weight: rowing, cross-country skiing, elliptical and stair climbing 0.75; team and racket sports (hockey, soccer, tennis), hiking, skating and paddling 0.5; walking, yoga, climbing and strength 0. The athlete's other activities in Settings count by their intensity: hard 0.5, moderate 0.25, easy 0. A week's other cardio is the larger of its synced activities and the usual week in Settings, so a game counts once | Fitness gained in one endurance mode carries over to another only partly: some of the VO2max gain transfers, most clearly from running, and never more than training in the sport itself [52]; muscle adaptations stay specific to the mode [53]. Intensity comes from the Compendium of Physical Activities [54]: ice hockey 8–10 METs, a rowing machine 5–11, cross-country skiing 6.8–11.3, an elliptical 5–9, hiking 5.3–7.8, soccer 7–9.5, tennis 4.5–8 and brisk walking 4.8, against about 9.3 for running at 10 km/h and 7–8 for moderate cycling. A hockey player is on the ice for only 15–20 minutes of a 60-minute game, in 30–80-second shifts [55], so an hour of hockey holds much less continuous work than an hour of running. No study gives a conversion factor: the weights are judgment calls that put continuous whole-body work above intermittent sports and leave out light activity. | Weak: settings (`service.OTHER_CARDIO`, `service.ROUTINE_WEIGHT`) |
| Separate ramps: running climbs by 10% a week at most (at least 15 minutes) from the athlete's own recent running until it reaches its share of the week; the week as a whole by 15% at most (at least half an hour), the extra going to the swim and bike; recovery weeks don't climb | Running causes most triathlon injuries: 45–92% of injuries in short-course triathletes [58], and 59–64% against 16–35% for cycling in a survey of elite and club triathletes [57]. For running, novices who raised weekly distance by more than 30% over two weeks had more injuries of some kinds than those under 10% [47], though a strict 10% rule didn't prevent injuries [48]. In a cohort of 5,205 runners, a single run more than 10% longer than the longest run of the previous 30 days raised the injury rate (hazard rate ratio 1.64 for a 10–30% spike), while week-to-week ratios showed no relationship [59]; so the 10% cap is cautious, not a proven threshold, and a load ratio predicts injury poorly [9]. For total load, team-sport modelling put injury risk at 21–49% after weekly increases of 15% or more, against under 10% for steadier loads [56], but those figures are unpublished observations from football, not endurance sport. No study has tested ramp rates for swim or bike volume. The 15% is a judgment call: faster than running, since most added hours are swim and bike, and no faster than the figure the team-sport data warns about. | Moderate that running is the injury risk; weak for both rates: settings (`plan.RUN_RAMP_PER_WEEK`, `plan.RAMP_PER_WEEK`) |
| A minimum long run per race: 30 min for a sprint, 45 for an Olympic, 60 for a 70.3, 75 for an Ironman (custom distances in between, by the run leg), even when the run ramp would give less; the long run is always the week's longest run | No peer-reviewed study sets a minimum: a 2026 systematic review of 70.3 research found the evidence limited and gives no long-run guidance [62]. Coaching sources put long runs at 25–50 min for a sprint, 60–90 for an Olympic, 75–120 for a 70.3 and 90–180 for an Ironman [60], and the longest 70.3 training runs at 1.5–2.5 hours [61]. The floors sit at or below the low end of those ranges, as a starting point for a fit athlete with little synced running. A floor can make the long run jump past the athlete's recent longest run, which [59] links to injury, so for an athlete coming back to running after a long break the floor is a trade-off: their own starting figure in Settings doesn't lower it. | Weak: expert opinion (`races.Caps.min_long_run`) |
| Swim threshold sets at CSS | Critical swim speed tracks the lactate threshold (r = 0.95) and 400 m speed [10, 11]. | Good |
| Bricks in Build and Peak | Running after cycling costs 1.6–11.6% more energy and changes stride in many triathletes [12, 13]. Direct evidence that bricks improve race results is missing. | Moderate |
| Long-session caps (run about 2 h, ride about 4 h for a 70.3) | Coaching convention, to limit injury risk and recovery cost. | Weak: settings |
| Three heavy strength sessions a week | Heavy strength training improves running and cycling economy [14]. | Good |
| No leg strength the day before a long session; strength on hard days | Strength and endurance training interfere, mainly with running and frequent, long endurance work [15]; the effect on muscle growth alone is smaller than once thought [16]. The exact rules are design choices. | Moderate; rules are judgment |
| Hard days not back to back; one hard session a day | "Hard days hard, easy days easy" from the intensity-distribution literature [2]. | Moderate |
| Readiness from overnight HRV, sleep, resting heart rate and body battery | HRV-guided training helped in small trials [17, 18] and shows a small benefit for VO2max in a meta-analysis [19]. The app's scoring is its own heuristic ([Readiness](#readiness)). | Moderate; scoring weak |
| Test weeks: one in Prep (its second week), then the recovery week that closes each Base and Build block | Thresholds change with training, so zones and load need retesting; testing when rested gives a truer result. The timing is coaching practice. | Weak: convention |
| Tests and key intervals on fresh legs. Hard rule: a threshold test never comes after leg strength or a long session the same day; it goes first or on another day. Soft rules: a test on the same day as a hard other activity, and a bike or run test the day after leg strength, a long session or a hard or leg-loading activity, or on the same day as a leg-loading one, cost `test_not_fresh` (12: above every other soft rule, below dropping the test or a strength session) and say so in the trade-offs; a key interval session after leg strength earlier the same day costs `key_after_strength` (4). Strength later the same day, after the key session, is still the preferred pairing | A single resistance session impairs endurance performance for 24–72 h and sometimes longer, through residual neuromuscular fatigue, muscle soreness, poorer economy and lower glycogen [64]; running performance and economy suffer when strength comes first, less when endurance comes first [65]. Muscle damage cut 20-minute cycling time-trial power 48 h later while perceived effort stayed the same [66], which is how a test on tired legs reads low without feeling different. Separating the two by 6–24 h, or doing the endurance work first, limits the interference [67]. A test sets every zone for the next block, so a low result costs weeks of too-easy training: ordering within the day is always possible, so it is a hard rule; the day-before rules can collide with a full week (three strength sessions, two long sessions, a weekly game), so they stay soft and say what they gave up. The swim test is exempt from the day-before rules: the legs carry little of it. The weights are judgment | Moderate for the fatigue; the rules and weights are judgment |
| Long sessions in the morning, before strength, and outdoor sessions in daylight. Soft rules: a long session starting at noon or later costs `long_late` (2); a long session after strength earlier the same day costs `long_after_strength` (3); an outdoor run or ride (the part in a window) before sunrise or after sunset at the athlete's location costs `outdoors_after_dark` (2), so with a daylight window free the session goes there, and with a treadmill or gym it may go indoors instead. Each says so in the trade-offs. Sunrise and sunset are computed in the app from the location's coordinates (NOAA solar equations); no location, no darkness rule. Commute legs keep the commute's own times | Strength before endurance work impairs it for hours to days [64, 65], and doing the endurance work first limits the interference [67]: the same reason as the key-session rule, softer because a long session is aerobic. Pedestrians are up to about seven times more likely to be killed in the dark than in daylight at the same time of day, measured across daylight saving changeovers [68]; a runner or rider on the road shares that risk. A morning start for long sessions is coaching convention (more of the day for recovery and fuelling, and the race starts in the morning). The weights are judgment, below every hard rule and below dropping a session | Moderate for the order and for darkness; the weights are judgment |
| Commutes as easy aerobic volume: endurance and recovery runs and rides (strides at most) go on fixed-length legs to work and home, the rest of the session in a window that day (at least 20 minutes), long sessions never split; a small bonus for commuting, below the weather and spacing penalties | Most of a triathlete's volume is easy [2, 3], and regular cycle commuting alone raised the fitness of untrained employees [49]; its health benefits are well documented [50]. Intervals, tempo and race-pace work stay off the commute: traffic, stops and lights break up the efforts, and a backpack raises the energy cost and changes the gait [51], so target paces and power aren't reliable. Long sessions keep their purpose (continuous duration) whole. The legs plus the rest count as the session's time and load. The 20-minute shortest rest and the bonus are judgment calls. | Moderate for easy volume; rules are judgment (settings) |
| Weather and other-activity rules | Safety and the athlete's routine. Commute legs follow the same weather limits unless the athlete allows bad weather. | Not science |

## Training load

Thresholds (FTP, threshold heart rate, run threshold pace, swim CSS) are the athlete's own, entered in Settings after each test week. Without them, heart rate comes from Garmin's zones.

Training load (`src/tri_planner/load.py`) puts every session on one scale, the training stress score (TSS): hours × IF² × 100, where the intensity factor IF is the session's fraction of threshold, so an hour at threshold is 100 [28]. Each activity is scored with the best data it has, in this order.

| Part of the load model | Backing | Evidence |
| --- | --- | --- |
| Rides with a power meter and a known FTP: IF = normalised power / FTP. Normalised power is the 4th-power mean of the 30-second rolling average. | Coggan's power-based model [28]. Widely used in coaching; its scaling was not validated in controlled trials. | Moderate |
| Runs with a known threshold pace: IF = grade-adjusted speed / threshold speed, squared like power | The same model applied to pace (coaching software convention). With altitude in the FIT file, each stretch of at least 20 m counts as the flat distance that costs as much, from Minetti's energy cost of running at a gradient (held within the measured ±45%) [34]. The cost curve was measured in a lab at slow speeds; it rewards steep descents more than runners feel. | Weak for the TSS model; moderate for the cost curve |
| Swims with a known CSS: IF = speed / CSS speed, **cubed**, because drag grows steeply with speed | Coaching software convention; CSS itself tracks threshold well [10, 11]. | Weak |
| Otherwise heart rate: IF = (average − resting) / (threshold − resting), the share of the heart rate reserve [29] up to threshold, capped at 1.5 | Threshold from Garmin's zones: its lactate threshold heart rate, else the floor of zone 5, else 90% of the maximum. Resting from Garmin's zones or the median of the last 14 days. Average heart rate understates intervals. | Weak: a heuristic |
| Strength, other activities, and anything without power, pace or heart rate: duration × perceived effort | Session RPE (duration × perceived effort) tracks heart-rate-based load across many kinds of exercise [30]. Effort comes from the other activity's intensity in Settings when its name matches, else moderate (strength, other) or easy (swim, bike, run). | Moderate for the method; defaults are judgment |
| Planned sessions: duration × IF² × 100 with easy 0.65, moderate 0.8, hard 0.9 (42, 64 and 81 per hour); a race at 0.95 up to 1.5 h, 0.88 up to 3 h, 0.8 up to 6 h, then 0.7 | Rules of thumb for projecting, not measurements. | Weak |
| Fitness = 42-day and fatigue = 7-day exponentially weighted average of daily TSS (each day moves 1/42 and 1/7 of the way); form = fitness − fatigue; both start at zero on the first synced activity | The fitness–fatigue model [8]; the 42 and 7 days are the common convention (the original model fitted constants per athlete). Today counts what was done, or what is planned if nothing is done yet. Race-day form is the form going into race day. | Moderate for the model; constants are convention |

## Zones and tests

Zones (`src/tri_planner/zones.py`) and the tests that set them. Five zones per sport, shown in Settings.

| Part | Backing | Evidence |
| --- | --- | --- |
| Bike test: 20-minute all-out time trial, FTP = 95% of its average power | Allen and Coggan's protocol [28]. FTP20 correlates highly with 60-minute power and the maximal lactate steady state, but individual differences are wide [31, 32], and it can overestimate the steady state [33]. | Moderate as an estimate; weak for one athlete |
| Bike power zones at 55, 75, 90 and 105% of FTP (recovery, endurance, tempo, threshold, VO2 max) | Coggan's training levels [28, 35]; levels 6 and 7 are folded into zone 5. | Convention |
| Bike heart rate zones at 68, 83, 94 and 105% of threshold heart rate, when there is no FTP | Coggan's heart rate levels [35]. | Convention |
| Run test: 30-minute solo time trial; threshold pace is the average pace of the whole 30 minutes (threshold heart rate is the average of the last 20) | Friel's field test [36]. | Weak: field convention |
| Run pace zones at 129, 114, 106 and 99% of threshold pace (time per km) | Friel's pace zones, with his 5a–5c folded into zone 5 [36]. | Convention |
| Swim test: 400 m and 200 m time trials, CSS pace per 100 m = (400 m time − 200 m time) / 2 | Critical swim speed is the slope of distance against time over maximal swims [10, 11]; the two-distance version is the common coaching shortcut. CSS tracks the lactate threshold [10, 11]. | Good for CSS; the two-distance shortcut is convention |
| Swim zones at CSS + 18, + 7, + 3 and − 2 s per 100 m | CSS-based pace bands are coaching convention; the offsets are the app's. | Weak: judgment |
| Results read from the synced test activities (`threshold_tests.py`), for the athlete to confirm: FTP from the best 20 minutes of power, threshold pace from the most distance in 30 minutes, CSS from the fastest laps of about 400 m and 200 m (±10 m) | The same protocols as above, read from the FIT file instead of typed in. The swim needs a lap pressed after each time trial. | As above |

## Workouts

Each session's structure (`src/tri_planner/workouts.py`): a warm-up, a main set and a cool-down, scaled to the session's placed minutes, with targets as the zones above. Today and the session details show them in the athlete's watts and paces; with no threshold, heart rate from the threshold heart rate (not for swims), else perceived effort (RPE 1–10, two points per zone). Session details, Today's one-line summary of the main set, the watch's FIT file and intervals.icu all come from the same steps.

| Part | Backing | Evidence |
| --- | --- | --- |
| Warm-up of about 10–20% of the session in zones 1–2, longer before intervals; cool-down of 5–15 minutes in zone 1 | Common coaching practice. | Convention |
| Before bike intervals the warm-up starts easy (a third in zone 1) and builds into zone 2 | An active warm-up at low to moderate intensity improves the performance that follows, more so when it doesn't fatigue [44]. The split is the app's. | Moderate for warming up; the split is judgment |
| A bike cool-down of 10 minutes or more spins down from zone 2 to zone 1; run and swim cool-downs are relaxed, by feel | Common coaching practice. | Convention |
| Swims are written in metres, as pool sessions are: an easy swim then drills or builds to warm up, an easy swim (and kick after a CSS set) to cool down. The metres come from the CSS (2:00 /100 m without one) so the swim fills its minutes, and the easy swims take up what the set leaves | Pool sets are written by distance in coaching practice. The paces assumed for each zone, drills and kick are the app's. | Convention; the paces are judgment |
| Endurance swim: about 70% of the session as 500 m repeats (400 m under 50 minutes, 200 m under 35) in zone 2 with 30 s rest | Aerobic volume in repeats with short rest is common practice. The share and lengths are the app's. | Judgment |
| Sweet spot: 12-minute repeats at 88–93% of FTP with 4 minutes easy | Coggan's "sweet spot" between tempo and threshold [28]. Repeat length and rest are the app's. | Convention |
| CSS repeats of 200 m at CSS (zone 4) with 20 s rest, about 40% of the session (6 × 200 m in 60 minutes), each repeat's time shown from the CSS pace | Swimming at CSS with short rests is how CSS sets are usually given [10, 11]. The share is the app's. | Convention; the share is judgment |
| Tempo: 8-minute repeats in zone 3 with 2 minutes easy, or the same efforts uphill | Coaching practice [36]. | Convention |
| Race pace: with a goal time, each leg's share of the goal (see "Goal time"); without one, the race type's effort (the table below); ±2% of FTP or threshold speed, ±2 s per 100 m | The same race efforts as the estimate. | Judgment |
| Strides: 6 × 20 s fast and relaxed after an easy run, with a minute's walk between; hill strides 8 × 15 s up a gentle hill, walking back down | Common running practice. | Convention |
| Tests: the protocols in the table above, between a warm-up and a cool-down | As above. | As above |
| A recovery week's hard session, made easy by the plan, is held steady in zone 2 | Recovery weeks drop intensity. | Convention |


### Variety

Interval sessions, swims and easy runs with strides come in versions with the same purpose and about the same load, so training isn't the same sessions every week (`variants` in `workouts.py`; the choice in `planner.variant_of`). Sweet spot as 3 × 12, 4 × 9 or 2 × 18 minutes; race-pace intervals in 15-, 10- or 20-minute repeats; tempo as 8-, 12- or 6-minute repeats; CSS sets as 200, 100 or 400 m repeats; endurance swims as 500, 300 or 1,000 m repeats; easy runs with strides, hill strides or a progression finish. A version keeps the base version's work time or metres (its repeats adjusted to the minute, or to a pool distance), so the stimulus stays the same, and splits it into a different number of repeats: more, shorter ones or fewer, longer ones (one continuous block at the shortest lengths), with rest in proportion to the repeat. Versions that differ only in a repeat's length or its rest (2 × 11 minutes with 3 or 4 minutes easy) feel like the same session, so a version that would come out with the same structure as another at a session's length, or doesn't fit it, isn't offered there.

| Part | Backing | Evidence |
| --- | --- | --- |
| Varying the sessions | Supporting variety in exercise increased adherence in a randomised experiment, through the variety people perceived [45], and more variety went with more physical activity in a cross-sectional study [46]. Both are in non-athletes. | Weak to moderate for athletes |
| The stimulus held constant: each version within 10% of the base's stress and its minutes in zones 3 to 5 (or 5 TSS and 4 minutes on short sessions) | Training load and intensity drive adaptation (see "Training load"); keeping them equal means the versions change the session's shape, not the plan. The tolerance is the app's, checked by the tests. | Judgment |
| Progression first: versions follow the session's planned minutes, which grow through each block | As the plan's phases above. | As above |
| The version is chosen from the season, not at random: never the same as the week before, the base version in recovery, test, race and taper weeks, and tests and race rehearsals never vary. "Try another version" picks the next one for that session only | Keeps re-solves (weather, adaptation rules) from reshuffling a planned session, and keeps the simpler weeks simple. | Judgment |

Session details show why each session is in the plan, after the week's phase ("Base · builds threshold"). The purposes live with the workout library (`purpose` in `workouts.py`):

| Purpose | Sessions | Backing | Evidence |
| --- | --- | --- | --- |
| builds threshold | Sweet-spot intervals, CSS swims, tempo or hills | Work near FTP, CSS or threshold pace is how threshold is trained [10, 11, 28, 36]. | Convention |
| builds endurance; easy volume; recovery | Long and endurance sessions; easy sessions; the easy versions the rules swap in | Most endurance training is easy, long work [2, 3]. | Moderate |
| race pace; race-specific endurance; race sharpening | Race-pace sessions, long rides with race-pace efforts, openers and shakeouts | Specific work at the race's pace before the race, as in the plan's phases (see "Goal time"). | Convention |
| running off the bike; race rehearsal | Bricks | Running after cycling changes economy and stride [12, 13]. | Moderate for the effect; weak for the benefit |
| sets your zones | Test sessions | The tests in "Zones and tests". | As above |
| technique; easy volume and leg speed | Technique swims; easy runs with strides | Common coaching practice. | Convention |
| strength and durability | Strength | Heavy strength training improves running and cycling economy [14]. | Good |
| recovery week | A hard session a recovery week makes easy | Recovery weeks drop intensity. | Convention |

A done session marks each step from the laps in its FIT file: a watch following the workout records a lap per step, matched by order, each within 25% of its step's planned time or distance (rests looser). A step done to 90% gets a tick; less shows what was done. Laps that don't follow the steps give no marks. This reads what was done and changes nothing in the plan.

## Race estimate

The Season page's race-split estimate (`races.estimate`) holds each leg at a share of threshold that falls with race length, and adds the transitions at their typical length. Legs without a threshold use the typical pace.

| Distance | Swim | Bike | Run |
| --- | --- | --- | --- |
| Sprint | CSS + 2 s /100 m | 92% of FTP | 100% of threshold speed |
| Olympic | CSS + 5 s | 85% of FTP | 95% |
| 70.3 | CSS + 9 s | 77% of FTP | 90% |
| Ironman | CSS + 12 s | 68% of FTP | 80% |
| Custom | interpolated by each leg's distance | | |

| Part | Backing | Evidence |
| --- | --- | --- |
| Bike shares of FTP by distance | Coaching guidance puts a 70.3 at 72–85% and an Ironman at 60–75% of FTP [37]; Ironman age-groupers ride at an intensity factor near 0.7. Sprint and Olympic figures are common coaching guidance without a primary source. | Weak: guidance |
| Run and swim shares | Coaching guidance gives long-course run targets by heart rate, not pace [37]; the pace shares and swim offsets are the app's judgment. | Weak: judgment |
| Bike speed from power on a flat, windless course: wheel power = rolling resistance + air drag, with CdA 0.32 m², Crr 0.005, 97.6% drivetrain, the rider's weight (75 kg if unknown) plus 10 kg | The road cycling power model [38]. Measured CdA runs about 0.26–0.46 m² and Crr 0.004–0.009 in amateur riders [39]; the figures here suit an age-grouper on aero bars. Hills, wind and heat are left out, as the page says. | Good for the model; parameters are assumptions |

## Goal time

A goal time (optional) sets the race-pace targets and moves the sport split; the weekly hours stay the athlete's range (`races.py`, "Goal time").

- **Split per leg.** The goal splits over the legs in proportion to their typical times at the reference paces (swim 2:00 /100 m, bike 31 km/h, run 5:15 /km, transitions at their typical length).
- **Race-pace targets.** Race-pace intervals, race-pace runs and rides, openers and race rehearsal bricks hold each leg's goal pace: the swim pace and run pace that finish the leg in its share, and the power that holds the bike leg's speed on a flat course (the estimate's model, inverted). A leg already ahead of its goal keeps today's estimate, so race pace never drops below what the athlete can hold; a leg without a threshold keeps the race type's effort.
- **Gap to the goal.** Today's estimate per leg against its goal; the leg furthest behind, by at least 2% of its goal time, gets more of the split the same way a weaker sport does (4 points), unless it is a weaker sport already or the athlete set their own split. The thresholds change after each test week, so the emphasis does too.
- **Realism.** Each threshold improves by at most this much per week left (race week excluded); a leg whose goal needs more is out of reach. Its race-pace target is then what it can reach, and the Season page suggests a realistic goal: each leg's goal, or its reachable time where that is slower, rounded up to the minute.

| Threshold | Prep and Base | Build | Peak and Taper |
| --- | --- | --- | --- |
| FTP (watts) | +1% a week | +0.5% | none |
| Run threshold (speed) | +0.75% | +0.4% | none |
| CSS (speed) | +0.5% | +0.25% | none |

| Part | Backing | Evidence |
| --- | --- | --- |
| Weekly improvement figures | Trained cyclists gain a few percent of FTP over 8–12-week blocks, more when less trained, less near their ceiling; the app's figures are generous for a beginner's first season and optimistic for an experienced athlete. They only decide when to call a goal out of reach. | Weak: judgment |
| Moving the split toward the leg furthest behind | The same rule as weaker sports: more time where the gap is. | Weak: judgment |
| Never adding hours to chase a goal | The hours range is the athlete's; more volume is the athlete's choice, not the app's. | Design rule |

## Readiness

Garmin's Training Readiness isn't in its Personal API, so the app scores readiness itself (`src/tri_planner/readiness.py`) from the daily data the Garmin sync stores. Each signal is compared with the athlete's own baseline over the 28 nights before the day, and is either normal or clearly off. Two signals clearly off make the day red, one makes it yellow, none green. Missing data never counts as off; a signal without at least 14 nights of history isn't judged; a day with nothing to judge has no readiness. Every threshold below is a setting (`Settings.readiness`).

| Signal | Clearly off when | Backing | Evidence |
| --- | --- | --- | --- |
| Overnight HRV (Garmin's last-night average) | Below its normal range: the 28-night mean − 1 standard deviation. The 7-night mean is kept as the baseline shown beside it. | Day-to-day HRV is noisy, so it is read against the athlete's own rolling baseline rather than as single values [40]; daily HRV guided training in small trials by comparing each morning with a smallest worthwhile change around a rolling mean [17, 18]. The ±1 SD band over 28 nights is the app's choice. | Moderate for HRV against a personal baseline; the band is judgment |
| Resting heart rate | 5 bpm or more over its 28-night mean | A raised resting heart rate together with a lower HRV can point to accumulated fatigue, but heart rate alone is not a clear marker of fatigue [41]. | Weak: judgment |
| Sleep length | More than 60 minutes under the usual night (the 28-night median) | Common coaching practice; the threshold is the app's. | Weak: judgment |
| Body battery in the morning (Garmin's highest of the day) | Under 25 | Garmin's own proprietary score, not validated in published research. Needs no history. | Weak: vendor score |
| Two off = red, one = yellow | Counting signals keeps the reason explainable; no study validates the combination. | | Weak: judgment |

## Nutrition

Nutrition supports the training; it never sets volume or prescribes a diet. Wording stays informational, and the app suggests a sports dietitian when intake stays low for weeks.

| Rule | Backing | Evidence |
| --- | --- | --- |
| Carbohydrate by the day's planned training: 3–5 (rest or under 1 h easy), 5–7 (about 1 h moderate), 6–10 (1–3 h moderate to hard), 8–12 g/kg (over 4 h, and the day before and of a long session or brick of 2.5 h or more). A shorter "long" session, as early in the season, counts by its planned minutes and intensity like any other; so does a session a red day made easy | Joint position of the Academy of Nutrition and Dietetics, Dietitians of Canada and the ACSM [20]: 8–12 g/kg is for very high loads (several hours a day of moderate to high intensity). Glycogen loading (10–12 g/kg for 36–48 h) is for efforts over about 90 minutes that would otherwise run the stores down, and days of easy, lower-intensity training need high carbohydrate availability less [63]. Raising the day before and of a session from 2.5 h, rather than from 90 minutes or only above 4 h, is a judgment call between the two. | Good for the bands; the 2.5 h threshold is judgment |
| During sessions: water under 1 h; 30–60 g/h for 1–2.5 h; up to 90 g/h beyond, from glucose and fructose | The same position [20]; a single sugar is absorbed at about 60 g/h, mixtures allow about 90 [21]. | Good |
| Practising race fuelling in long sessions | The gut can be trained to absorb more with fewer problems [22]. | Moderate |
| Protein 1.6–2.0 g/kg, over 3–5 meals | Resistance-training gains level off around 1.6 g/kg, up to 2.2 suggested [23]. | Good |
| Fluids 0.4–0.8 L/h, adjusted by sweat rate | Individual plans that keep losses under 2% of body weight [20, 24]; overdrinking risks low blood sodium. | Good |
| Fluids from a sweat test: drink enough to keep a session's loss under 2% of body weight, and no more than the sweat rate | Weight before and after, plus what was drunk, estimates sweat loss [24]. | Good |
| Energy balance from a resting estimate when no source sends expenditure: Cunningham (500 + 22 kcal/kg fat-free mass) with a body-fat percentage, otherwise about 24 kcal/kg, times 1.3 for daily living, plus the watch's training calories | Cunningham's equation suits athletes [42]; the daily-living factor and the per-kg figure are rules of thumb. MacroFactor's own expenditure estimate is used when the export has it. | Weak: an estimate |
| Under-fuelling note: more than 500 kcal under expenditure on 3 of the days logged in the last 7 (a day with nothing logged doesn't count); after 3 weeks of that, it suggests a sports dietitian or doctor more firmly. With nothing logged for more than 3 days, the note waits and the page asks for an import instead. The plan also reacts ([Adapting the plan](#adapting-the-plan)) | Thresholds are judgment calls; low intake over weeks is what matters for REDs [26]. | Weak: rule of thumb |
| Weight warning when the 7-day average falls more than 1% a week for two weeks | A common guide for limiting lean-mass loss in athletes [43]. | Moderate |
| Low energy availability note under about 30 kcal/kg of fat-free mass | IOC consensus on relative energy deficiency in sport [25, 26]. The figure comes from short studies in women [27]; it is a guide, not a diagnostic cut-off, and is likely lower for men [26]. Never present it as a hard limit. | Concept good; number is a guide |

## Adapting the plan

After each sync and import the app checks these rules (`src/tri_planner/adaptation.py`) and re-plans the rest of the week, or next week, when one fires. Every change shows under "Changes the app made" on the week page with its reason, and the athlete can undo it; an undone change stays undone. Rules never change a day that is over. Every threshold is a setting (`Settings.adaptation`, "When the plan adapts" in Settings).

| Rule | When | What the plan does | Backing | Evidence |
| --- | --- | --- | --- | --- |
| Missed session | A key session has no matching activity by the end of its day. Each sport counts as tracked only from the first day a data source covers it (a watch covers every sport, a workout log only strength), so missing data is never a miss | Moves it to the first open window of the week that fits under the scheduler's rules; if none fits, it stays missed. Other missed sessions are not made up | Coaching practice: make up the sessions that carry the week's purpose, skip easy volume rather than cram it. Hard days still don't go back to back. | Weak: convention |
| Low readiness | Red today, or yellow or red 2 days running | Today's hard sessions become easy sessions of the same length. On a red day, Today asks a strength session to keep its loads and drop the last set of each exercise if it feels heavy | HRV-guided training lowered intensity on low-HRV days and did at least as well as fixed plans in small trials [17, 18, 19]. The readiness score behind it is the app's own heuristic ([Readiness](#readiness)). Cutting a set rather than the load is the app's choice. | Moderate for the idea; the trigger and the strength advice are judgment |
| Deep fatigue | Form under −30 | Cuts next week's hours by 10% | Fitness–fatigue model [8]; the floor and the 10% are rules of thumb, and load ratios predict injury poorly [9]. Fitness and fatigue are judged only after 42 days of synced training, since both start from zero. | Weak: settings |
| Fast ramp | Fitness up more than 7 in 7 days | Holds next week at this week's hours | Same model and caveats [8, 9]. | Weak: settings |
| Under-fuelling | More than 500 kcal under expenditure on 3 of the days logged in the last 7, with intake logged within the last 3 days (older intake says nothing about this week) | Holds next week at this week's hours and moves its carbohydrate targets to the top of each day's range (5–7 g/kg becomes 7), which stays inside the published ranges [20] | Low energy availability over time harms health and performance (REDs) [25, 26]; more carbohydrate around training is the first step the position stands give [20]. Holding volume avoids raising the energy need while intake is low. The thresholds are judgment. | Concept good; thresholds weak |
| Weight dropping | 7-day average down more than 1% a week for two weeks | Warns on the Nutrition page; the plan doesn't change | [43] | Moderate |

## Sources

1. Bosquet L, Montpetit J, Arvisais D, Mujika I (2007). Effects of tapering on performance: a meta-analysis. Med Sci Sports Exerc 39(8):1358–65. https://doi.org/10.1249/mss.0b013e31806010e0
2. Seiler S (2010). What is best practice for training intensity and duration distribution in endurance athletes? Int J Sports Physiol Perform 5(3):276–91. https://doi.org/10.1123/ijspp.5.3.276 (See also Seiler & Kjerland 2006, Scand J Med Sci Sports 16(1):49–56, https://doi.org/10.1111/j.1600-0838.2004.00418.x: about 75% easy in junior skiers.)
3. Esteve-Lanao J, Foster C, Seiler S, Lucia A (2007). Impact of training intensity distribution on performance in endurance athletes. J Strength Cond Res 21(3):943–9. https://doi.org/10.1519/R-19725.1
4. Stöggl T, Sperlich B (2014). Polarized training has greater impact on key endurance variables than threshold, high intensity, or high volume training. Front Physiol 5:33. https://doi.org/10.3389/fphys.2014.00033
5. Rosenblat MA, Perrotta AS, Vicenzino B (2019). Polarized vs. threshold training intensity distribution on endurance sport performance. J Strength Cond Res 33(12):3491–3500. https://doi.org/10.1519/JSC.0000000000002618
6. Silva Oliveira P, Boppre G, Fonseca H (2024). Comparison of polarized versus other types of endurance training intensity distribution on athletes' endurance performance. Sports Med 54(8):2071–95. https://doi.org/10.1007/s40279-024-02034-z
7. Rosenblat MA, Watt JA, Arnold JI, et al. (2025). Which training intensity distribution intervention will produce the greatest improvements in maximal oxygen uptake and time-trial performance in endurance athletes? Sports Med 55(3):655–73. https://doi.org/10.1007/s40279-024-02149-3
8. Calvert TW, Banister EW, Savage MV, Bach T (1976). A systems model of the effects of training on physical performance. IEEE Trans Syst Man Cybern SMC-6(2):94–102. https://doi.org/10.1109/TSMC.1976.5409179
9. Impellizzeri FM, Tenan MS, Kempton T, Novak A, Coutts AJ (2020). Acute:chronic workload ratio: conceptual issues and fundamental pitfalls. Int J Sports Physiol Perform 15(6):907–13. https://doi.org/10.1123/ijspp.2019-0864
10. Wakayoshi K, Ikuta K, Yoshida T, et al. (1992). Determination and validity of critical velocity as an index of swimming performance in the competitive swimmer. Eur J Appl Physiol 64(2):153–7. https://doi.org/10.1007/BF00717953
11. Wakayoshi K, et al. (1992). A simple method for determining critical speed as swimming fatigue threshold in competitive swimming. Int J Sports Med 13(5):367–71. https://doi.org/10.1055/s-2007-1021282
12. Millet GP, Vleck VE (2000). Physiological and biomechanical adaptations to the cycle to run transition in Olympic triathlon. Br J Sports Med 34(5):384–90. https://doi.org/10.1136/bjsm.34.5.384
13. Bonacci J, Green D, Saunders PU, et al. (2010). Change in running kinematics after cycling are related to alterations in running economy in triathletes. J Sci Med Sport 13(4):460–4. https://doi.org/10.1016/j.jsams.2010.02.002
14. Rønnestad BR, Mujika I (2014). Optimizing strength training for running and cycling endurance performance: a review. Scand J Med Sci Sports 24(4):603–12. https://doi.org/10.1111/sms.12104
15. Wilson JM, Marin PJ, Rhea MR, et al. (2012). Concurrent training: a meta-analysis examining interference of aerobic and resistance exercises. J Strength Cond Res 26(8):2293–307. https://doi.org/10.1519/JSC.0b013e31823a3e2d
16. Murach KA, Bagley JR (2016). Skeletal muscle hypertrophy with concurrent exercise training: contrary evidence for an interference effect. Sports Med 46(8):1029–39. https://doi.org/10.1007/s40279-016-0496-y
17. Kiviniemi AM, Hautala AJ, Kinnunen H, Tulppo MP (2007). Endurance training guided individually by daily heart rate variability measurements. Eur J Appl Physiol 101(6):743–51. https://doi.org/10.1007/s00421-007-0552-2
18. Javaloyes A, Sarabia JM, Lamberts RP, Moya-Ramon M (2019). Training prescription guided by heart-rate variability in cycling. Int J Sports Physiol Perform 14(1):23–32. https://doi.org/10.1123/ijspp.2018-0122 (Group differences were not statistically significant.)
19. Granero-Gallegos A, González-Quílez A, Plews D, Carrasco-Poyatos M (2020). HRV-based training for improving VO2max in endurance athletes: a systematic review with meta-analysis. Int J Environ Res Public Health 17(21):7999. https://doi.org/10.3390/ijerph17217999
20. Thomas DT, Erdman KA, Burke LM (2016). Nutrition and athletic performance (joint position of the Academy of Nutrition and Dietetics, Dietitians of Canada and the ACSM). Med Sci Sports Exerc 48(3):543–68. https://doi.org/10.1249/MSS.0000000000000852
21. Jeukendrup A (2014). A step towards personalized sports nutrition: carbohydrate intake during exercise. Sports Med 44(Suppl 1):S25–33. https://doi.org/10.1007/s40279-014-0148-z
22. Jeukendrup AE (2017). Training the gut for athletes. Sports Med 47(Suppl 1):101–10. https://doi.org/10.1007/s40279-017-0690-6
23. Morton RW, Murphy KT, McKellar SR, et al. (2018). A systematic review, meta-analysis and meta-regression of the effect of protein supplementation on resistance training-induced gains in muscle mass and strength in healthy adults. Br J Sports Med 52(6):376–84. https://doi.org/10.1136/bjsports-2017-097608
24. Sawka MN, Burke LM, Eichner ER, et al. (2007). American College of Sports Medicine position stand: exercise and fluid replacement. Med Sci Sports Exerc 39(2):377–90. https://doi.org/10.1249/mss.0b013e31802ca597
25. Mountjoy M, Sundgot-Borgen JK, Burke LM, et al. (2018). IOC consensus statement on relative energy deficiency in sport (RED-S): 2018 update. Br J Sports Med 52(11):687–97. https://doi.org/10.1136/bjsports-2018-099193
26. Mountjoy M, Ackerman KE, Bailey DM, et al. (2023). 2023 IOC consensus statement on relative energy deficiency in sport (REDs). Br J Sports Med 57(17):1073–97. https://doi.org/10.1136/bjsports-2023-106994
27. Loucks AB, Thuma JR (2003). Luteinizing hormone pulsatility is disrupted at a threshold of energy availability in regularly menstruating women. J Clin Endocrinol Metab 88(1):297–311. https://doi.org/10.1210/jc.2002-020369
28. Allen H, Coggan AR, McGregor S (2019). Training and Racing with a Power Meter, 3rd ed. VeloPress. (Training stress score, intensity factor and normalised power.)
29. Karvonen MJ, Kentala E, Mustala O (1957). The effects of training on heart rate; a longitudinal study. Ann Med Exp Biol Fenn 35(3):307–15. https://pubmed.ncbi.nlm.nih.gov/13470504/
30. Foster C, Florhaug JA, Franklin J, et al. (2001). A new approach to monitoring exercise training. J Strength Cond Res 15(1):109–15. https://pubmed.ncbi.nlm.nih.gov/11708692/
31. Borszcz FK, Tramontin AF, Bossi AH, Carminatti LJ, Costa VP (2018). Functional threshold power in cyclists: validity of the concept and physiological responses. Int J Sports Med 39(10):737–42. https://doi.org/10.1055/s-0044-101546
32. Borszcz FK, Tramontin AF, Costa VP (2019). Is the functional threshold power interchangeable with the maximal lactate steady state in trained cyclists? Int J Sports Physiol Perform 14(8):1029–35. https://doi.org/10.1123/ijspp.2018-0572
33. Inglis EC, Iannetta D, Passfield L, Murias JM (2020). Maximal lactate steady state versus the 20-minute functional threshold power test in well-trained individuals: "watts" the big deal? Int J Sports Physiol Perform 15(4):541–7. https://doi.org/10.1123/ijspp.2019-0214
34. Minetti AE, Moia C, Roi GS, Susta D, Ferretti G (2002). Energy cost of walking and running at extreme uphill and downhill slopes. J Appl Physiol 93(3):1039–46. https://doi.org/10.1152/japplphysiol.01177.2001
35. Coggan AR. Power training levels. TrainingPeaks. https://www.trainingpeaks.com/learn/articles/power-training-levels/
36. Friel J (2012). Joe Friel's quick guide to setting zones. TrainingPeaks. https://www.trainingpeaks.com/learn/articles/joe-friel-s-quick-guide-to-setting-zones/
37. Simone M (2021). How to pace a long course triathlon: tactics for swim, bike, and run. TrainingPeaks. https://www.trainingpeaks.com/blog/how-to-pace-a-long-course-triathlon-tactics-for-swim-bike-and-run/
38. Martin JC, Milliken DL, Cobb JE, McFadden KL, Coggan AR (1998). Validation of a mathematical model for road cycling power. J Appl Biomech 14(3):276–91. https://doi.org/10.1123/jab.14.3.276
39. Peterman JE, Lim AC, Ignatz RI, Edwards AG, Byrnes WC (2015). Field-measured drag area is a key correlate of level cycling time trial performance. PeerJ 3:e1144. https://doi.org/10.7717/peerj.1144
40. Plews DJ, Laursen PB, Stanley J, Kilding AE, Buchheit M (2013). Training adaptation and heart rate variability in elite endurance athletes: opening the door to effective monitoring. Sports Med 43(9):773–81. https://doi.org/10.1007/s40279-013-0071-8
41. Buchheit M (2014). Monitoring training status with HR measures: do all roads lead to Rome? Front Physiol 5:73. https://doi.org/10.3389/fphys.2014.00073
42. Cunningham JJ (1980). A reanalysis of the factors influencing basal metabolic rate in normal adults. Am J Clin Nutr 33(11):2372–4. https://doi.org/10.1093/ajcn/33.11.2372
43. Garthe I, Raastad T, Refsnes PE, Koivisto A, Sundgot-Borgen J (2011). Effect of two different weight-loss rates on body composition and strength and power-related performance in elite athletes. Int J Sport Nutr Exerc Metab 21(2):97–104. https://doi.org/10.1123/ijsnem.21.2.97
44. Bishop D (2003). Warm up II: performance changes following active warm up and how to structure the warm up. Sports Med 33(7):483–98. https://doi.org/10.2165/00007256-200333070-00002
45. Sylvester BD, Standage M, McEwan D, et al. (2016). Variety support and exercise adherence behavior: experimental and mediating effects. J Behav Med 39(2):214–24. https://doi.org/10.1007/s10865-015-9688-4
46. Juvancic-Heltzel JA, Glickman EL, Barkley JE (2013). The effect of variety on physical activity: a cross-sectional study. J Strength Cond Res 27(1):244–51. https://doi.org/10.1519/JSC.0b013e3182518010
47. Nielsen RO, Parner ET, Nohr EA, Sørensen H, Lind M, Rasmussen S (2014). Excessive progression in weekly running distance and risk of running-related injuries: an association which varies according to type of injury. J Orthop Sports Phys Ther 44(10):739–47. https://doi.org/10.2519/jospt.2014.5164
48. Buist I, Bredeweg SW, van Mechelen W, Lemmink KAPM, Pepping GJ, Diercks RL (2008). No effect of a graded training program on the number of running-related injuries in novice runners: a randomized controlled trial. Am J Sports Med 36(1):33–9. https://doi.org/10.1177/0363546507307505
49. Hendriksen IJ, Zuiderveld B, Kemper HC, Bezemer PD (2000). Effect of commuter cycling on physical performance of male and female employees. Med Sci Sports Exerc 32(2):504–10. https://doi.org/10.1097/00005768-200002000-00037
50. Oja P, Titze S, Bauman A, et al. (2011). Health benefits of cycling: a systematic review. Scand J Med Sci Sports 21(4):496–509. https://doi.org/10.1111/j.1600-0838.2011.01299.x
51. Knapik J, Harman E, Reynolds K (1996). Load carriage using packs: a review of physiological, biomechanical and medical aspects. Appl Ergon 27(3):207–16. https://doi.org/10.1016/0003-6870(96)00013-0
52. Tanaka H (1994). Effects of cross-training: transfer of training effects on VO2max between cycling, running and swimming. Sports Med 18(5):330–9. https://doi.org/10.2165/00007256-199418050-00005
53. Millet GP, Vleck VE, Bentley DJ (2009). Physiological differences between cycling and running: lessons from triathletes. Sports Med 39(3):179–206. https://doi.org/10.2165/00007256-200939030-00002
54. Herrmann SD, Willis EA, Ainsworth BE, et al. (2024). 2024 Adult Compendium of Physical Activities: a third update of the energy costs of human activities. J Sport Health Sci 13(1):6–12. https://doi.org/10.1016/j.jshs.2023.10.010 (MET values from the tables at https://pacompendium.com.)
55. Montgomery DL (1988). Physiology of ice hockey. Sports Med 5(2):99–126. https://doi.org/10.2165/00007256-198805020-00003
56. Gabbett TJ (2016). The training–injury prevention paradox: should athletes be training smarter and harder? Br J Sports Med 50(5):273–80. https://doi.org/10.1136/bjsports-2015-095788 (The 15% figures are the author's unpublished observations.)
57. Vleck VE, Garbutt G (1998). Injury and training characteristics of male Elite, Development Squad, and Club triathletes. Int J Sports Med 19(1):38–42. https://doi.org/10.1055/s-2007-971877
58. Guevara SA, Crunkhorn ML, Drew M, et al. (2024). Injury and illness in short-course triathletes: a systematic review. J Sport Health Sci 13(2):172–85. https://doi.org/10.1016/j.jshs.2023.03.002
59. Frandsen JSB, Hulme A, Parner ET, et al. (2025). How much running is too much? Identifying high-risk running sessions in a 5200-person cohort study. Br J Sports Med 59(17):1203–10. https://doi.org/10.1136/bjsports-2024-109380
60. Watson L. How long should my long run be? LifeSport Coaching. https://lifesportcoaching.com/how-long-should-my-long-run-be/ (Expert opinion.)
61. Odell N. 5 keys to stepping up to long-course triathlon training. TrainingPeaks. https://www.trainingpeaks.com/blog/5-keys-to-stepping-up-to-long-course-triathlon-training/ (Expert opinion.)
62. von Känel-Cordoba I, et al. (2026). Performance, physiology, and determinants of success in IRONMAN 70.3: a systematic review. PLoS One 21(7):e0352506. https://doi.org/10.1371/journal.pone.0352506
63. Burke LM (2015). Re-examining high-fat diets for sports performance: did we call the 'nail in the coffin' too soon? Sports Med 45(Suppl 1):33–49 (Table 1, guidelines for fuel needs in training and competition). https://doi.org/10.1007/s40279-015-0393-9
64. Doma K, Deakin GB, Bentley DJ (2017). Implications of impaired endurance performance following single bouts of resistance training: an alternate concurrent training perspective. Sports Med 47(11):2187–2200. https://doi.org/10.1007/s40279-017-0758-3
65. Doma K, Deakin GB (2013). The effects of strength training and endurance training order on running economy and performance. Appl Physiol Nutr Metab 38(6):651–6. https://doi.org/10.1139/apnm-2012-0362
66. Burt DG, Twist C (2011). The effects of exercise-induced muscle damage on cycling time-trial performance. J Strength Cond Res 25(8):2185–92. https://doi.org/10.1519/JSC.0b013e3181e86148
67. Robineau J, Babault N, Piscione J, Lacome M, Bigard AX (2016). Specific training effects of concurrent aerobic and strength exercises depend on recovery duration. J Strength Cond Res 30(3):672–83. https://doi.org/10.1519/JSC.0000000000000798
68. Sullivan JM, Flannagan MJ (2002). The role of ambient light level in fatal crashes: inferences from daylight saving time transitions. Accid Anal Prev 34(4):487–98. https://doi.org/10.1016/S0001-4575(01)00046-X
