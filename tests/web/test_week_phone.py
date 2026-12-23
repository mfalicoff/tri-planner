"""The Week page on a phone (docs/design/screens/week-phone.html): the day strip, the hours bar, a finished day's
line, the days a draft changes and Move…'s days (week_phone.py), and the sheets as pages of their own, which is how
they work without JavaScript (synthetic data)."""

import re
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import DAY_FULL, Settings
from tri_planner.planning.actuals import Result, Status, WeekActuals
from tri_planner.planning.plan import season
from tri_planner.planning.planner import DraftMove
from tri_planner.replanning import draft as drafts
from tri_planner.replanning.service import week_schedule
from tri_planner.storage.store import Store
from tri_planner.web import week_phone
from tri_planner.web.app import create_app

TODAY = date(2027, 1, 6)  # a Wednesday: Monday and Tuesday are over
MONDAY = "/week/2027-01-04"


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "phone.db")
    s.save_settings(Settings())
    s.mark_set_up()
    yield s
    s.close()


@pytest.fixture
def week(store):
    w = next(w for w in season(store.settings()) if w.start <= TODAY < w.start + timedelta(days=7))
    week_schedule(store, w, w.start)
    return w


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: TODAY, now=lambda: datetime(2027, 1, 6, 12, 0, tzinfo=UTC))
    with TestClient(app) as c:
        yield sign_in(c)


def dates(week):
    return [week.start + timedelta(days=d) for d in range(7)]


def test_the_strip_has_a_dot_per_session_hollow_when_missed_and_opens_on_today(store, week):
    schedule = store.schedule(week.start)
    monday = [p for p in schedule.placements if p.day == 0]
    actuals = WeekActuals(sessions={monday[0].session.id: Result(Status.MISSED)})
    days = week_phone.strip(schedule, actuals, dates(week), TODAY, 2)
    assert [d["dn"] for d in days] == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    assert [d["href"] for d in days][:3] == ["#mon", "#tue", "#wed"]
    assert days[0]["past"] and days[1]["past"] and not days[2]["past"]
    assert [d["today"] for d in days] == [False, False, True, False, False, False, False]
    assert [d["current"] for d in days].index(True) == 2, "the day in view starts as today"
    on_monday = [i for i in schedule.on(0) if getattr(i, "kind", None) is None or i.kind.value != "blocked"]
    assert len(days[0]["dots"]) == len(on_monday)
    assert [d["missed"] for d in days[0]["dots"]].count(True) == 1
    # A draft's strip links only the days it lists, and the day in view is the first of them.
    days = week_phone.strip(schedule, actuals, dates(week), TODAY, 2, shown=[4, 6], prefix="draft-")
    assert [d["href"] for d in days] == [None, None, None, None, "#draft-fri", None, "#draft-sun"]
    assert days[4]["current"]


def test_the_hours_bar_is_done_then_still_to_do_per_sport_without_strength(store, week):
    schedule = store.schedule(week.start)
    swim = next(p for p in schedule.placements if p.session.sport.value == "swim")
    actuals = WeekActuals(sessions={swim.session.id: Result(Status.PARTIAL, 20)})
    totals = [("swim", "Swim", 120), ("bike", "Bike", 300), ("strength", "Strength", 90)]
    bar = week_phone.hours_bar(schedule, actuals, totals)
    assert bar["parts"] == [
        {"sport": "swim", "done": True, "flex": 0.33},
        {"sport": "swim", "done": False, "flex": 1.67},
        {"sport": "bike", "done": False, "flex": 5.0},
    ]
    assert bar["key"] == totals


def test_a_finished_day_folds_to_what_happened(store, week):
    schedule = store.schedule(week.start)
    monday = [p for p in schedule.placements if p.day == 0]
    assert len(monday) >= 2
    actuals = WeekActuals(
        sessions={monday[0].session.id: Result(Status.MISSED), monday[1].session.id: Result(Status.PARTIAL, 20)}
    )
    assert [x["text"] for x in week_phone.fold(schedule, actuals, 0)] == ["1 missed", "1 partly done"]
    # Nothing to tell from (no data source): how many there were.
    assert week_phone.fold(schedule, WeekActuals(), 0) == [{"status": None, "text": f"{len(monday)} sessions"}]


def test_the_draft_lists_the_days_it_changes(store, week):
    key, thing, target = next(
        (k, t, x)
        for k in drafts.movable_now(store, week, TODAY)[1]
        if k.startswith("s:")
        for t, xs in [drafts.target_list(store, week, TODAY, k)]
        for x in xs
        if x.ok and not x.swap and x.day != t.day
    )
    before = store.schedule(week.start)
    after = drafts.move(store, week, TODAY, key, target.day, target.window.name, 0)
    days = week_phone.changed_days(before, after, [], 2)
    assert thing.day in days and target.day in days
    assert all(d >= 2 for d in days), "days that are over don't change"
    assert week_phone.changed_days(before, before, [], 2) == []
    assert week_phone.changed_days(before, before, [{"day": 5}], 2) == [5]


def test_the_draft_lists_the_athletes_move_even_when_the_replan_put_it_back(store, week):
    # The re-plan didn't keep the move and gave no rule for it: the session is where it was, and still the draft
    # shows the move's days, the session marked on its own day.
    before = store.schedule(week.start)
    p = next(x for x in before.placements if x.day >= 3)
    move = DraftMove(
        session=p.session.id, weekday=2, window=p.window, start=p.start, from_weekday=p.day, from_start=p.start
    )
    assert week_phone.changed_days(before, before, [], 2) == []
    days = week_phone.changed_days(before, before, [], 2, [move], {p.session.id})
    assert days == sorted({2, p.day})
    # A move from a day that is over lists only the days still to come.
    gone = move.model_copy(update={"from_weekday": 0})
    assert week_phone.changed_days(before, before, [], 2, [gone]) == [2]


