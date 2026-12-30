"""Asking on Today whether a sport well behind its plan gets priority (`behind_answers`), the answers, and the note when
running already goes on from what was done. Synthetic data only."""

import threading
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in

from tri_planner.core.settings import BreakKind, RacePriority, Settings, TrainingBreak, TuneUpRace
from tri_planner.core.wording import hours_minutes
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import season
from tri_planner.planning.planner import Change, ChangeKind, Rule
from tri_planner.planning.sessions import Phase, Sport
from tri_planner.replanning import adaptation, behind_answers, service, step_up_answers
from tri_planner.replanning.adaptation import Level
from tri_planner.web.app import create_app
from tri_planner.web.behind_view import suggestion_view

START = date(2027, 1, 4)  # a Monday
MONDAYS = [START + timedelta(weeks=i) for i in range(20)]
TODAY = MONDAYS[5] + timedelta(days=1)


class Season:
    """An app whose finished weeks were done, less the share of a sport that `did` leaves out."""

    def __init__(self, path, **settings):
        self.day = TODAY
        self.now = lambda: datetime.combine(self.day, datetime.min.time(), UTC) + timedelta(hours=12)
        self.app = create_app(path / "b.db", today=lambda: self.day, now=self.now, run_jobs=False)
        self.store = self.app.state.store
        s = Settings(plan_start=START, race_date=START + timedelta(weeks=20, days=6), timezone="UTC", **settings)
        self.store.save_settings(s)
        for week in season(s)[:9]:
            service.solve_week(self.store, week, week.start, now=self.now())

    def did(self, today: date = TODAY, **shares: float) -> None:
        self.day = today
        for monday in MONDAYS:
            if monday >= today - timedelta(days=today.weekday()):
                break
            planned = service.planned_by_sport(self.store.schedule(monday))
            for i, sport in enumerate(("swim", "bike", "run")):
                minutes = planned.get(sport, 0) * shares.get(sport, 1)
                self._add(monday + timedelta(days=i), sport, minutes)
        self._add(today, "bike", 20)  # still synced

    def _add(self, day: date, sport: str, minutes: float) -> None:
        at = datetime.combine(day, datetime.min.time(), UTC) + timedelta(hours=7)
        if minutes:
            a = Activity("watch", f"{sport}-{day}", sport, sport, None, at, minutes * 60, utc_offset_min=0)
            self.store.save_activity(a)

    def ask(self):
        return behind_answers.suggestion(self.store, self.day)

    def client(self) -> TestClient:
        return sign_in(TestClient(self.app))

    def answer(self, client, how: str, sport: str = "swim", **data):
        value = (suggestion_view(self.ask(), self.day) or {}).get("value", "")
        return client.post(f"/today/behind/{sport}", data={"answer": how, "value": value, **data})


@pytest.fixture
def plan(tmp_path):
    return Season(tmp_path)


@pytest.mark.parametrize("sport", ["swim", "bike"])
def test_a_sport_behind_is_offered_priority_from_next_week(plan, sport):
    plan.did(**{sport: 0.4})
    s = plan.ask()
    assert (s.sport.value, s.priority.start, s.priority.weeks) == (sport, MONDAYS[6], 3)
    assert s.gain.most >= behind_answers.LEAST_MORE and Sport(sport) not in s.gain.givers
    assert not plan.store.settings().priorities


def test_nothing_is_asked_when_all_was_done(plan):
    plan.did()
    assert plan.ask() is None


def test_running_behind_isnt_asked_about(plan):
    plan.did(run=0.4)
    assert [b.sport for b in service.sports_behind(plan.store, plan.day)] == [Sport.RUN]
    assert plan.ask() is None


def test_every_sport_behind_isnt_a_matter_of_the_split(plan):
    plan.did(swim=0.4, bike=0.4, run=0.4)
    assert len(service.sports_behind(plan.store, plan.day)) == 3
    assert plan.ask() is None


