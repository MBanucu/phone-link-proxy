# Working in this repository

Notes for whoever — person or agent — is changing this checkout.

## Where things are

- `build.sh` — the whole build: `aapt2`, `javac`, `d8`, `zipalign`,
  `apksigner`, no Gradle and no dependencies. It writes four APKs into
  `build/`: the app, its test build (`org.phonelink.proxy.test`), the capture
  service the live harness reads the screen from, and the on-device
  instrumentation. `--bundle` also writes the Google Play AAB with
  `bundletool`, signed by `jarsigner`.
- `src/`, `res/`, `AndroidManifest.xml` — the app. `test/` is the Android-free
  unit test, `capture/` and `devicetest/` are test-only.
- `docs/architecture.md` — the app's layers, class table, lifecycle, state and
  the file to open for a task.
- `tests/proxy-app.test.sh` — hermetic, plain JDK, no phone.
- `tests/live/` — the harness on a real phone: `proxy-app.py` / `live/` holds
  the steps and their claims, `harness/` how to look at and drive the phone
  (adb, captures, gestures, the panel, the recording's clock and the estimate).
  Needs a phone, the SDK, and installs a package; never run by `nix flake check`.
- `fastlane/metadata/android/en-US/` — the store listing's text and
  per-versionCode changelogs.
- `version` — the one source of the version. Bump it, add
  `fastlane/metadata/android/en-US/changelogs/<code>.txt`, then tag.
- the laptop side, `MBanucu/phone-link` — the scripts, NixOS module and doctor
  that drive this app. The ownership split, version policy and change order are
  stated once, there:
  [`docs/proxy-boundary.md`](https://github.com/MBanucu/phone-link/blob/main/docs/proxy-boundary.md).

## Rules

- **Conventional Commits**, one change per commit: `feat(scope): …`,
  `fix(scope): …`, `test(live): …`, `docs: …`, `chore(release): …`.
- **No secrets in the repository.** A dev key is generated per checkout at
  `build/dev.keystore` (ignored) and is never what a release is signed with;
  `./build.sh --release` requires `PHONE_APP_KEYSTORE`, and the release
  workflow signs with the `ANDROID_*` secrets.
- **Unlock and prepare through phone-tools only.** The phone is unlocked and
  prepared through
  [MBanucu/phone-tools](https://github.com/MBanucu/phone-tools) (`phone-state`,
  `phone-prepare`, `phone-unlock`), never a second PIN/wake path. The live
  harness runs `phone-unlock --json --serial SERIAL`; the PIN comes from
  `$PHONE_PIN`, `--pin-file` or `$PHONE_SECRETS`, never argv, and never `sudo`.
- **Never rewrite a shell file a run is executing.** The Python driver imports
  its modules once, so editing a step cannot half-write a run in flight;
  `build.sh` is still read as it runs, so leave that alone mid-run.
- **The phone is not a fixture.** It is somebody's daily uplink: the test build
  exists so a run never replaces the proxy the phone lives on, and a run puts
  back the settings it changed (accessibility service, autofill, screen
  timeout).
- **A release is the agent's decision.** When a change needs a tag before a
  consumer can use it, do the whole release in the same piece of work: bump
  `version`, make sure CI is green, tag `vX.Y.Z`, let the workflow publish, and
  verify the published asset or coordinate resolves. Do not stop to ask.
  Green CI, one issue per PR, Conventional Commits and no secret in the
  artifact are the gates that remain.
- **A speed claim needs a measurement.** Say what was measured and by how much,
  or leave the number out.
- **Leave the tree green.** `nix flake check` before committing.