def test_move_days_say_in_each_row_whether_it_can_go(store, week):
    schedule, things = drafts.movable_now(store, week, TODAY)
    key = next(k for k in things if k.startswith("s:"))
    thing, targets = drafts.target_list(store, week, TODAY, key)
    rows = week_phone.move_days(schedule, thing, targets, 2)
    assert [r["day"] for r in rows] == sorted({t.day for t in targets if t.day >= 2})
    here = next(r for r in rows if r["day"] == thing.day)
    assert (here["kind"], here["text"]) == ("here", "Where it is now")
    for r in rows:
        mine = [t for t in targets if t.day == r["day"]]
        assert r["go"] == any(t.ok for t in mine)
        if r["kind"] == "no":
            assert not r["go"] and r["text"][:1].isupper()
            assert r["text"].lower().startswith(mine[0].long_reason[:10].lower())
        if r["kind"] == "ok":
            assert r["text"].startswith("Can go here: ")
        if r["kind"] == "swap":
            assert r["text"].startswith("Swap with ") and ", which goes to " in r["text"]
        assert sum(b["px"] for b in r["blocks"]) >= 4 * len(r["blocks"])
    assert week_phone.passed_line(2).startswith("Monday and Tuesday are over. Rules across days")
    assert week_phone.passed_line(1).startswith("Monday is over.")
    assert week_phone._hours(135) == "2.3 h" and week_phone._hours(120) == "2 h" and week_phone._hours(48) == "0.8 h"


def test_the_actions_line(store, week):
    schedule, things = drafts.movable_now(store, week, TODAY)
    thing = next(t for t in things.values() if t.placement is not None and t.placement.session.key)
    card = {"hard": True, "moderate": False, "duration": "75 min", "place": "Trainer"}
    line = week_phone.actions_line(thing, card)
    assert line.endswith(" · 75 min · Trainer · Hard, key")
    assert line.startswith(f"{DAY_FULL[thing.day]} ")
    assert re.search(r" \d{1,2}:\d\d–\d{1,2}:\d\d · ", line)
    event = next((t for t in things.values() if t.event is not None), None)
    if event is not None:
        assert week_phone.actions_line(event, None).startswith(DAY_FULL[event.day])


def sheet(page: str) -> str:
    m = re.search(r'<div class="sheet-layer phone-only" id="sheet".*', page, re.S)
    assert m, "the page has a sheet"
    return m.group(0)


def test_the_phone_week_has_its_strip_notes_row_and_folded_days(client):
    page = client.get(MONDAY).text
    assert '<nav class="strip phone-only" aria-label="Days">' in page
    assert 'class="notes-row phone-only" href="#notes"' in page and 'id="notes"' in page
    assert '<section class="day" id="mon"' in page and '<details class="fold">' in page
    assert 'class="hours phone-only"' in page
    assert 'id="sheet"' not in page
    assert '<script src="/static/week-phone.js" defer></script>' in page
    # A movable session's "…" opens its actions; without JavaScript, as a page.
    keys = re.findall(r'<a class="card-more" href="/week/2027-01-04\?act=([^"]+)" data-sheet data-key="([^"]+)"', page)
    assert keys


def test_the_sheets_are_pages_of_their_own(client):
    page = client.get(MONDAY).text
    key = re.search(r'data-sheet data-key="(s:[^"]+)"', page).group(1)
    acts = sheet(client.get(f"{MONDAY}?act={key}").text)
    assert 'role="dialog" aria-modal="true"' in acts and "Move to another day or time…" in acts
    assert "Open session" in acts and ">Cancel</a>" in acts
    days = client.get(f"{MONDAY}?move={key}").text
    assert 'class="week-head sheet-open"' in days, "the head shows the title only behind the sheet"
    days = sheet(days)
    assert "1 of 2 · Pick a day" in days and "Monday and Tuesday are over." in days
    assert "Where it is now" in days
    day = re.search(r'class="dl[^"]*" href="([^"]+)" data-sheet', days).group(1).replace("&amp;", "&")
    time_step = sheet(client.get(day).text)
    assert "2 of 2 · Pick a time on " in time_step and "Move into draft" in time_step
    assert re.search(r'<input class="sr-only" type="radio" name="where" value="[^"]+" checked>', time_step)


def test_a_draft_on_a_phone_has_its_days_first_and_a_bar(client):
    page = client.get(MONDAY).text
    key = re.search(r'data-sheet data-key="(s:[^"]+)"', page).group(1)
    time_step = sheet(client.get(f"{MONDAY}?move={key}").text)
    days = [int(d) for d in re.findall(r'class="dl[^"]*" href="[^"]+day=(\d)"', time_step)]
    form = sheet(client.get(f"{MONDAY}?move={key}&day={days[-1]}").text)
    where = re.search(r'name="where" value="([^"]+)"', form).group(1)
    r = client.post(
        "/week/2027-01-04/draft/move", data={"key": key, "day": days[-1], "where": where}, follow_redirects=True
    )
    page = r.text
    assert 'class="draft-bar phone-only" role="region" aria-label="Draft"' in page
    assert "draft-switch" not in page and "draft-card" not in page
    assert '<section class="day" id="draft-' in page
    assert 'aria-current="true"' in page
    review = client.get(f"{MONDAY}?review=1").text
    assert "What the draft changes" in sheet(review) and "Hours against this week" in sheet(review)
    assert 'action="/week/2027-01-04/draft/apply"' in sheet(review)
    assert 'action="/week/2027-01-04/draft/discard"' in sheet(review)