def test_it_waits_while_the_athlete_or_the_week_isnt_ready(plan, monkeypatch):
    plan.did(swim=0.4)
    assert plan.ask() is not None
    ready = adaptation.signals(plan.store, plan.day)
    for low in ({"form": -31.0}, {"ramp": 7.5}, {"readiness": {plan.day: Level.YELLOW}}):
        with monkeypatch.context() as m:
            m.setattr(step_up_answers, "signals", lambda *_, low=low: adaptation.Signals(**{**vars(ready), **low}))
            assert plan.ask() is None
    edits = plan.store.edits(MONDAYS[6])
    held = edits.model_copy(update={"changes": [Change(rule=Rule.RAMP, kind=ChangeKind.HOURS, reason="", hours=5)]})
    plan.store.save_edits(MONDAYS[6], held)
    assert plan.ask() is None
    plan.store.save_edits(MONDAYS[6], edits)
    for first in (plan.day, MONDAYS[6] + timedelta(days=1)):
        off = TrainingBreak(kind=BreakKind.ILL, start=first, through=first + timedelta(days=3))
        plan.store.save_settings(plan.store.settings().model_copy(update={"breaks": [off]}))
        assert plan.ask() is None


def test_fewer_weeks_before_the_taper_and_none_in_it(plan):
    s = plan.store.settings()
    taper = next(w for w in season(s) if w.phase is Phase.TAPER)
    for back in range(1, 5):
        today = taper.start - timedelta(weeks=back + 1, days=-1)
        start = behind_answers._start(plan.store, s, today)
        plan.day = today
        with pytest.MonkeyPatch.context() as m:
            m.setattr(service, "sports_behind", lambda *_: [behind_answers.Behind(Sport.SWIM, 300, 100, (), ())])
            found = plan.ask()
        assert start == today + timedelta(days=6)
        if found is not None:
            assert found.priority.until <= taper.start and found.priority.weeks <= min(back, 3)
    assert found is not None


def test_taking_it_holds_the_rules_says_so_and_can_be_undone(plan):
    plan.did(swim=0.4)
    with plan.client() as c:
        html = c.get("/today").text
        assert "Your call on the next 3 weeks" in html and "Set days off" in html
        assert "Give swimming priority until March 7?" in html
        assert "Give swimming" in plan.answer(c, "use", value="2027-02-15/bike/3").text  # a page asking something else
        assert not plan.store.settings().priorities
        html = plan.answer(c, "use").text
        assert "Swimming has priority until March 7" in html and f"/week/{MONDAYS[6]}" in html
        assert "Give swimming priority" not in html
        settings = plan.store.settings()
        for monday in MONDAYS[6:9]:
            assert_hard_rules(settings, plan.store.schedule(monday))
            assert "Swimming has priority until March 7" in c.get(f"/week/{monday}").text
        assert "Swimming has priority" not in c.get(f"/week/{MONDAYS[9]}").text
        week = next(w for w in season(settings) if w.start == MONDAYS[6])
        service.undo(plan.store, week, f"priority-{MONDAYS[6]}", plan.day, plan.now())
        assert "Swimming has priority" not in c.get("/today?behind=used-swim").text
        assert "Swimming has priority" not in c.get(f"/week/{MONDAYS[6]}").text
        assert plan.ask() is None  # answered: quiet for two weeks
        assert c.post("/today/behind/run", data={"answer": "use"}).status_code == 400
        assert c.post("/today/behind/swim", data={"answer": "maybe"}).status_code == 400
        assert c.get("/today?behind=used-golf").status_code == 200


def test_keeping_the_plan_is_an_answer_for_two_weeks(plan):
    plan.did(swim=0.4)
    before = plan.store.schedules()
    with plan.client() as c:
        html = plan.answer(c, "keep").text
    assert "Swimming stays as planned" in html and "before Feb 23" in html
    assert plan.store.schedules() == before and not plan.store.settings().priorities
    assert behind_answers._quiet(plan.store, plan.day + timedelta(days=13))
    assert not behind_answers._quiet(plan.store, plan.day + timedelta(days=14))


def refuse(monkeypatch) -> None:
    """The first week with the priority comes out with a session shortened that it held in full."""
    solve = service.solve_week

    def tight(store, week, *args, **kwargs):
        schedule = solve(store, week, *args, **kwargs)
        if week.priority and week.start == MONDAYS[6]:
            first = replace(schedule.placements[0], shortened=True)
            store.save_schedule(replace(schedule, placements=[first, *schedule.placements[1:]]))
        return store.schedule(week.start)

    monkeypatch.setattr(service, "solve_week", tight)


