"""The Home tab's Live Console starts collapsed (maintainer request, v1.18.0)."""

import re
from html.parser import HTMLParser
from pathlib import Path

from _frontend_js import source

HOME = Path(__file__).resolve().parents[1] / "static" / "tabs" / "home.html"


class _Elements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.by_id = {}
        self.toggles = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.by_id[attrs["id"]] = attrs
        if attrs.get("data-bs-toggle") == "collapse":
            self.toggles[attrs.get("data-bs-target")] = attrs


def _parse():
    parser = _Elements()
    # Jinja expressions are not HTML; keep the tags around them parseable.
    parser.feed(re.sub(r"\{\{.*?\}\}|\{%.*?%\}", "", HOME.read_text(encoding="utf-8")))
    return parser


def test_live_console_starts_collapsed_with_a_matching_toggle():
    page = _parse()
    section = page.by_id["home-console-section"]
    assert section["class"].split() == ["collapse"]
    toggle = page.toggles["#home-console-section"]
    assert toggle["aria-expanded"] == "false"
    assert toggle["aria-controls"] == "home-console-section"


def test_the_other_home_sections_still_start_open():
    page = _parse()
    for section_id in ("temp-graph-section", "upload-progress-section", "video-controls-section"):
        assert "show" in page.by_id[section_id]["class"].split()
        assert page.toggles[f"#{section_id}"]["aria-expanded"] == "true"


def test_console_keeps_loading_while_collapsed():
    """The viewer starts from the console's content element, not from the section being shown,
    and nothing stores or restores the collapse state; so the status line stays current."""
    page = _parse()
    assert "home-console-content" in page.by_id
    assert "home-console-status" in page.by_id
    js = source("tabs/home-console.js")
    assert 'document.getElementById("home-console-content")' in js
    assert "home-console-section" not in source()
