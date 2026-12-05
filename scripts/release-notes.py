#!/usr/bin/env python3
"""Write the GitHub release notes for a tag.

The notes start with the annotated tag's message, then say plainly which
expected files are missing (a platform job that failed must not make a
partial release look complete), then the standing text: where the image is,
which clients to use, and how to verify the files.

Usage:
  release-notes.py --tag TAG --dist DIR [--tag-repo DIR] [--result JOB=RESULT ...]
                   [--output notes.md]

--tag-repo is a checkout holding the tag (to read its message); --result
passes each build job's result (success, failure, cancelled, skipped) so the
missing-file lines can say what happened. android=unsigned means the APK
built but no release signing key was configured, so none is attached on
purpose; the notes say why instead of listing it as missing. The container
image comes from another workflow: --result image=RESULT says whether it was
found in the registry, and without it the image is assumed published.
GITHUB_REPOSITORY, GITHUB_SERVER_URL and GITHUB_RUN_ID, when set, name the
repository and link the workflow run.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import Path

# What every release should carry: label, file name patterns, building job.
EXPECTED = (
    ("Server jar", ("*.jar",), "server"),
    ("Android APK", ("ClipCascade.apk",), "android"),
    ("Windows desktop app", ("*.exe",), "desktop"),
    ("macOS desktop app (Apple silicon)", ("ClipCascade-macOS-*.zip",), "desktop"),
    ("Linux desktop source archive", ("*.tar.xz",), "desktop-source"),
)

# The android job's result when the APK built but no release signing key was
# configured: release.yml then attaches nothing (see unsigned_apk_note).
UNSIGNED = "unsigned"


def unsigned_apk_note(base: str) -> str:
    return (
        "**No Android APK is attached:** this repository has no release signing key yet. "
        "The only other key is React Native's template debug key, which is public, so anyone "
        "could sign an \"update\" with it that Android would install over the app, keeping its "
        "data. To use the Android app, build and sign it with your own key "
        f"([docs/SIGNING.md]({base}/blob/main/docs/SIGNING.md))."
    )


def tag_message(repo: Path, tag: str) -> str:
    """The annotated tag's message, or "" for a lightweight tag."""

    def ref_format(fmt: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), "for-each-ref", f"--format={fmt}", f"refs/tags/{tag}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    if ref_format("%(objecttype)").strip() != "tag":
        return ""
    subject = ref_format("%(contents:subject)").strip()
    body = ref_format("%(contents:body)").strip()
    return f"{subject}\n\n{body}".strip()


# The release job that waits for the image published by publish.yml.
IMAGE_JOB = "image"


def job_outcome(job: str, result: str, otherwise: str) -> str:
    if result in ("failure", "cancelled"):
        return f"the `{job}` job {'failed' if result == 'failure' else 'was cancelled'}"
    if result == "skipped":
        return f"the `{job}` job did not run"
    return f"the `{job}` job {otherwise}"


def image_published(results: dict[str, str]) -> bool:
    return results.get(IMAGE_JOB, "success") == "success"


def missing_assets(files: list[str], results: dict[str, str]) -> list[str]:
    lines = []
    for label, patterns, job in EXPECTED:
        if any(fnmatch(name, pattern) for name in files for pattern in patterns):
            continue
        if results.get(job) == UNSIGNED:
            continue
        why = job_outcome(job, results.get(job, ""), "produced no file")
        lines.append(f"- {label} — {why}.")
    if not image_published(results):
        why = job_outcome(IMAGE_JOB, results[IMAGE_JOB], "did not find it in the registry")
        lines.append(f"- Container image — {why}.")
    return lines


def build_notes(
    tag: str,
    files: list[str],
    message: str,
    results: dict[str, str],
    repository: str,
    run_url: str,
) -> str:
    image = f"ghcr.io/{repository.lower()}"
    base = f"https://github.com/{repository}"
    parts = []
    if message:
        parts.append(message)

    missing = missing_assets(files, results)
    if missing:
        see = f" See [the workflow run]({run_url}) for the failed jobs." if run_url else ""
        parts.append("**Missing from this release:**\n\n" + "\n".join(missing) + "\n\n" + see.strip())

    parts.append(
        f"Security-hardened ClipCascade. See the [README]({base}#what-is-different-from-upstream) "
        f"for what differs from upstream, and [HARDENING_NEXT_STEPS.md]({base}/blob/main/HARDENING_NEXT_STEPS.md) "
        "for what is deliberately still open."
    )
    published = image_published(results)
    if published:
        server = (
            "Prebuilt multi-arch image (`linux/amd64` and `linux/arm64`), no build step:\n\n"
            f"```\ndocker pull {image}:{tag}\n```\n\n"
        )
    else:
        server = (
            f"No container image for this tag was confirmed in the registry (see above), so "
            f"`{image}:{tag}` may not exist. Keep the image you run until it does.\n\n"
        )
    parts.append(
        "### Server\n\n"
        + server
        + "The jar below is for bare-metal installs. Migrating an existing deployment? Read "
        f"[docs/MIGRATE_EXISTING_DOCKER.md]({base}/blob/main/docs/MIGRATE_EXISTING_DOCKER.md) "
        "first: the volume needs a `chown` and the H2 password must match."
    )
    clients = (
        "### Clients\n\n"
        "**Use clients from this fork, not upstream.** Protocol v2 is enforced end to end and "
        "the fix that makes it work over the default transport is client-side, so an upstream "
        "client will not sync against a server from this fork."
    )
    if results.get("android") == UNSIGNED:
        clients += "\n\n" + unsigned_apk_note(base)
    parts.append(clients)
    verify_image = f"gh attestation verify oci://{image}:{tag} -R {repository}\n" if published else ""
    parts.append(
        "### Verify the downloads\n\n"
        "Every file is listed in `SHA256SUMS` and has a signed build provenance attestation "
        "from this repository's release workflow"
        + (", and so does the image" if published else "")
        + ":\n\n"
        "```\n"
        "sha256sum -c SHA256SUMS --ignore-missing\n"
        f"gh attestation verify <downloaded file> -R {repository}\n"
        + verify_image
        + "```"
    )
    return "\n\n".join(part.strip() for part in parts) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tag", required=True)
    parser.add_argument("--dist", required=True, type=Path)
    parser.add_argument("--tag-repo", type=Path)
    parser.add_argument("--result", action="append", default=[], metavar="JOB=RESULT")
    parser.add_argument("--output", type=Path, default=Path("notes.md"))
    args = parser.parse_args(argv)

    results = dict(item.split("=", 1) for item in args.result)
    files = sorted(path.name for path in args.dist.iterdir() if path.is_file())
    message = tag_message(args.tag_repo, args.tag) if args.tag_repo else ""
    repository = os.environ.get("GITHUB_REPOSITORY", "ysalitrynskyi/ClipCascade")
    run_url = ""
    if os.environ.get("GITHUB_RUN_ID"):
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        run_url = f"{server}/{repository}/actions/runs/{os.environ['GITHUB_RUN_ID']}"

    notes = build_notes(args.tag, files, message, results, repository, run_url)
    args.output.write_text(notes, encoding="utf-8")
    print(notes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