def test_a_week_that_cant_fit_it_leaves_the_plan_as_it_was(plan, monkeypatch):
    plan.did(swim=0.4)
    before, settings, edits = plan.store.schedules(), plan.store.settings(), plan.store.edits(MONDAYS[6])
    refuse(monkeypatch)
    with plan.client() as c:
        html = plan.answer(c, "use").text
    assert "doesn&#39;t fit your next weeks" in html and "Nothing changed." in html
    assert plan.store.schedules() == before and plan.store.edits(MONDAYS[6]) == edits
    assert plan.store.settings() == settings and plan.ask() is None


def test_a_refusal_keeps_the_re_plan_of_an_earlier_save(plan, monkeypatch):
    """Weeks a settings save had yet to re-plan are never put back as they were before that save."""
    plan.did(swim=0.4)
    old = plan.store.settings()
    new = service.keep_finished_weeks(old, old.model_copy(update={"min_hours": 6, "max_hours": 9}), plan.day, MONDAYS)
    queued = []
    service.save_and_replan(plan.store, old, new, plan.day, plan.now(), later=lambda *job: queued.append(job))
    assert queued
    refuse(monkeypatch)
    s = plan.ask()
    assert not behind_answers.accept(plan.store, s, plan.day, plan.now(), later=lambda *job: queued.append(job))
    for job, *args in queued:
        job(*args)
    assert not service._replans[plan.store].pending and not plan.store.settings().priorities
    weeks, stored = {w.start: w for w in season(plan.store.settings())}, plan.store.schedules()
    for monday in MONDAYS[6:]:
        planned = {x.id: x.minutes for x in service.sessions_for(plan.store.settings(), weeks[monday])}
        held = [p.session for p in stored[monday].placements] + stored[monday].dropped
        assert {x.id: x.minutes for x in held if x.id in planned} == planned


def save_hours(plan) -> list:
    """Save other hours, and return the background re-plan that leaves for later."""
    old, queued = plan.store.settings(), []
    new = old.model_copy(update={"min_hours": 6, "max_hours": 9})
    service.save_and_replan(plan.store, old, new, plan.day, plan.now(), later=lambda *job: queued.append(job))
    assert queued
    return queued


def test_the_weeks_an_earlier_save_owes_are_solved_before_they_are_compared(plan, monkeypatch):
    plan.did(swim=0.4)
    save_hours(plan)
    s, owed = plan.ask(), []
    give = service.set_priority

    def looks(*args, **kwargs):
        owed.extend(m for m in service._replans[plan.store].pending if m < s.priority.until)
        return give(*args, **kwargs)

    monkeypatch.setattr(service, "set_priority", looks)
    behind_answers.accept(plan.store, s, plan.day, plan.now(), later=lambda *_: None)
    assert owed == []


def test_an_earlier_saves_re_plan_never_solves_a_week_it_looked_up_before_a_change(plan, monkeypatch):
    plan.did(swim=0.4)
    [(run, *args)] = save_hours(plan)
    find, free = service.week_at, []

    def looks(*a):
        other = threading.Thread(target=lambda: free.append(service._solving.acquire(blocking=False)))
        other.start()
        other.join()
        return find(*a)

    monkeypatch.setattr(service, "week_at", looks)
    run(*args)
    assert free and not any(free)


def test_weeks_that_cant_be_solved_first_are_an_answer_too(plan, monkeypatch):
    plan.did(swim=0.4)
    save_hours(plan)

    def fails(*args, **kwargs):
        raise RuntimeError("no solution")

    monkeypatch.setattr(service, "solve_week", fails)
    with plan.client() as c:
        plan.answer(c, "use")
    assert plan.ask() is None and not plan.store.settings().priorities


@pytest.mark.parametrize("race_in, weeks", [(6, 0), (7, 1)])
def test_only_the_weeks_that_can_hold_it_from_the_first_on(tmp_path, race_in, weeks):
    b = TuneUpRace(id="b", name="B", day=MONDAYS[race_in] + timedelta(days=5), priority=RacePriority.B)
    plan = Season(tmp_path, tune_ups=[b])
    plan.did(swim=0.4)
    found = plan.ask()
    assert (found.priority.weeks if found else 0) == weeks


