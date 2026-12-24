"""The Season page's weekly hours, stacked by sport, in every engine on a desktop and a phone: the sports in their
colours, strength striped (a pattern fill each engine draws), the weeks ahead lighter, the legend, each week's
accessible name and the table view. Synthetic activities only."""

from datetime import UTC, date, datetime, time, timedelta

from conftest import MONDAY

from tri_planner.planning.activity import Activity

WEEK = date.fromisoformat(MONDAY)


def synced(sport: str, day: int, minutes: int) -> Activity:
    start = datetime.combine(WEEK + timedelta(days=day), time(12), tzinfo=UTC)
    return Activity("test", f"{sport}-{day}", sport, sport, None, start, minutes * 60, utc_offset_min=0)


def fill(locator) -> str:
    return locator.evaluate("e => getComputedStyle(e).fill")


def test_the_weekly_hours_are_stacked_by_sport(target, own_page, fresh, capture):
    fresh.store.save_activity(synced("swim", 0, 40))
    fresh.store.save_activity(synced("strength", 1, 45))
    page = own_page
    page.goto(f"{fresh.base}/season")
    chart = page.locator(".season-weeks svg.chart.hours:visible")
    assert chart.count() == 1  # the desktop or the phone size, not both
    week = chart.locator(f'a[href="/week/{MONDAY}"]')
    swim, strength = week.locator("rect.seg.done.s-swim"), week.locator("rect.seg.done.s-strength")
    assert swim.count() == 1 and strength.count() == 1
    assert swim.bounding_box()["height"] > 0 and strength.bounding_box()["height"] > 0
    # Swim in its colour; strength striped above it, by its pattern.
    assert fill(swim).startswith("rgb") and "url(" in fill(strength)
    assert strength.bounding_box()["y"] < swim.bounding_box()["y"]
    # The weeks ahead in the lighter colours.
    ahead = chart.locator("rect.seg.ahead.s-bike").first
    assert fill(ahead).startswith(("rgb", "color(")) and fill(ahead) != fill(chart.locator("rect.seg.done").first)
    # Each week names its hours by sport.
    title = week.locator("title").text_content()
    assert "Done 40 min: swim 40 min; strength 45 min, not counted" in title
    key = page.locator(".season-weeks .key")
    for words in ("Swim", "Bike", "Run", "Strength, not counted", "Planned", "Ahead"):
        assert key.get_by_text(words, exact=True).is_visible(), words
    assert page.get_by_text("Strength is drawn on top and isn't counted in them.").is_visible()
    capture(page, "season")
    # The same numbers as a table.
    table = page.locator(".hours-table table")
    assert not table.is_visible()
    page.locator(".hours-table summary").click()
    assert table.is_visible()
    row = table.locator("tbody tr").first
    assert row.locator("td").nth(0).inner_text().startswith("0.7 of ")  # this week's swim: 40 minutes done
    assert table.locator("thead th").all_inner_texts() == ["Week", "Swim", "Bike", "Run", "Weekly hours", "Strength"]


def test_each_score_says_what_it_means(target, own_page, fresh, capture):
    page = own_page
    page.goto(f"{fresh.base}/season")
    fitness, form = page.locator("#score-fitness"), page.locator("#score-form")
    about_fitness, about_form = page.locator("#about-fitness"), page.locator("#about-form")
    assert not about_fitness.is_visible() and not about_form.is_visible()
    # A tap or click opens it, another closes it, and one is open at a time.
    fitness.click()
    assert about_fitness.is_visible() and fitness.get_attribute("aria-expanded") == "true"
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    capture(page, "season-score")
    form.click()
    assert about_form.is_visible() and not about_fitness.is_visible()
    form.click()
    assert not about_form.is_visible()
    form.click()
    page.locator("h1").click()  # elsewhere
    assert not about_form.is_visible()
    # From the keyboard: focus opens it, Escape closes it with focus still on the figure.
    page.locator("#score-fatigue").focus()
    page.keyboard.press("Alt+Shift+Tab" if target.engine == "webkit" else "Shift+Tab")
    focused = "e => e === document.activeElement"
    if target.engine == "webkit" and not fitness.evaluate(focused):
        return  # WebKit's Tab passes over buttons, by the platform's settings
    assert fitness.evaluate(focused) and about_fitness.is_visible()
    page.keyboard.press("Escape")
    assert not about_fitness.is_visible() and fitness.evaluate(focused)


def test_hovering_opens_a_score_and_its_card_can_be_reached(target, own_page, fresh):
    if target.device == "phone":
        return  # no pointer to hover with
    page = own_page
    page.goto(f"{fresh.base}/season")
    card = page.locator("#about-fatigue")
    page.hover("#score-fatigue")
    assert card.is_visible()
    card.hover()
    page.wait_for_timeout(300)
    assert card.is_visible()  # the pointer moved onto it
    page.hover("h1")
    card.wait_for(state="hidden")
