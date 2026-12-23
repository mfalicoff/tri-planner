"""MacroFactor export and workout CSV import. Every workbook here is synthetic, built with the export's sheets
and headers (no values from a real export)."""

import io
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from signin import sign_in

from tri_planner.core.settings import Settings
from tri_planner.planning.activity import Activity
from tri_planner.planning.actuals import Status
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.week_types import Placement, Schedule
from tri_planner.sources import health_import as hi
from tri_planner.sources import macrofactor as mf
from tri_planner.storage.store import Store
from tri_planner.training.load import actual_by_day
from tri_planner.training.matching import match_week
from tri_planner.web.app import create_app

TZ = ZoneInfo("America/Toronto")
LB = 0.45359237
MUSCLES = [
    "Chest",
    "Quads",
    "Upper Back",
    "Glutes",
    "Lats",
    "Hamstrings",
    "Biceps",
    "Triceps",
    "Front Delts",
    "Side Delts",
    "Lower Back",
    "Abs",
    "Calves",
    "Upper Traps",
    "Rear Delts",
    "Forearms",
    "Obliques",
    "Abductors",
    "Adductors",
    "Neck",
    "Tibialis",
    "Serratus",
]
QUICK = [
    "Date",
    "Expenditure",
    "Trend Weight ({w})",
    "Weight ({w})",
    "Calories (kcal)",
    "Protein (g)",
    "Fat (g)",
    "Carbs (g)",
    "Steps",
    "Alcohol (g)",
    "Fiber (g)",
    "Sodium (mg)",
]
LOG = [
    "Date",
    "Workout Duration",
    "Workout",
    "Exercise",
    "Exercise Base Weight ({w})",
    "Set Type",
    "Weight ({w})",
    "Reps",
    "RIR",
    "Duration",
    "Distance short (m)",
    "Distance long (km)",
]


def workbook(
    days: list[tuple],
    sets: list[tuple],
    muscle_sets: dict[date, dict[str, float]] | None = None,
    muscle_volume: dict[date, dict[str, float]] | None = None,
    unit: str = "lb",
) -> bytes:
    """A synthetic export. ``days``: (date, expenditure, trend, weight, kcal, protein, fat, carbs, steps), None
    for an empty cell. ``sets``: (date, duration s, workout, exercise, set type, weight, reps)."""
    book = Workbook()
    quick = book.active
    quick.title = "Quick Export"
    quick.append([h.format(w=unit) for h in QUICK])
    for d, *values in days:
        quick.append([datetime.combine(d, time()), *values, None, 12.0, 1500.0])
    food = book.create_sheet("Food Log")
    food.append(["Date", "Time", "Food Name", "Serving Size", "Calories (kcal)", "Fat (g)", "Carbs (g)", "Protein (g)"])
    food.append([datetime(2027, 2, 1), "08:00", "Synthetic oats", "1 cup", 300, 5, 54, 10])
    for title, values, suffix in (
        ("Muscle Groups - Sets", muscle_sets, "sets"),
        ("Muscle Groups - Volume", muscle_volume, unit),
    ):
        if values is None:
            continue
        sheet = book.create_sheet(title)
        sheet.append(["Date", *(f"{m} ({suffix})" for m in MUSCLES)])
        for d, row in values.items():
            sheet.append([datetime.combine(d, time()), *(row.get(m, 0) for m in MUSCLES)])
    log = book.create_sheet("Workout Log")
    log.append([h.format(w=unit) for h in LOG])
    for d, seconds, workout, exercise, set_type, weight, reps in sets:
        log.append([d.isoformat(), seconds, workout, exercise, 45, set_type, weight, reps, 2, None, None, None])
    program = book.create_sheet("Active Program")
    program.append(["Synthetic program", "4 cycles", "deload"])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


