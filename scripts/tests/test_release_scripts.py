"""Tests for the release scripts: scripts/check-release-tag.py and scripts/release-notes.py.

Run from the repository root:
  python3 -m unittest discover -s scripts/tests -v
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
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


class ReleaseNotesTest(unittest.TestCase):
    ALL = [
        "ClipCascade-Server-JRE_21.jar",
        "ClipCascade.apk",
        "ClipCascade.exe",
        "ClipCascade-macOS-arm64.zip",
        "ClipCascade_Linux.tar.xz",
        "SHA256SUMS",
    ]
    REPO = "ysalitrynskyi/ClipCascade"
    RUN = "https://github.com/ysalitrynskyi/ClipCascade/actions/runs/1"

    def setUp(self):
        self.tool = load("release-notes")

    def notes(self, files, message="", results=None):
        return self.tool.build_notes("v3.5.1-hardened.2", files, message, results or {}, self.REPO, self.RUN)

    def test_complete_release_has_no_missing_section(self):
        notes = self.notes(self.ALL)
        self.assertNotIn("Missing from this release", notes)
        self.assertNotIn("No Android APK is attached", notes)
        self.assertIn("docker pull ghcr.io/ysalitrynskyi/clipcascade:v3.5.1-hardened.2", notes)
        self.assertIn("gh attestation verify oci://ghcr.io/ysalitrynskyi/clipcascade:v3.5.1-hardened.2", notes)

    def test_missing_files_are_listed_with_the_job_result(self):
        files = ["ClipCascade-Server-JRE_21.jar", "ClipCascade-macOS-arm64.zip", "SHA256SUMS"]
        notes = self.notes(files, results={"android": "failure", "desktop": "failure",
                                           "desktop-source": "cancelled"})
        self.assertIn("**Missing from this release:**", notes)
        self.assertIn("- Android APK — the `android` job failed.", notes)
        self.assertIn("- Windows desktop app — the `desktop` job failed.", notes)
        self.assertIn("- Linux desktop source archive — the `desktop-source` job was cancelled.", notes)
        self.assertNotIn("macOS desktop app (Apple silicon) —", notes)
        self.assertIn(self.RUN, notes)

    def test_image_that_was_not_confirmed_is_listed_and_not_advertised(self):
        for result, why in (("failure", "the `image` job failed"),
                            ("skipped", "the `image` job did not run"),
                            ("cancelled", "the `image` job was cancelled")):
            with self.subTest(result=result):
                notes = self.notes(self.ALL, results={"image": result})
                self.assertIn("**Missing from this release:**", notes)
                self.assertIn(f"- Container image — {why}.", notes)
                self.assertNotIn("docker pull", notes)
                self.assertNotIn("gh attestation verify oci://", notes)
                self.assertIn("gh attestation verify <downloaded file>", notes)

    def test_confirmed_image_is_advertised(self):
        notes = self.notes(self.ALL, results={"image": "success"})
        self.assertNotIn("Missing from this release", notes)
        self.assertIn("docker pull ghcr.io/ysalitrynskyi/clipcascade:v3.5.1-hardened.2", notes)
        self.assertIn("gh attestation verify oci://ghcr.io/ysalitrynskyi/clipcascade:v3.5.1-hardened.2", notes)

    def test_apk_left_out_for_want_of_a_signing_key_is_explained_not_missing(self):
        files = [name for name in self.ALL if name != "ClipCascade.apk"]
        notes = self.notes(files, results={"android": "unsigned"})
        self.assertIn("**No Android APK is attached:**", notes)
        self.assertIn("https://github.com/ysalitrynskyi/ClipCascade/blob/main/docs/SIGNING.md", notes)
        self.assertNotIn("Missing from this release", notes)
        # Under the clients heading, not after the download instructions.
        self.assertLess(notes.index("### Clients"), notes.index("No Android APK is attached"))
        self.assertLess(notes.index("No Android APK is attached"), notes.index("### Verify the downloads"))

    def test_a_debug_signed_apk_does_not_count_as_the_apk(self):
        files = [name for name in self.ALL if name != "ClipCascade.apk"] + ["ClipCascade-debug.apk"]
        notes = self.notes(files, results={"android": "success"})
        self.assertIn("- Android APK — the `android` job produced no file.", notes)

    def test_tag_message_comes_first(self):
        notes = self.notes(self.ALL, message="ClipCascade 3.5.1, hardened.2\n\nWhat changed.")
        self.assertTrue(notes.startswith("ClipCascade 3.5.1, hardened.2\n\nWhat changed.\n\n"))

    def test_reads_an_annotated_tag_message_and_ignores_a_lightweight_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            git = ["git", "-C", tmp, "-c", "user.name=Test", "-c", "user.email=test@example.com"]
            subprocess.run(["git", "init", "-q", tmp], check=True)
            subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "commit message"], check=True)
            subprocess.run(git + ["tag", "-a", "v1.0.0", "-m", "Subject line\n\nBody line."], check=True)
            subprocess.run(git + ["tag", "v1.0.1"], check=True)
            self.assertEqual(self.tool.tag_message(Path(tmp), "v1.0.0"), "Subject line\n\nBody line.")
            self.assertEqual(self.tool.tag_message(Path(tmp), "v1.0.1"), "")

    def test_command_line_as_the_release_job_runs_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp, "dist")
            dist.mkdir()
            for name in ("ClipCascade-Server-JRE_21.jar", "SHA256SUMS"):
                Path(dist, name).write_bytes(b"x")
            output = Path(tmp, "notes.md")
            env = dict(os.environ, GITHUB_REPOSITORY="Owner/ClipCascade",
                       GITHUB_SERVER_URL="https://github.com", GITHUB_RUN_ID="42")
            result = run(
                "release-notes.py", "--tag", "v3.5.1-hardened.2", "--dist", str(dist),
                "--result", "server=success", "--result", "android=unsigned",
                "--result", "desktop=failure", "--result", "desktop-source=skipped",
                "--result", "image=success",
                "--output", str(output), env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            notes = output.read_text(encoding="utf-8")
            self.assertIn("- Windows desktop app — the `desktop` job failed.", notes)
            self.assertIn("- macOS desktop app (Apple silicon) — the `desktop` job failed.", notes)
            self.assertIn("- Linux desktop source archive — the `desktop-source` job did not run.", notes)
            self.assertIn("https://github.com/Owner/ClipCascade/actions/runs/42", notes)
            self.assertIn("docker pull ghcr.io/owner/clipcascade:v3.5.1-hardened.2", notes)
            self.assertIn("**No Android APK is attached:**", notes)
            self.assertIn("https://github.com/Owner/ClipCascade/blob/main/docs/SIGNING.md", notes)
            self.assertNotIn("- Android APK —", notes)


if __name__ == "__main__":
    unittest.main()
