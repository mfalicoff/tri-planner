"""The screen designs in docs/design: renders match their HTML, and text colours meet WCAG AA."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

DESIGN = Path(__file__).resolve().parent.parent / "docs" / "design"

# (text, background) token pairs the designs put text on.
TEXT_PAIRS = [
    ("ink", "bg"),
    ("muted", "bg"),
    ("muted", "surface"),
    ("muted", "surface-2"),
    ("accent-ink", "surface"),
    ("accent-ink", "accent-soft"),
    ("on-accent", "accent"),
    ("swim-ink", "surface"),
    ("bike-ink", "surface"),
    ("run-ink", "surface"),
    ("strength-ink", "surface"),
    ("other-ink", "surface"),
    ("good", "surface"),
    ("good", "good-soft"),
    ("warn", "surface"),
    ("warn", "warn-soft"),
    ("bad", "surface"),
    ("bad", "bad-soft"),
    ("surface", "ink"),
    ("ink", "warn-soft"),
    ("ink", "bad-soft"),
    # The sport split bar's labels on the sport fills.
    ("on-sport", "swim"),
    ("on-sport", "bike"),
    ("on-sport", "run"),
]


def test_renders_match_the_html():
    result = subprocess.run(
        [sys.executable, str(DESIGN / "render.py"), "--check"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def _tokens() -> dict[str, dict[str, str]]:
    css = (DESIGN / "tokens.css").read_text(encoding="utf-8")
    light, dark = css.split("@media (prefers-color-scheme: dark)", 1)
    dark = dark.split("\n}\n", 1)[0]

    def colours(block: str) -> dict[str, str]:
        return dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-f]{6})", block))

    base = colours(light)
    return {"light": base, "dark": base | colours(dark)}


def _luminance(hex_colour: str) -> float:
    channels = [int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("appearance", ["light", "dark"])
def test_text_colours_meet_wcag_aa(appearance):
    tokens = _tokens()[appearance]
    low = {
        f"{text} on {background}": round(_contrast(tokens[text], tokens[background]), 2)
        for text, background in TEXT_PAIRS
        if _contrast(tokens[text], tokens[background]) < 4.5
    }
    assert not low, low


def test_a_wide_state_renders_only_at_the_widths_it_names():
    sys.path.insert(0, str(DESIGN))
    import render

    widths = render.state_widths()
    assert widths[("week", "wide")] == ("1920", "2560", "3440")
    assert widths[("week", "default")] == ("phone", "desktop")
    wide = [job for job in render.expected() if job[:2] == ("week", "wide")]
    assert {job[2] for job in wide} == {"1920", "2560", "3440"}


def test_a_render_wider_than_its_screen_fails_the_check(tmp_path, monkeypatch):
    """A phone render is 780 px wide (390 px at 2x): a wider one drew a page that scrolls sideways."""
    sys.path.insert(0, str(DESIGN))
    import render
    from PIL import Image

    renders = tmp_path / "renders"
    monkeypatch.setattr(render, "RENDERS", renders)
    monkeypatch.setattr(render, "MANIFEST", renders / "manifest.json")
    monkeypatch.setattr(render, "expected", lambda: [("setup", "step-6", "phone", "light")])
    path = render.render_path("setup", "step-6", "phone", "light")
    path.parent.mkdir(parents=True)
    for width, ok in ((780, True), (898, False)):
        Image.new("RGB", (width, 100)).save(path)
        manifest = {
            "setup/step-6-phone-light.png": {
                "source": render.source_hash("setup", "step-6", "phone", "light"),
                "png": render.sha256(path.read_bytes()),
            }
        }
        render.MANIFEST.write_text(json.dumps(manifest), encoding="utf-8")
        assert (render.check() == 0) is ok