D1, D2, D3 = date(2027, 2, 8), date(2027, 2, 9), date(2027, 2, 10)
LEG_DAY = [
    (D1, 3600, "Program (Legs #1)", "Back Squat", "Warm-Up Set", 95, 8),
    (D1, 3600, "Program (Legs #1)", "Back Squat", "Standard Set", 185, 5),
    (D1, 3600, "Program (Legs #1)", "Back Squat", "Standard Set", 185, 5),
    (D1, 3600, "Program (Legs #1)", "Leg Curl", "Failure Set", 80, 12),
]
UPPER_DAY = [
    (D3, 2700, "Program (Upper #1)", "Bench Press", "Warm-Up Set", 95, 8),
    (D3, 2700, "Program (Upper #1)", "Bench Press", "Standard Set", 155, 6),
]
DAYS = [
    (D1, 2900, 165.0, 165.4, 2600, 150, 70, 300, 9000),
    (D2, 2800, 165.1, None, 2500, 140, None, 290, None),
    (D3, None, None, None, None, None, None, None, None),
]
MUSCLE_SETS = {D1: {"Quads": 2, "Glutes": 1, "Hamstrings": 1.5, "Calves": 0}, D3: {"Chest": 2, "Triceps": 1}}
MUSCLE_VOLUME = {D1: {"Quads": 1850, "Glutes": 925, "Hamstrings": 960}, D3: {"Chest": 930}}


def export(**kw) -> bytes:
    return workbook(DAYS, LEG_DAY + UPPER_DAY, MUSCLE_SETS, MUSCLE_VOLUME, **kw)


@pytest.fixture
def store() -> Store:
    s = Store(":memory:")
    mf.ensure_tables(s)
    return s


# Reading the export


def test_reads_daily_values_in_metric():
    e = mf.read_file(export())
    assert (e.source, e.first, e.last) == ("macrofactor", D1, D3)
    day = e.nutrition[D1]
    assert day["expenditure_kcal"] == 2900
    assert day["trend_weight_kg"] == pytest.approx(165.0 * LB, abs=0.01)
    assert day["weight_kg"] == pytest.approx(165.4 * LB, abs=0.01)
    assert (day["calories_kcal"], day["protein_g"], day["fat_g"], day["carbohydrate_g"]) == (2600, 150, 70, 300)
    assert day["steps"] == 9000
    assert "weight_kg" not in e.nutrition[D2] and "fat_g" not in e.nutrition[D2]
    assert e.nutrition[D3] == {}


def test_kilogram_exports_are_stored_as_they_are():
    e = mf.read_file(export(unit="kg"))
    assert e.nutrition[D1]["weight_kg"] == 165.4
    assert e.workouts[0].sets[1].weight_kg == 185


def test_reads_workouts_with_their_sets():
    e = mf.read_file(export())
    legs, upper = e.workouts
    assert (legs.day, legs.name, legs.duration_s) == (D1, "Program (Legs #1)", 3600)
    assert len(legs.sets) == 4 and legs.sets[0].warmup and not legs.sets[3].warmup
    # Warm-up sets don't count: 2 × 185 lb × 5 + 80 lb × 12.
    assert len(legs.working_sets) == 3
    assert legs.volume_kg == pytest.approx((2 * 185 * 5 + 80 * 12) * LB, abs=0.1)
    assert (upper.day, upper.name, upper.duration_s) == (D3, "Program (Upper #1)", 2700)


def test_leg_sets_and_volume_come_from_the_muscle_group_sheets():
    e = mf.read_file(export())
    leg = e.legs[D1]
    assert leg.leg_sets == 4.5  # quads, glutes, hamstrings, calves; chest and the rest don't count
    assert leg.leg_volume_kg == pytest.approx((1850 + 925 + 960) * LB, abs=0.1)
    assert D3 not in e.legs  # an upper-body day


def test_without_muscle_group_sheets_leg_sets_come_from_exercise_names():
    e = mf.read_file(workbook(DAYS, LEG_DAY + UPPER_DAY))
    assert e.legs[D1].leg_sets == 3  # the warm-up set doesn't count
    assert D3 not in e.legs


def test_rejects_files_that_are_not_exports():
    with pytest.raises(mf.ImportRejected, match="couldn't be opened"):
        mf.read_file(b"PK\x03\x04 not really a zip")
    book = Workbook()
    book.active.title = "Something else"
    out = io.BytesIO()
    book.save(out)
    with pytest.raises(mf.ImportRejected, match="isn't a MacroFactor export"):
        mf.read_file(out.getvalue())
    with pytest.raises(mf.ImportRejected, match="empty"):
        mf.read_file(b"")


