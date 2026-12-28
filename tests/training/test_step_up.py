"""A bigger hard set when key sessions feel easy (`step_up`): what one session says, the rule, what holds it back, and
the change in next week. Every session here is invented."""

from dataclasses import replace
from datetime import date, timedelta

import pytest
from rules import assert_hard_rules
from test_pace_check import Season as Base

from tri_planner.core.settings import Settings, TrainingBreak
from tri_planner.planning.actuals import Status
from tri_planner.planning.plan import season, week_for
from tri_planner.planning.planner import Change, ChangeKind, Rule, week_sessions
from tri_planner.planning.sessions import Sport
from tri_planner.planning.workouts import for_session, stress
from tri_planner.replanning import adaptation, step_up_answers
from tri_planner.replanning.service import solve_week, undo
from tri_planner.training.feel import Feel
from tri_planner.training.intervals import Interval, SetResult, Verdict
from tri_planner.training.step_up import Done, Read, bigger_set, read, room
from tri_planner.web.step_up_view import suggestion_view

ON, SLOW, FAST, CUT = Verdict.ON_TARGET, Verdict.TOO_EASY, Verdict.TOO_HARD, Verdict.CUT_SHORT


def result(*verdicts) -> SetResult:
    return SetResult(Sport.RUN, tuple(Interval(1, "", "", "", 300, 280, "/km", v, 290.0) for v in verdicts))


@pytest.mark.parametrize(
    ("status", "verdicts", "effort", "said"),
    [
        (Status.DONE, (ON, ON, ON), 6, Read.ROOM),
        (Status.DONE, (ON, ON, ON), 7, Read.FULL),
        (Status.DONE, (ON, ON, ON), None, Read.UNKNOWN),  # nobody said it was easy
        (Status.PARTIAL, (ON, ON, ON), 3, Read.SHORT),  # low load, but for stopping early
        (Status.DONE, (ON, ON, CUT), 3, Read.SHORT),
        (Status.DONE, (SLOW, SLOW, SLOW), 3, Read.OFF),  # easy because it was slower than asked
        (Status.DONE, (FAST, FAST, FAST), 3, Read.OFF),  # a new threshold, not more work
        (Status.DONE, (), 3, Read.UNKNOWN),
    ],
)
def test_a_low_load_is_only_room_for_more_when_the_targets_were_met_and_it_felt_easy(status, verdicts, effort, said):
    assert read(status, result(*verdicts), effort, 8) is said


def sessions(*reads) -> list[Done]:
    return [Done(date(2027, 1, 4) + timedelta(days=2 * i), r) for i, r in enumerate(reads)]


def test_two_easy_ones_running_make_room():
    easy, full, unknown = Read.ROOM, Read.FULL, Read.UNKNOWN
    assert not room(sessions(easy))
    assert len(room(sessions(easy, easy))) == 2
    assert len(room(sessions(easy, unknown, easy))) == 2
    for other in (full, Read.SHORT, Read.OFF):
        assert not room(sessions(easy, easy, other))
        assert not room(sessions(easy, other, easy))


def test_a_bigger_set_is_the_same_intensity_and_at_most_a_third_more():
    settings, found = Settings(), 0
    for week in season(settings):
        for s in week_sessions(settings, week, None):
            if not (s.key and s.hard and not s.long and not s.test and s.sport is not Sport.BRICK):
                continue
            if (b := bigger_set(s, settings)) is None:
                continue
            found += 1
            w = for_session(s, s.minutes + b.extra)
            assert 1.05 <= stress(w)[1] / stress(for_session(s))[1] <= 1.34
            assert b.extra <= 15 and w.total_seconds == (s.minutes + b.extra) * 60
            assert max(x.target.high for x in b.after) == max(x.target.high for x in b.before)
    assert found > 10


# In the app

TODAY = date(2027, 2, 12)  # the Friday before a building week of Base
DAYS = [date(2027, 2, 3), date(2027, 2, 10)]


