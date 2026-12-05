#!/usr/bin/env python3
"""Check a release tag before anything is built or published under it.

A release tag is vMAJOR.MINOR.PATCH, optionally followed by -hardened.N.
With --version-file, its MAJOR.MINOR.PATCH must also equal "release" in that
version.json (the one at the tag), so v3.5.1-hardened.2 goes with
"release": "3.5.1". A mistyped or stale tag fails here instead of having
builds attached to it.

Usage:
  check-release-tag.py TAG
  check-release-tag.py TAG --version-file path/to/version.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# [0-9] rather than \d, which also matches non-ASCII digits. Used with
# fullmatch, so a trailing newline cannot slip through as it would with "$".
TAG = re.compile(r"v([0-9]+\.[0-9]+\.[0-9]+)(?:-hardened\.[0-9]+)?")


def base_version(tag: str) -> str | None:
    match = TAG.fullmatch(tag)
    return match.group(1) if match else None


def check(tag: str, version_file: Path | None) -> list[str]:
    base = base_version(tag)
    if base is None:
        # repr() keeps a hostile value on one line, so it cannot start a
        # workflow command of its own in the log.
        return [f"{tag!r} is not a release tag (vX.Y.Z or vX.Y.Z-hardened.N)"]
    if version_file is None:
        return []
    try:
        release = json.loads(version_file.read_text(encoding="utf-8")).get("release")
    except (OSError, ValueError, AttributeError) as error:
        return [f"cannot read the release version from {version_file}: {error}"]
    if release != base:
        return [
            f"tag {tag} is for version {base}, but {version_file} has "
            f'"release": {json.dumps(release)}; tag the commit that carries that version'
        ]
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tag")
    parser.add_argument("--version-file", type=Path)
    args = parser.parse_args(argv)
    errors = check(args.tag, args.version_file)
    if errors:
        for error in errors:
            print(f"Release tag check failed: {error}", file=sys.stderr)
        return 1
    if args.version_file is None:
        print(f"OK: {args.tag} is a release tag")
    else:
        print(f"OK: {args.tag} matches the release version in {args.version_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