def test_a_failed_re_plan_changes_nothing(plan, monkeypatch):
    plan.did(swim=0.4)
    before, solve, calls = plan.store.schedules(), service.solve_week, []

    def fails(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("no solution")
        return solve(*args, **kwargs)

    monkeypatch.setattr(service, "solve_week", fails)
    with plan.client() as c:
        assert "Nothing changed." in plan.answer(c, "use").text
    assert plan.store.schedules() == before and not plan.store.settings().priorities


def test_the_card_says_what_the_weeks_then_hold(plan):
    plan.did(swim=0.4)
    s, before = plan.ask(), plan.store.schedules()
    view = suggestion_view(s, plan.day)
    b = s.behind
    done, planned = (hours_minutes(5 * round(m / 5)) for m in (b.done, b.planned))
    assert b.done < b.planned and view["reason"] == f"You swam {done} of the {planned} planned over the last 3 weeks."
    assert behind_answers.accept(plan.store, s, plan.day, plan.now())
    more, lost = [], {"bike": 0, "run": 0}
    for monday in MONDAYS[6:9]:
        was, now = (service.planned_by_sport(x) for x in (before[monday], plan.store.schedule(monday)))
        more.append(now["swim"] - was["swim"])
        lost = {k: v + was[k] - now[k] for k, v in lost.items()}
        assert sum(now[k] - was[k] for k in ("swim", "bike", "run")) <= 0
    assert (s.gain.least, s.gain.most) == (min(more), max(more))
    assert {g.value for g in s.gain.givers} == {k for k, m in lost.items() if m >= 5}
    assert f"{min(more):.0f} to {max(more):.0f} min more a week" in view["effect"]


def test_a_week_that_says_nothing_isnt_counted_as_one_of_the_last(plan):
    b = behind_answers.Behind(Sport.SWIM, 300, 100, (MONDAYS[2], MONDAYS[3]), ())
    s = replace(plan_suggestion(plan), behind=b)
    assert "over 2 of the last 3 weeks" in suggestion_view(s, plan.day)["reason"]


def plan_suggestion(plan):
    plan.did(swim=0.4)
    return plan.ask()


def test_only_a_primary_plan_that_is_running_is_asked_about(plan, monkeypatch):
    plan.did(swim=0.4)
    assert plan.ask() is not None
    for active, primary in ((False, True), (True, False)):
        other = SimpleNamespace(active=active, primary=primary)
        monkeypatch.setattr(plan.store, "settings_plan", lambda _, other=other: other)
        assert plan.ask() is None


def test_it_isnt_asked_while_a_priority_is_on_or_for_a_few_minutes(plan, monkeypatch):
    plan.did(swim=0.4)
    monkeypatch.setattr(behind_answers, "LEAST_MORE", 500)
    assert plan.ask() is None
    monkeypatch.undo()
    service.set_priority(plan.store, Sport.BIKE, 1, plan.day, MONDAYS[7], plan.now())
    assert plan.ask() is None


def test_running_held_back_is_told_until_its_week_begins(plan):
    plan.did(run=0.4)
    assert service.resume_running(plan.store, plan.day, plan.now())
    with plan.client() as c:
        html = c.get("/today").text
        assert "Next week&#39;s running is" in html and "so running builds up again from there" in html
        assert "Give running priority" not in html and "Set days off" in html
        resume = plan.store.settings().run_resumes[-1]
        week = next(w for w in season(plan.store.settings()) if w.start == MONDAYS[6])
        plan.day = MONDAYS[6]
        assert "running is" not in c.get("/today").text
        plan.day = TODAY
        service.undo(plan.store, week, f"running-{resume.start}", plan.day, plan.now())
        assert "running is" not in c.get("/today").text


def test_a_new_pace_is_asked_first_and_a_bigger_set_last(plan, monkeypatch):
    plan.did(swim=0.4)
    from tri_planner.web import today as page

    asked = []
    monkeypatch.setattr(step_up_answers, "suggestion", lambda *_: asked.append(1))
    view = page.today_view(plan.store, plan.day, plan.now())
    assert view["behind"] and not asked
    monkeypatch.setattr(page, "pace_views", lambda *_: [{"kind": "suggestion"}])
    view = page.today_view(plan.store, plan.day, plan.now())
    assert view["behind"] is None and not asked