# The CSV fallback


CSV = b"""date,exercise,sets,reps,weight (lb)
2027-02-08,Back squat,3,5,185
2027-02-08,Bench press,3,8,135
2027-02-10,Romanian deadlift,2,10,135
"""


def test_reads_a_workout_csv():
    e = mf.read_file(CSV)
    assert (e.source, e.first, e.last) == ("workouts-csv", D1, D3)
    first, second = e.workouts
    assert (first.day, first.name, len(first.sets)) == (D1, "Strength", 6)
    assert first.duration_s == 6 * mf.SECONDS_PER_SET  # no duration column: 3 minutes a set
    assert first.sets[0].weight_kg == pytest.approx(185 * LB, abs=0.01)
    assert e.legs[D1].leg_sets == 3 and e.legs[D3].leg_sets == 2
    assert e.nutrition is None


def test_csv_with_semicolons_names_and_minutes():
    e = mf.read_file(b"Date;Workout;Exercise;Sets;Reps;Weight (kg);Duration\n2027-02-08;Lower;Lunge;2;10;20;40\n")
    [w] = e.workouts
    assert (w.name, w.duration_s, w.sets[0].weight_kg) == ("Lower", 2400, 20)


def test_csv_needs_date_and_exercise():
    with pytest.raises(mf.ImportRejected, match="date and exercise"):
        mf.read_file(b"day of week,lift\nMonday,squat\n")
    with pytest.raises(mf.ImportRejected, match="unit"):
        mf.read_file(b"date,exercise,weight (stone)\n2027-02-08,squat,10\n")


# Storage


def test_import_stores_nutrition_workouts_and_leg_days(store):
    last = mf.save(store, mf.read_file(export()), TZ, now=datetime(2027, 2, 14, 9, tzinfo=TZ))
    days = hi.nutrition_days(store, "macrofactor")
    assert [d.day for d in days] == [D1, D2]  # a day with nothing logged isn't stored
    assert days[0].expenditure_kcal == 2900 and days[0].steps == 9000
    workouts = store.activities("macrofactor")
    assert [(a.sport, a.name, a.duration_s) for a in workouts] == [
        ("strength", "Program (Legs #1)", 3600),
        ("strength", "Program (Upper #1)", 2700),
    ]
    assert workouts[0].start == datetime.combine(D1, time(12), TZ)
    sets = mf.workout_sets(store, "macrofactor", workouts[0].source_id)
    assert [s.exercise for s in sets] == ["Back Squat"] * 3 + ["Leg Curl"]
    assert mf.leg_days(store)[D1].leg_sets == 4.5
    assert last.text() == "Last import Feb 14: Feb 8 – Feb 10, 2 workouts"
    assert mf.last_import(store) == last


def test_importing_again_replaces_overlapping_days(store):
    mf.save(store, mf.read_file(export()), TZ)
    mf.save(store, mf.read_file(export()), TZ)
    assert len(store.activities("macrofactor")) == 2
    assert len(hi.nutrition_days(store, "macrofactor")) == 2
    # A later export without the first day's workout, covering it: the workout goes.
    mf.save(store, mf.read_file(workbook(DAYS, UPPER_DAY, MUSCLE_SETS, MUSCLE_VOLUME)), TZ)
    assert [a.name for a in store.activities("macrofactor")] == ["Program (Upper #1)"]
    assert D1 in mf.leg_days(store)  # still in the muscle-group sheet
    # An export of a later period leaves earlier days alone.
    later = date(2027, 3, 1)
    mf.save(store, mf.read_file(workbook([(later, 2700, 164, 164, 2400, 150, 70, 280, 8000)], [])), TZ)
    assert len(hi.nutrition_days(store, "macrofactor")) == 3
    assert len(store.activities("macrofactor")) == 1