class Season(Base):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.day = TODAY
        self.week = week_for(self.store.settings(), TODAY + timedelta(days=3))
        assert not (self.week.recovery or self.week.test)

    def easy(self, sport=Sport.RUN, effort: int | None = 5, days=DAYS, past=0) -> None:
        for day in days:
            self.add(day, sport, past)
            if effort is not None:
                self.store.save_feel("garmin", f"{sport.value}-{day}", Feel(effort), now=self.now())

    def ask(self):
        return step_up_answers.suggestion(self.store, self.day)


@pytest.fixture
def plan(tmp_path):
    return Season(tmp_path)


def test_easy_sessions_on_target_suggest_a_bigger_set_next_week(plan):
    plan.easy()
    s = plan.ask()
    assert s.sport is Sport.RUN and s.week.start == date(2027, 2, 15) and [d.effort for d in s.sessions] == [5, 5]


@pytest.mark.parametrize("effort", [None, 8])
def test_nothing_without_a_rating_or_when_it_was_hard_enough(plan, effort):
    plan.easy(effort=effort)
    assert plan.ask() is None


def test_off_target_is_left_to_the_threshold_check(plan):
    plan.easy(past=-4)
    assert plan.review() and plan.ask() is None


def test_it_waits_while_the_athlete_or_the_week_isnt_ready(plan, monkeypatch):
    plan.easy()
    assert plan.ask() is not None
    ready = adaptation.signals(plan.store, TODAY)
    for low in ({"form": -31.0}, {"ramp": 7.5}, {"readiness": {TODAY: adaptation.Level.YELLOW}}):
        with monkeypatch.context() as m:
            m.setattr(step_up_answers, "signals", lambda *_, low=low: adaptation.Signals(**{**vars(ready), **low}))
            assert plan.ask() is None
    edits = plan.store.edits(plan.week.start)
    held = edits.model_copy(update={"changes": [Change(rule=Rule.RAMP, kind=ChangeKind.HOURS, reason="", hours=5)]})
    plan.store.save_edits(plan.week.start, held)
    assert plan.ask() is None
    plan.store.save_edits(plan.week.start, edits)
    off = TrainingBreak(kind="ill", start=TODAY, through=TODAY + timedelta(days=9))
    plan.store.save_settings(plan.store.settings().model_copy(update={"breaks": [off]}))
    assert plan.ask() is None


def test_never_into_a_recovery_test_or_taper_week(plan):
    weeks = season(plan.store.settings())
    light = [w for w in weeks if w.recovery or w.test or w.race_week or w.phase.value in ("Peak", "Taper")]
    assert light
    for w in light:
        assert step_up_answers._week(plan.store, w.start - timedelta(days=3)) is None


def test_no_is_an_answer_for_two_weeks(plan):
    plan.easy()
    step_up_answers.decline(plan.store, Sport.RUN, TODAY)
    assert plan.ask() is None


def test_accepting_makes_next_weeks_session_longer_with_undo(plan):
    plan.easy()
    s, settings = plan.ask(), plan.store.settings()
    before = solve_week(plan.store, s.week, TODAY, now=plan.now())
    was = next(p for p in before.placements if p.session.id == s.bigger.session.id)
    assert step_up_answers.accept(plan.store, s, TODAY, plan.now())
    after = plan.store.schedule(s.week.start)
    now = next(p for p in after.placements if p.session.id == s.bigger.session.id)
    assert now.session.minutes == was.session.minutes + s.bigger.extra and not now.shortened
    assert {x.id for x in after.dropped} <= {x.id for x in before.dropped}
    edits = plan.store.edits(s.week.start)
    (row,) = [r for r in adaptation.rows(s.week, after, edits, lambda _: "") if r.undo and "longer" in r.what]
    assert f"{s.bigger.extra} min longer" in row.what and "felt easy" in row.why
    assert_hard_rules(settings, after)
    assert plan.ask() is None
    # A rule that holds the week's hours since takes it off again.
    held = edits.model_copy(deep=True)
    held.changes.append(Change(rule=Rule.FATIGUE, kind=ChangeKind.HOURS, reason="", hours=99))
    assert next(x for x in week_sessions(settings, s.week, held) if x.id == was.session.id).work == was.session.work
    back = undo(plan.store, s.week, row.undo, TODAY, plan.now())
    assert next(p for p in back.placements if p.session.id == was.session.id).session.minutes == was.session.minutes


