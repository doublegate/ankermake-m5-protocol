"""Third-party front-end files match static/vendor/MANIFEST.json (T-04.3-01).

The manifest records, per package, the npm tarball and its registry integrity value, and the
sha256 of every file committed from it. A file edited by hand, an unrecorded vendor file, or a
template pointing at a vendor file that is not there fails here.
"""

import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "static" / "vendor"
MANIFEST = json.loads((VENDOR / "MANIFEST.json").read_text())


def _recorded() -> dict[str, str]:
    return {path: digest for pkg in MANIFEST["packages"].values() for path, digest in pkg["files"].items()}


def test_every_vendor_file_matches_its_recorded_checksum():
    for path, digest in _recorded().items():
        assert hashlib.sha256((VENDOR / path).read_bytes()).hexdigest() == digest, path


def test_no_unrecorded_files_in_the_vendor_directory():
    present = {p.relative_to(VENDOR).as_posix() for p in VENDOR.rglob("*") if p.is_file()}
    assert present - {"MANIFEST.json"} == set(_recorded())


def test_every_package_names_its_source_version_and_license():
    for name, pkg in MANIFEST["packages"].items():
        assert pkg["tarball"].startswith("https://registry.npmjs.org/"), name
        assert pkg["integrity"].startswith("sha512-"), name
        assert re.fullmatch(r"\d+\.\d+\.\d+", pkg["version"]), name
        assert pkg["license"], name


def test_templates_reference_only_vendored_files():
    base = (ROOT / "static" / "base.html").read_text()
    for ref in re.findall(r'static_(?:css|script)\("vendor/([^"]+)"\)', base):
        assert ref in _recorded(), ref