def test_a_day_both_sources_sent_is_read_once(store):
    hi.save_days(
        store,
        [hi.NutritionDay("health-auto-export", D1, calories_kcal=2550, fat_g=72, weight_kg=75.0)],
        {D1: {"calories_kcal", "fat_g", "weight_kg"}},
    )
    hi.save_days(store, [hi.NutritionDay("health-auto-export", D3, weight_kg=74.8)], {D3: {"weight_kg"}})
    mf.save(store, mf.read_file(export(unit="kg")), TZ)
    daily = {d.day: d for d in hi.daily(store)}
    assert list(daily) == [D1, D2, D3]
    assert daily[D1].source == "macrofactor"  # MacroFactor's own figures win every field it has
    assert (daily[D1].calories_kcal, daily[D1].weight_kg, daily[D1].expenditure_kcal) == (2600, 165.4, 2900)
    assert daily[D3].source == "health-auto-export" and daily[D3].weight_kg == 74.8


def test_old_nutrition_table_gains_the_new_columns(tmp_path):
    db = tmp_path / "old.db"
    s = Store(db)
    s.db.executescript(
        "create table nutrition_days (source text not null, day text not null, calories_kcal real, "
        "carbohydrate_g real, protein_g real, fat_g real, weight_kg real, updated_at text not null, "
        "primary key (source, day));"
    )
    s.db.execute("insert into nutrition_days values ('health-auto-export', '2027-02-08', 2000, 200, 100, 60, 75, 'x')")
    mf.ensure_tables(s)
    [day] = hi.nutrition_days(s)
    assert day.calories_kcal == 2000 and day.expenditure_kcal is None


# Planned against done and training load


def garmin_strength(day: date) -> Activity:
    start = datetime.combine(day, time(18), TZ).astimezone(UTC)
    return Activity("garmin", f"g-{day}", "strength", "strength_training", "Strength", start, 3000, avg_hr=110)


def test_a_watch_recording_of_the_same_workout_is_counted_once(store):
    mf.save(store, mf.read_file(export()), TZ)
    store.save_activity(garmin_strength(D1))
    kept = mf.without_duplicates(store.activities(), TZ)
    assert [(a.source, a.start.astimezone(TZ).date()) for a in kept] == [("garmin", D1), ("macrofactor", D3)]
    days, _ = actual_by_day(store, Settings(), D3, TZ)
    assert set(days) == {D1, D3}
    only_import = {D3: days[D3]}
    store.db.execute("delete from activities where source = 'garmin'")
    days, _ = actual_by_day(store, Settings(), D3, TZ)
    assert days[D3] == only_import[D3] and days[D1] > 0  # an unplanned or unrecorded workout still counts


def test_imported_workouts_match_planned_strength_sessions(store):
    monday = date(2027, 2, 8)
    legs = Session("strength-1", Sport.STRENGTH, "Strength: legs", 45, Intensity.MODERATE, legs=True)
    upper = Session("strength-2", Sport.STRENGTH, "Strength: push", 45, Intensity.MODERATE)
    schedule = Schedule(
        monday,
        [
            Placement(legs, 0, "Evening", time(17), 45, indoor=True, shortened=False),
            Placement(upper, 4, "Evening", time(17), 45, indoor=True, shortened=False),
        ],
        [],
        [],
        [],
        0,
        True,
    )
    mf.save(store, mf.read_file(export()), TZ)  # legs on Monday, upper body on Wednesday
    acts = mf.without_duplicates(store.activities(), TZ)
    actuals = match_week(schedule, acts, TZ, monday + timedelta(days=7), store.tracked_from())
    done = actuals.session(schedule.placements[0])
    assert done.status is Status.DONE and done.minutes == 60
    assert done.activities[0].name == "Program (Legs #1)"
    assert actuals.session(schedule.placements[1]).status is Status.MISSED
    # Wednesday's workout wasn't planned: it shows as unplanned and still counts toward load.
    assert [(u.activity.name, u.day) for u in actuals.unplanned] == [("Program (Upper #1)", 2)]


# Settings


@pytest.fixture
def client(tmp_path) -> TestClient:
    return sign_in(TestClient(create_app(tmp_path / "t.db", today=lambda: date(2027, 2, 16), run_jobs=False)))


