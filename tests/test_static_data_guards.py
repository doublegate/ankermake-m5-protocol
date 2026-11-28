import hashlib
import json
from pathlib import Path

from cli.countrycodes import country_codes


def test_countrycodes_snapshot_guard():
    normalized = json.dumps(country_codes, sort_keys=True, separators=(",", ":"))
    by_code = {entry["c"]: entry["n"] for entry in country_codes}

    assert len(country_codes) == 249
    assert by_code["DE"] == "Germany"
    assert by_code["US"] == "United States"
    assert by_code["JP"] == "Japan"
    assert hashlib.sha256(normalized.encode()).hexdigest() == "efe89ec0eb41a86eeb0b1254ccc5c8f3868f1194120984d8b306584a7d11a037"


_STATIC = Path(__file__).resolve().parent.parent / "static"


def _ankersrv_js():
    return (_STATIC / "ankersrv.js").read_text(encoding="utf-8")


def test_autolevel_progress_label_is_english():
    """FORK-04: the auto-leveling progress label was left in German ("Punkt")."""
    js = _ankersrv_js()
    assert "Punkt" not in js
    assert "Auto-Leveling… Point ${escapeHtml(point)} / ${total}" in js
    catalog = json.loads((_STATIC / "i18n" / "en_EN.json").read_text(encoding="utf-8"))
    assert catalog["setup.autolevel_progress"] == "Auto-Leveling… Point {point} / {total}"
