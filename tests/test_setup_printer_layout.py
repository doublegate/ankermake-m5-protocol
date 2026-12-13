"""Setup > Printer lays its cards out in two independent column stacks.

The cards used to sit in Bootstrap rows of two ``col-lg-6`` columns, so each row was as tall as
its taller card: once "Refresh Printer IP" grew (v1.18.0), a large empty gap opened under "Upload
Speed" before "Hotend".  Each half of the page is now one vertical stack, so a tall card on one
side no longer pushes the other side down.  On narrow screens the two stacks follow each other.
"""

import re
from html.parser import HTMLParser
from pathlib import Path

SETUP = Path(__file__).resolve().parents[1] / "static" / "tabs" / "setup.html"
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


class _Node:
    def __init__(self, tag, attrs):
        self.tag = tag
        self.attrs = dict(attrs)
        self.children = []
        self.text = []

    @property
    def classes(self):
        return (self.attrs.get("class") or "").split()

    def all_text(self):
        words = " ".join(self.text).split()
        for child in self.children:
            words += child.all_text()
        return words

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__()
        self.root = _Node("root", {})
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(_Node(tag, attrs))

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        while len(self.stack) > 1:
            if self.stack.pop().tag == tag:
                break

    def handle_data(self, data):
        self.stack[-1].text.append(data)


def _pane():
    tree = _Tree()
    # Jinja expressions are not HTML; keep the tags around them parseable.
    tree.feed(re.sub(r"\{\{.*?\}\}|\{%.*?%\}", "", SETUP.read_text(encoding="utf-8")))
    return next(node for node in tree.root.walk() if node.attrs.get("id") == "setup-printer-pane")


def _card_titles(stack):
    titles = []
    for card in stack.children:
        assert "card" in card.classes, card.attrs
        header = next(child for child in card.children if "card-header" in child.classes)
        # Headers with buttons keep the title in a <span>.
        title = next((child for child in header.children if child.tag == "span"), header)
        titles.append(" ".join(title.all_text()))
    return titles


def test_printer_cards_sit_in_two_independent_stacks():
    (row,) = _pane().children
    assert "row" in row.classes
    left, right, full = row.children
    assert [c for c in left.classes if c.startswith("col")] == ["col-lg-6"]
    assert [c for c in right.classes if c.startswith("col")] == ["col-lg-6"]
    assert [c for c in full.classes if c.startswith("col")] == ["col-12"]

    (left_stack,) = left.children
    (right_stack,) = right.children
    for stack in (left_stack, right_stack):
        assert "vstack" in stack.classes and "gap-3" in stack.classes

    assert _card_titles(left_stack) == ["Reload Ankerctl Services", "Upload Speed", "Hotend"]
    assert _card_titles(right_stack) == ["Printer MQTT Broker", "Refresh Printer IP"]
    assert "Snapshot" in " ".join(full.all_text())


def test_no_printer_card_stretches_to_a_row_height():
    cards = [node for node in _pane().walk() if "card" in node.classes]
    assert len(cards) == 6
    assert not [card.attrs for card in cards if "h-100" in card.classes]


def test_printer_pane_keeps_its_element_ids():
    ids = {node.attrs["id"] for node in _pane().walk() if "id" in node.attrs}
    for element_id in ("printer-ip-form", "printer-ip-input", "printer-hotend-status"):
        assert element_id in ids
