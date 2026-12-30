"""The pages: their routes (`*_routes.py`), what they show and the forms they read. `app.create_app` installs them.

A module per concern. Each `*_routes.py` (Today and session details, Season, Week, Settings and the rest) has an
`install(app, site)`, and `site.py` is what they share. `week_page.py` puts the Week page together from `week_view.py`
(cards, the grid, Move…) and `week_changes.py`; `away_form.py` is its Away editor, `windows_form.py` a day's
windows as both it and Edit times save them, `hours_form.py` a place's opening hours for one week, and
`times_form.py` Edit times: the calendar's mode in which windows, blocked time, other activities and opening hours
are set on the grid, with the bar of fields that is its form (`templates/_times.html`, `static/week-times.js`);
`add_session.py` is the dialog that adds a session on top of the plan.
`agent_routes.py` is the address an agent connects to over MCP, `agent_access.py` its tokens and `agent_tools.py` what
it can read and change.
`settings_form.py` reads the Settings form with `form_fields.py`, `thresholds_form.py` and `units.py`. `goal_view.py`
and `starting_view.py` are the Season page's estimate and notes, and `words.py` has the words pages share.

The HTML is in `templates/` and the styles and scripts in `static/`, both beside the packages. `templates/base.html`
is the app chrome every signed-in page extends (the header, the main tabs, then Settings: Tab reaches the tabs first).
`static/tokens.css` and `static/fonts/` are copies of the design system in docs/design (a test keeps them the same)
and the stylesheet of every page; `static/app.css` adds the few shared extras, and most pages have a stylesheet of
their own. A form that re-plans before its page comes back holds the page meanwhile (`static/replan-busy.js`, which
lists those routes: a new one gets a line there).
"""
