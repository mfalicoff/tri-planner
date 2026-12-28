"""The pages: their routes (`*_routes.py`), what they show and the forms they read. `app.create_app` installs them.

A module per concern. Each `*_routes.py` (Today and session details, Season, Week, Settings and the rest) has an
`install(app, site)`, and `site.py` is what they share. `week_page.py` puts the Week page together from `week_view.py`
(cards, the grid, Move…) and `week_changes.py`; `windows_form.py` and `away_form.py` are its day editor, and
`hours_form.py` a place's opening hours for one week; `add_session.py` is the dialog that adds a session on top of
the plan.
`settings_form.py` reads the Settings form with `form_fields.py`, `thresholds_form.py` and `units.py`. `goal_view.py`
and `starting_view.py` are the Season page's estimate and notes, and `words.py` has the words pages share.

The HTML is in `templates/` and the styles and scripts in `static/`, both beside the packages. `templates/base.html`
is the app chrome every signed-in page extends (the header, the main tabs, then Settings: Tab reaches the tabs first).
`static/tokens.css` and `static/fonts/` are copies of the design system in docs/design (a test keeps them the same)
and the stylesheet of every page; `static/app.css` adds the few shared extras, and most pages have a stylesheet of
their own. A form that re-plans before its page comes back holds the page meanwhile (`static/replan-busy.js`, which
lists those routes: a new one gets a line there).
"""
