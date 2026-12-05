# Release signing and verification

## Verify a download

From `v3.5.1-hardened.2` on, every release is built by the release workflow from the commit the
tag names, and only after the full CI suite has passed on that commit. Each release carries:

- `SHA256SUMS`, one line per attached file;
- a signed build provenance attestation for every file listed in `SHA256SUMS`.

Every server image pushed to GHCR from then on has its own attestation, stored with the image.
An attestation shows that this repository's workflow built the file, and from which commit. It
says nothing about whether that code is free of bugs.

Check downloaded files with the [GitHub CLI](https://cli.github.com/):

```bash
sha256sum -c SHA256SUMS --ignore-missing   # macOS: shasum -a 256 -c SHA256SUMS --ignore-missing
gh attestation verify ClipCascade-Server-JRE_21.jar -R ysalitrynskyi/ClipCascade
```

Check the server image, then pin its digest:

```bash
gh attestation verify oci://ghcr.io/ysalitrynskyi/clipcascade:v3.5.1-hardened.2 -R ysalitrynskyi/ClipCascade
docker buildx imagetools inspect ghcr.io/ysalitrynskyi/clipcascade:v3.5.1-hardened.2   # prints the digest
```

A tag can be moved; a digest cannot. For production, set
`CLIPCASCADE_IMAGE=ghcr.io/ysalitrynskyi/clipcascade@sha256:<digest>` in `.env`.

## What CI checks before publishing

- **Server image:** both platform images are scanned with Trivy before anything is pushed. The
  scan covers the OS packages and the Java libraries inside the server jar. A HIGH or CRITICAL
  finding that has a fix stops the publish, unless `.trivyignore` lists it with a reason and an
  expiry date. After the push, the workflow checks that the pushed layers are the scanned ones.
- **Desktop dependencies:** the Linux, Windows and macOS requirement sets are checked with
  `pip-audit`; any finding fails CI unless `scripts/pip-audit-gate.py` lists it with a reason and
  a review date.
- **Mobile dependencies:** `npm audit` gates CI the same way (`scripts/npm-audit-gate.mjs`).
- **SBOM:** every CI run keeps a CycloneDX SBOM of the server jar as the `sbom-server` workflow
  artifact.

## Android

Releases attach `ClipCascade.apk`, a release build signed with this repository's own key. The
first is `v3.5.1-hardened.2`: its files were rebuilt from the tagged commit on 2026-12-05 to add
the APK, so the checksums of its other files changed that day. The signing certificate:

| | |
|---|---|
| Subject | `CN=ClipCascade, O=ysalitrynskyi/ClipCascade` |
| SHA-256 | `53:70:2B:B9:DE:E1:E4:F5:BE:44:49:97:F2:9D:B2:B6:31:64:70:A2:B2:08:72:EF:5D:FE:03:69:45:34:66:5D` |
| Valid until | 2054-04-22 |

Besides `SHA256SUMS` and the attestation above, check the APK's signature with `apksigner` from
the Android SDK build tools:

```bash
apksigner verify --print-certs ClipCascade.apk
```

It must name a single signer, with `Signer #1 certificate SHA-256 digest:
53702bb9dee1e4f5be444997f29db2b6316470a2b20872ef5dfe03694534665d` (the fingerprint above without
colons). Android installs an update only when it is signed with the same key as the installed
app, so an APK that anyone else signed cannot replace this one, and this one cannot replace a
build signed with another key: uninstall such a build first.

A fork without a release key of its own gets no APK from the release workflow, and the release
notes say why: the only other key is React Native's template debug key, which is public. Anyone
could sign an "update" with it that Android would install over an APK signed with that key,
keeping the app's data and stored secrets. The workflow still builds the APK, signed with the
debug key, as a check that it builds as a release build with its JavaScript bundled, and then
discards it.

`ClipCascade-debug.apk` from v3.5.1-hardened.1 was a debug build signed with that public key. It
carries no JavaScript and starts only next to a Metro development server; uninstall it. It was
removed from that release on 2026-12-05.

Local builds read the signing settings as Gradle properties, under the names
`android/app/build.gradle` uses. Put them in `~/.gradle/gradle.properties`, never in the
repository, then run `./gradlew assembleRelease` in `ClipCascade_Mobile/src/android`:

```properties
MYAPP_UPLOAD_STORE_FILE=/absolute/path/to/upload.keystore
MYAPP_UPLOAD_STORE_PASSWORD=...
MYAPP_UPLOAD_KEY_ALIAS=...
MYAPP_UPLOAD_KEY_PASSWORD=...
```

Without these properties the release APK is not signed. `./gradlew assembleRelease
-PsignReleaseWithDebugKey=true` signs it with the debug key instead, which is what the workflow
checks; use such an APK only for testing, never hand it to anyone.

In CI the release workflow reads the key from four secrets of the `release` environment
(**Settings → Environments → release**; the first release run creates the environment if it does
not exist yet). This repository has them; a fork adds its own:

| Secret | Value |
|--------|-------|
| `ANDROID_KEYSTORE_BASE64` | The keystore, base64-encoded: `base64 < upload.keystore` |
| `ANDROID_KEYSTORE_PASSWORD` | Store password |
| `ANDROID_KEY_ALIAS` | Key alias |
| `ANDROID_KEY_PASSWORD` | Key password |

The workflow writes the keystore to the runner's temporary directory, hands the passwords to
Gradle as `ORG_GRADLE_PROJECT_MYAPP_UPLOAD_*` environment variables (never on a command line),
and deletes the keystore when the job ends.

Protect the environment, so that a workflow changed on some other branch cannot read the
secrets. This repository's `release` environment accepts only tags matching `v*` and the branch
`main`, without required reviewers:

- **Deployment branches and tags:** allow only tags matching `v*`. A manual run is then accepted
  only when started with **Use workflow from** set to the tag; also allow `main` if you rebuild
  tags from `main`.
- **Required reviewers** (optional): the Android job then waits for your approval on every
  release run.

For the Play Store, enroll in Play App Signing and upload an AAB.

## Desktop

The release workflow does not sign the Windows `.exe` or the macOS app with a developer
certificate, so Windows SmartScreen and macOS Gatekeeper warn when you first open them. Check
`SHA256SUMS` and the attestation instead (see above). Linux ships as source.

To sign your own builds:

- **Windows:** sign the PyInstaller `.exe` with `signtool` and an Authenticode certificate (EV
  avoids most SmartScreen warnings), with a timestamp from a trusted TSA.
- **macOS:** sign with a Developer ID Application certificate, notarize with the Apple notary
  service, and staple the ticket to the `.app`.

## iOS

This fork ships no iOS build. To distribute one, sign it with an Apple Distribution certificate
and provisioning profile, and archive it with Xcode or `xcodebuild`.
