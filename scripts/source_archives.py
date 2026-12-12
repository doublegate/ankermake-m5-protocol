#!/usr/bin/env python3
"""Build the release's source archives from the tracked files only (OPS-23).

The archives used to be a ``zip -r .`` of the checkout, which took whatever lay in the tree: a
966 KB Windows COFF object once rode along. Now they hold exactly the files git tracks (the
``transwarp`` submodule included), and the build fails when one of them is a compiled binary
(PE/COFF, ELF, Mach-O, a static library), so a stray object never reaches a source release again.

    python scripts/source_archives.py --name ankerctl-v1.17.0 --out release
    python scripts/source_archives.py --check     # only list and check, write nothing
"""

from __future__ import annotations

import argparse
import io
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Leading bytes of compiled code. Source files, images, certificates and fonts never start so.
_BINARY_MAGIC = {
    b"MZ": "Windows PE executable or DLL",
    b"\x7fELF": "ELF binary or object",
    b"\xfe\xed\xfa\xce": "Mach-O binary",
    b"\xfe\xed\xfa\xcf": "Mach-O binary",
    b"\xce\xfa\xed\xfe": "Mach-O binary",
    b"\xcf\xfa\xed\xfe": "Mach-O binary",
    b"\xca\xfe\xba\xbe": "Mach-O universal binary",
    b"!<arch>\n": "static library (ar archive)",
    b"\x64\x86": "COFF object (x86-64)",
    b"\x4c\x01": "COFF object (x86)",
    b"\x64\xaa": "COFF object (arm64)",
}
_BINARY_SUFFIXES = {".obj", ".o", ".exe", ".dll", ".so", ".dylib", ".a", ".lib", ".pyd"}


def binary_kind(name: str, head: bytes) -> str | None:
    """What kind of compiled binary the file is (by suffix or leading bytes), or None."""
    suffix = Path(name).suffix.lower()
    if suffix in _BINARY_SUFFIXES:
        return f"compiled binary ({suffix})"
    for magic, kind in _BINARY_MAGIC.items():
        if head.startswith(magic):
            return kind
    return None


def tracked_files(root: Path = ROOT) -> list[str]:
    """Paths git tracks, submodules included, relative to ``root``; links and gitlinks excluded."""
    out = subprocess.run(
        ["git", "ls-files", "-z", "--recurse-submodules"],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout
    names = sorted({n.decode() for n in out.split(b"\0") if n})
    return [n for n in names if (root / n).is_file() and not (root / n).is_symlink()]


def check(root: Path, names: list[str]) -> list[str]:
    problems = []
    for name in names:
        with open(root / name, "rb") as fh:
            kind = binary_kind(name, fh.read(8))
        if kind:
            problems.append(f"{name}: {kind}")
    return problems


def write_archives(root: Path, names: list[str], base: str, out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    zip_path, tar_path = out / f"{base}.zip", out / f"{base}.tar.gz"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in names:
            zf.write(root / name, name)
    with tarfile.open(tar_path, "w:gz") as tf:
        for name in names:
            info = tf.gettarinfo(str(root / name), arcname=name)
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            with open(root / name, "rb") as fh:
                tf.addfile(info, io.BytesIO(fh.read()))
    return [zip_path, tar_path]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--name", help="archive base name, e.g. ankerctl-v1.17.0")
    parser.add_argument("--out", type=Path, default=ROOT / "release", help="output directory")
    parser.add_argument("--check", action="store_true", help="only check the tracked files")
    args = parser.parse_args(argv)
    if not args.check and not args.name:
        parser.error("--name is required unless --check is given")

    names = tracked_files()
    problems = check(ROOT, names)
    for problem in problems:
        print(f"::error::compiled binary in the source tree: {problem}")
    if problems:
        return 1
    print(f"{len(names)} tracked files, no compiled binaries")
    if not args.check:
        for path in write_archives(ROOT, names, args.name, args.out):
            print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