def test_it_isnt_made_when_another_session_would_give_way(plan, monkeypatch):
    plan.easy()
    s = plan.ask()
    before = solve_week(plan.store, s.week, TODAY, now=plan.now())
    other = next(p for p in before.placements if p.session.id != s.bigger.session.id and not p.shortened)

    def tight(*_, **__):
        placed = [replace(p, shortened=True) if p is other else p for p in before.placements]
        return replace(before, placements=placed)

    monkeypatch.setattr(step_up_answers, "solve_week", tight)
    assert not step_up_answers.accept(plan.store, s, TODAY, plan.now())
    assert not plan.store.edits(s.week.start).active(ChangeKind.HARDER)
    assert (
        plan.store.schedule(s.week.start) == before and plan.ask() is None
    )  # answered: it doesn't ask what can't be done


# The card on Today


def test_today_asks_and_nothing_changes_until_answered(plan):
    plan.easy()
    before = plan.store.edits(plan.week.start)
    with plan.client() as c:
        html = c.get("/today").text
    assert "Your call on next week" in html and "of uphill next week instead of" in html
    assert "on target in your last 2 hard runs, and rated them 5 and 5 out of 10" in html
    assert "No other session is dropped or shortened for it." in html
    assert plan.store.edits(plan.week.start) == before


def answer(plan, client, how: str, **data) -> str:
    value = suggestion_view(plan.store.settings(), plan.ask())["value"]
    return client.post("/today/step-up/run", data={"answer": how, "value": value, **data}).text


def test_taking_it_through_the_page(plan):
    plan.easy()
    with plan.client() as c:
        # A page left open that asked something else changes nothing.
        assert "Your call on next week" in answer(plan, c, "use", value="2027-02-15/run-9/5")
        html = answer(plan, c, "use")
        assert "Next week&#39;s hill repeats" in html and "min longer, at the same pace." in html
        assert "Your call on next week" not in html and f"/week/{plan.week.start}" in html
        (change,) = plan.store.edits(plan.week.start).active(ChangeKind.HARDER)
        assert "min longer, as you asked" in c.get(f"/week/{plan.week.start}").text
        undo(plan.store, plan.week, change.key, TODAY, plan.now())
        assert "min longer" not in c.get("/today?step=used-run").text  # undone: the note goes too
        assert c.post("/today/step-up/golf", data={"answer": "use"}).status_code == 400
        assert c.get("/today?step=used-golf").status_code == 200


def test_keeping_the_week_through_the_page(plan):
    plan.easy()
    with plan.client() as c:
        html = answer(plan, c, "keep")
    assert "hard run stays as it is" in html and "before Feb 26" in html
    assert plan.ask() is None and not plan.store.edits(plan.week.start).active(ChangeKind.HARDER)


def test_when_it_doesnt_fit_the_page_says_so(plan, monkeypatch):
    plan.easy()
    monkeypatch.setattr(step_up_answers, "accept", lambda *_: False)
    with plan.client() as c:
        assert "The bigger set doesn&#39;t fit next week" in answer(plan, c, "use")


def test_every_bigger_set_reads_as_a_question():
    settings = Settings(ftp_w=230, run_threshold_s_per_km=300, swim_css_s_per_100m=112)
    questions = set()
    for week in season(settings):
        for s in week_sessions(settings, week, None):
            if s.key and s.hard and not s.long and not s.test and (b := bigger_set(s, settings)):
                asked = step_up_answers.StepUp(s.sport, week, b, tuple(sessions(Read.ROOM, Read.ROOM)))
                view = suggestion_view(settings, asked)
                questions.add(view["question"])
                assert view["use"] != view["keep"]
    assert "Do 3 × 20 min of sweet spot next week instead of 3 × 16?" in questions
    assert "Do 8, 16, 16 and 8 min of sweet spot next week instead of 10, 16 and 10?" in questions  # a pyramid
    assert "Do 7 × 200 m at CSS next week instead of 6 × 200 m?" in questions
    assert "Do 2 × 25 min at race pace next week instead of 2 × 23?" in questions
