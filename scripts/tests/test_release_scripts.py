"""Tests for the release scripts: scripts/check-release-tag.py.

Run from the repository root:
  python3 -m unittest discover -s scripts/tests -v
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from _support import load, run


class ReleaseTagTest(unittest.TestCase):
    def setUp(self):
        self.tool = load("check-release-tag")
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def version_file(self, release) -> Path:
        path = self.dir / "version.json"
        path.write_text(json.dumps({"release": release, "android": "3.5.1"}))
        return path

    def test_accepts_release_tags(self):
        for tag in ("v3.5.1", "v3.5.1-hardened.2", "v10.0.12-hardened.30"):
            with self.subTest(tag=tag):
                self.assertEqual(self.tool.check(tag, None), [])

    def test_rejects_anything_else(self):
        for tag in (
            "3.5.1",
            "v3.5",
            "v3.5.1-hardened",
            "v3.5.1-hardened.x",
            "v3.5.1-rc.1",
            "v3.5.1-hardened.2 ",
            "v3.5.1\n",
            "v3.5.1-hardened.2\n::error::forged",
            "main",
            "refs/tags/v3.5.1",
            "v٣.5.1",  # Arabic-Indic digit three
            "",
        ):
            with self.subTest(tag=tag):
                errors = self.tool.check(tag, None)
                self.assertEqual(len(errors), 1)
                self.assertNotIn("\n", errors[0])

    def test_tag_must_match_version_json_release(self):
        path = self.version_file("3.5.1")
        self.assertEqual(self.tool.check("v3.5.1-hardened.2", path), [])
        self.assertEqual(self.tool.check("v3.5.1", path), [])
        mismatch = self.tool.check("v3.5.2-hardened.1", path)
        self.assertEqual(len(mismatch), 1)
        self.assertIn('"release": "3.5.1"', mismatch[0])

    def test_unreadable_version_file_fails(self):
        self.assertEqual(len(self.tool.check("v3.5.1", self.dir / "missing.json")), 1)
        broken = self.dir / "broken.json"
        broken.write_text("[]")
        self.assertEqual(len(self.tool.check("v3.5.1", broken)), 1)

    def test_command_line(self):
        path = self.version_file("3.5.1")
        self.assertEqual(run("check-release-tag.py", "v3.5.1-hardened.2", "--version-file", str(path)).returncode, 0)
        failed = run("check-release-tag.py", "v3.5.2", "--version-file", str(path))
        self.assertEqual(failed.returncode, 1)
        self.assertIn("Release tag check failed", failed.stderr)
        self.assertEqual(run("check-release-tag.py", "nope").returncode, 1)

    def test_option_like_tag_after_double_dash_is_a_tag(self):
        # The workflows pass the tag after "--", so a tag named like an option
        # is checked as a tag instead of being read as one (where -h exits 0).
        path = self.version_file("3.5.1")
        for tag in ("-h", "--help", "--version-file"):
            with self.subTest(tag=tag):
                self.assertEqual(run("check-release-tag.py", "--", tag).returncode, 1)
                self.assertEqual(
                    run("check-release-tag.py", "--version-file", str(path), "--", tag).returncode, 1
                )
        self.assertEqual(
            run("check-release-tag.py", "--version-file", str(path), "--", "v3.5.1-hardened.2").returncode, 0
        )


if __name__ == "__main__":
    unittest.main()