def test_upload_from_settings(client):
    r = client.post(
        "/settings/macrofactor/import",
        files={"file": ("MacroFactor-export.xlsx", export(), "application/octet-stream")},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/settings/connections/macrofactor?macrofactor=imported"
    page = client.get(r.headers["location"]).text
    assert "MacroFactor export" in page
    assert "Imported 2 workouts and 2 days of nutrition." in page
    assert "Feb 8 – Feb 10, 2 workouts" in page
    assert len(client.app.state.store.activities("macrofactor")) == 2


def test_upload_shows_why_a_file_was_refused(client):
    r = client.post("/settings/macrofactor/import", files={"file": ("notes.txt", b"hello", "text/plain")})
    assert r.status_code == 200
    assert "Not imported: The CSV needs a header row" in r.text
    r = client.post("/settings/macrofactor/import", data={"other": "x"})
    assert "Not imported: Choose a file to upload." in r.text


def test_a_file_over_the_limit_is_refused_and_nothing_kept(client, monkeypatch):
    refused = (
        "/settings/connections/macrofactor?macrofactor_error=The%20file%20is%20too%20large%20%28over%2050%20MB%29."
    )
    # By what the request says it is (64 kB more allowed for the form around the file), then by the file as read.
    for limit in (100, len(export()) - 1):
        monkeypatch.setattr(mf, "MAX_UPLOAD_BYTES", limit)
        file = export() if limit > 100 else export() + b"0" * 70_000
        r = client.post("/settings/macrofactor/import", files={"file": ("export.xlsx", file)}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == refused
    assert client.app.state.store.activities("macrofactor") == []


def test_the_upload_needs_a_session(client):
    client.cookies.clear()
    files = {"file": ("export.xlsx", export(), "application/octet-stream")}
    r = client.post("/settings/macrofactor/import", files=files, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/sign-in")
    assert client.app.state.store.activities("macrofactor") == []


def test_settings_without_an_import(client):
    page = client.get("/settings/connections/macrofactor").text
    assert 'id="macrofactor"' in page and "Last import" not in page and "Not imported" not in page


def test_import_skips_values_no_person_can_have_and_future_days(store):
    future = date(2027, 12, 8)
    hi.save_days(store, [hi.NutritionDay("macrofactor", future, weight_kg=60.0)], {future: {"weight_kg"}})
    days = [
        # 0 lb and 9999 lb weights, negative-free but absurd calories, sane protein.
        (D1, 2900, 0.0, 9999.0, 1e308, 150, 70, 300, 9000),
        (D2, 2800, 165.1, 165.0, 2500, 140, None, 290, None),
        (date(2027, 2, 20), 2800, 165.0, 165.0, 2500, 140, 70, 290, 8000),  # after today
    ]
    last = mf.save(store, mf.read_file(workbook(days, [])), TZ, today=date(2027, 2, 16))
    stored = {d.day: d for d in hi.nutrition_days(store, "macrofactor")}
    assert list(stored) == [D1, D2]  # the day after today, and the one an earlier import stored, are gone
    assert (stored[D1].weight_kg, stored[D1].trend_weight_kg, stored[D1].calories_kcal) == (None, None, None)
    assert stored[D1].protein_g == 150 and stored[D2].weight_kg == pytest.approx(165.0 * LB, abs=0.01)
    assert last.days == 2 and last.skipped == 3 + 8  # three on D1, every value of the later day
    assert mf.last_import(store).skipped == last.skipped


def test_upload_says_how_many_values_it_skipped(client):
    days = [(D1, 2900, 165.0, 9999.0, 2600, 150, 70, 300, 9000), (D2, 2800, 165.1, None, 2500, 140, None, 290, None)]
    data = workbook(days, LEG_DAY)
    r = client.post("/settings/macrofactor/import", files={"file": ("export.xlsx", data, "application/octet-stream")})
    assert "Imported 1 workout and 2 days of nutrition. Skipped 1 value no person can have, or dated after today." in (
        r.text
    )
