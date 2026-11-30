# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- The live run's header-warning step now follows what the mark actually opens.
  It waits for the app's own explanation dialog, presses that dialog's `Open
  settings` button, and only then checks for the system battery request. The
  explanation is read from the app-only capture dump; the request is read from
  a full `uiautomator` dump, or from a system package taking the focus when the
  OEM's wording is not stable. Both dialogs are dismissed and the battery
  exemption is still saved and restored around the step.
- The live run's empty-log check under "all events" now clears the ring through
  the panel's own Clear before opening the dialog. Opening the panel can start
  the service, which logs its own "starting" lines, so the empty state was
  unreachable although the app was right. The check that All events shows what
  another proxy did is unchanged.
- The live run's saved-profile checks no longer fail when the app's service is
  stopped. `saved_lines()` only saw the `saved` block the service prints while
  it runs, so "New proxy is saved under its name", "ten proxies are saved" and
  "and it saves an eleventh proxy" read an empty dump even though the profiles
  were saved. The driver now reads the service dump first, then the non-secret
  `saved_index` in `state.txt`, then the list's `card_name` values, and a
  failure still names what it saw and what it wanted.
- The live run's "the daily proxy is untouched" check no longer fails while
  the host is online. The compare ignored nothing before, but the dump carries
  the proxy's live client count, its ↓/↑ byte counters and uptime stamps, and
  the laptop's own uplink is that proxy, so any traffic moved them. Those
  volatile values are normalized before the before/after comparison; a changed
  listener address or port, profile, action or saved configuration still fails.
- The live run's system battery request check reads the dialog with a full
  `uiautomator dump` instead of the app-only capture dump, which cannot see a
  system window. When an OEM's dialog wording is not stable, a system package
  taking the focus in `dumpsys window` is the evidence, and a tap that starts
  nothing still fails the check. The battery whitelist is still saved and
  restored around the step.

### Changed

- The live harness unlocks through `phone-unlock --json --serial SERIAL` from
  [MBanucu/phone-tools](https://github.com/MBanucu/phone-tools), not the laptop
  repository's root-only `bin/phone-unlock` via `sudo`. The PIN comes from
  `$PHONE_PIN`, `--pin-file` or `$PHONE_SECRETS`, never argv, and a host
  without the command skips the steps that need an unlocked screen.

## [0.17.0] - 2026-11-28

### Added

- The listener comes back by itself after an app update when `auto_start` is
  on: a non-exported `MY_PACKAGE_REPLACED` receiver makes the same decision as
  the boot receiver, so `adb install -r` no longer leaves the port shut until
  somebody opens the app. With `auto_start` off the update leaves it stopped,
  as a reboot does.

## [0.16.0] - 2026-11-28

### Added

- `build.sh --bundle` writes `build/phone-link-proxy.aab`, the Android App
  Bundle Google Play requires. It links the same sources and resources in
  proto format and packs them with bundletool; the bundle is signed with
  jarsigner because Play does not accept an apksigner signature on an AAB.
  The release workflow attaches it next to the APK.

### Changed

- The app targets Android 16 (API 36) and is compiled against it, which Google
  Play requires for a new app or an update since 2026-08-31. The only source
  change the newer platform needed was suppressing the API 36 deprecation of
  `AccessibilityNodeInfo.isChecked()` in the test-only capture service; its
  output is unchanged.

## [0.15.0] - 2026-11-28

### Changed

- CONNECT tunnels are carried by a fixed pool of two selector threads instead
  of one relay thread per connection; handshakes stay in a fixed 32-thread
  pool. 1000 idle tunnels use 35 `socks5-*` threads instead of 2001, and a live
  200-tunnel run on the phone used 2 relay + 32 handler threads. Throughput is
  unchanged within measurement noise (single-flow 205.6/119.7 vs
  263.3/105.1 Mbit/s, 4-flow 90.7/72.7 vs 88.2/66.7 Mbit/s on the same cellular
  link), 150 concurrent flows completed with identical bytes, and a mass stop
  with 200 tunnels open left no sockets behind. SOCKS replies, counters,
  `dumpsys`, thread names, the 10 s linger and the default ceiling are
  unchanged (phone-link-proxy#37).

## [0.14.0] - 2026-11-28

### Added

- The app speaks `contract_version 1` and describes its seven adb actions from
  one table (`Actions`). Dispatch, the `Help` action section, the `dumpsys`
  action list and the README's table are generated from that table, so an
  action or extra cannot drift between them; unknown actions still fail closed,
  and a missing or invalid required extra is named precisely. The laptop reads
  the version and says when the app is too old instead of timing out
  (phone-link#63).
- `state.txt` starts with `contract_version 1` and carries the non-secret
  saved-profile index (`saved_index_version 1`, a count and one line per saved
  proxy), so `phone-proxy-switch --list` shows the saved names and ports while
  the service is stopped instead of two empty lists. No password, token or
  document body is written (phone-link#88).

## [0.13.4] - 2026-11-27

### Added

- The listener implements SOCKS5 `UDP ASSOCIATE`, so QUIC and other UDP flows
  no longer fail with reply code 7. One association per control connection: a
  client-facing relay socket and a cellular-bound upstream socket, RFC 1928
  framing (`RSV RSV FRAG ATYP DST.ADDR DST.PORT DATA`), fragments and oversized
  datagrams dropped, a bounded queue, a 60 s idle timeout, and teardown on
  control close or listener stop. Upstream datagrams use the same cellular
  egress guard as CONNECT. `dumpsys` reports `udp UDP ASSOCIATE supported;
  BIND refused` (phone-link-proxy#40).
- The panel reports the DokeOS Auto Start Management gate on its own line,
  separate from the battery line and the red header mark. The vendor list is
  behind `com.freeme.freemanager.permission.ACCESS_INTERFACE` and cannot be
  read, so the line says unreadable and names the screen and the two drivers;
  it never says clear. When auto-start is on and no boot broadcast reached the
  app in the current boot, it says "likely blocked this boot" with the time the
  app noticed. `state.txt` carries the observation, not the conclusion:
  `oem_autostart unreadable`, and `last_boot no_broadcast <epoch>` only when
  no boot broadcast reached the app this boot with auto-start on. The "likely
  blocked" wording lives in the panel and `phone-doctor`; `stopped=true` alone
  is not used as evidence (#5).
- Saved proxies can leave and come back over adb, without a file on the phone
  and without a password on an `am` command line: `EXPORT` and `IMPORT` open a
  one-shot loopback socket, take one connection for at most 60 seconds, compare
  a one-time token in constant time, and only run while the screen is on and the
  keyguard is not locked.
  The body is the same `ProfileDocument` JSON the menu writes, validated whole
  (ports, names, credentials, 1 MiB / 256 entries) before an import writes
  anything. This is what lets `phone-proxy-install --replace-signer` keep the
  app's saved proxies (phone-link#66).

## [0.13.3] - 2026-11-27

### Added

- `README.md` and `AGENTS.md` link the cross-repo boundary page, giving the
  laptop side the reciprocal link it asked for (phone-link-proxy#53).

### Fixed

- The cellular egress is selected and guarded explicitly (`EgressPolicy`).
  With a validated Wi-Fi/AP default and cellular available, the proxy still
  picks the cellular link, and the JVM suite covers that hairpin without a
  phone. A resolved non-cellular egress is refused with one clear log line
  instead of opening a socket that would follow the default route back into the
  laptop. `dumpsys` prints `egress cellular network N on <iface>`
  (phone-link#45).
- `build.sh --release` requires the release key, the tag must equal
  `v$(cat version)`, and the release workflow pins the certificate fingerprint
  and depends on the flake checks (phone-link-proxy#19).

## [0.13.2] - 2026-11-26

### Fixed

- A finished connection is closed within a second (`SO_LINGER` 1 s) instead of
  possibly leaving an orphaned `FIN_WAIT1`/`LAST_ACK` socket behind. On the
  phone those orphans never expire on their own, and a new connection that
  reused the same 4-tuple was answered with a challenge ACK instead of a
  SYN-ACK, so it hung until the client's timeout: 5 of 300 bare connects to
  the listener, 5 of 5 of them reproducing on the same source port, while a
  fresh port connected in 0.1 s (phone-link#32).

## [0.13.1] - 2026-11-26

### Fixed

- A CONNECT whose cellular handshake is lost is retried once with a fresh socket
  after 4 s instead of waiting out 15 s; a refused connection is not retried. The
  cellular egress now shares one timeout budget across a host's addresses. This
  is the ~1–4% of new connections that made pages stall for 5 s (#42).

## [0.13.0] - 2026-11-26

### Added

- The listener's connection ceiling is configurable (`max_connections`, 16..1024,
  default 256) through the panel, the profile documents and adb. Two threads per
  live connection mean a higher ceiling costs memory, and the selector relay
  that removes that cost is #37.

## [0.12.3] - 2026-11-26

### Changed

- The connection ceiling is 256 instead of 128. A desktop browser alone held
  about a hundred keep-alive flows; Chrome plus a handful of tools reached the
  128 limit, so the next refusal hit ordinary desktop use. The thread cost stays
  two per live connection (514 threads at the ceiling), inside the phone's
  process limit (#37).

## [0.12.2] - 2026-11-26

### Fixed

- The SOCKS5 relay is reaped when one direction half-closes: the other gets a
  10 s linger before both sockets close, so a client FIN no longer pins a
  handler until the whole tunnel is restarted. The ceiling is 128 concurrent
  connections at two threads each (handler plus one relay thread) instead of 32
  at three, and a client over the ceiling is refused immediately rather than
  queued (#33).

## [0.12.1] - 2026-11-26

### Fixed

- `Egress` asks for a cellular network again after `onUnavailable`, after the
  network is lost and after it loses `NET_CAPABILITY_VALIDATED` or
  `NET_CAPABILITY_INTERNET`, with a bounded backoff (1 s, 2 s, 5 s, 10 s, then
  every 30 s) while the service runs. `describe()` says why there is no usable
  cellular egress — unavailable, lost or waiting — and a CONNECT that times out
  names cellular egress instead of failing silently until the service restarts.

## [0.12.0] - 2026-11-26

### Added

- An opt-in `wifi_lock` experiment for the access point that drops a phone
  with no uplink (#11): while a listener that needs Wi-Fi is bound, the service
  holds a `WifiLock` — `WIFI_MODE_FULL_LOW_LATENCY` on Android 14+,
  `WIFI_MODE_FULL_HIGH_PERF` before that — and releases it when the listener
  pauses, stops or the service goes away. It is off by default, is visible in
  `dumpsys` as `wifi_lock held|not held`, and is not a promised fix: Android 14
  only honours low latency with the screen on and the app in the foreground,
  and the lock costs battery. A listener started with `any_network` does not
  hold it.
- `docs/pre-unlock-autostart.md`: the four Android gates behind the DokeOS Auto
  Start Management list that keep an app from being started before the first
  unlock on this firmware, each with its symptom, the offending log line and
  the check that proves it. Also corrects the README,
  which claimed a `location` foreground service type was needed to read the
  SSID: that type cannot be started while locked, and the SSID reads without it.
- `fdroid/`: the metadata entry for F-Droid's build server, in the shape
  `fdroid rewritemeta` produces, lint-clean under `fdroid lint`, with a README
  that says why `debug.keystore` is scandeleted, why the commit is a full hash
  and why each release is a hand-added `Builds` block. Submitting it needs a
  GitLab account.

### Changed

- The Wi-Fi gate follows the network that actually matches the configured SSID.
  The service keeps a map of connected Wi-Fi networks from the connectivity
  callbacks instead of calling `getAllNetworks()` inside them, uses
  `FLAG_INCLUDE_LOCATION_INFO` on Android 12+, pauses when more than one
  network matches, and re-checks the gate immediately when the user unlocks.
- A release is published only when its tag names `version`, the flake checks
  pass, and (when `ANDROID_CERT_SHA256` is set) the APK carries the expected
  release certificate.

### Fixed

- Stopping a listener closes its accepted client sockets and relay pumps, not
  just the listening socket. Active tunnels end, and late callbacks cannot
  re-post a notification after the service is gone.
- The partial wake lock and the Wi-Fi lock are released in `onDestroy`, and the
  client count is synchronized so a stop cannot release a wake lock while a
  client is still connected.
- `Socks5Server` closes the socket when `bind()` fails, and the accept loop no
  longer has a null-server race. The relay pool is bounded at 32 concurrent
  connections.
- The tracked `debug.keystore` is gone; `build.sh` generates a per-checkout dev
  key under `build/` and preserves it across rebuilds.

## [0.11.1] - 2026-11-17

Nothing in the app behaves differently; the source says what it may be used
for, which is what F-Droid's inclusion asks for first.

### Added

- `LICENSE`: GPL-3.0-or-later, the licence's own text from gnu.org rather than
  a retyping, with a README section naming it and what a distributed fork has
  to do. The repository had no licence at all, so nobody could tell whether a
  copy was allowed.

## [0.11.0] - 2026-11-17

### Added

- A launcher icon of its own: an adaptive icon of a white rounded phone with an
  arrow leaving it, on the panel's purple, drawn inside the safe circle. Until
  now a launcher had nothing but the status-bar glyph, so the app sat in the
  drawer as a grey square with a bell in it. `ic_stat_proxy` is still what
  notifications and the tile use.
- Screenshots for the store listing: the list with a proxy running, the Listener
  page, the Service page and the Log page with a 44 MB download moving through
  it, taken on the test build with throwaway proxies, plus the 512 px
  `images/icon.png`. F-Droid and Play can now show what the app looks like.

## [0.10.0] - 2026-11-17

The first release of the app as its own repository, at the version it carried
in the laptop project's tree.

### Added

- `flake.nix` of its own: the `nix develop` shell with the Android SDK, the
  `proxy-apk` package, and three checks (`apk` compiles and signs, `unit` runs
  the Android-free logic on a plain JDK, `format` keeps the two nix files
  nixfmt-clean). Nothing here needs the laptop project to build.
- `fastlane/metadata/android/en-US/` — title, short and full description, and a
  per-versionCode changelog — so a store listing has its text in the tree the
  build comes from.
- The live harness moved in with the app: `tests/live/proxy-app.sh` and the
  tools it uses (`phone.sh` for the phone, `clock.sh` and `frames.sh` for the
  recording, `pictures.py` for a failed check's frames, `remux.sh` for the
  fast-start pass, `results.py` for the history), with their hermetic tests
  beside them. It builds and installs `build/phone-link-proxy-test.apk` itself,
  so a run leaves the proxy the phone lives on alone.
- The release workflow moved in: a `v*` tag builds the tagged tree with the
  repository's release key, reads the certificate back, refuses to publish a
  debug-signed APK, and attaches `phone-link-proxy-<version>.apk` and its
  `.sha256`.
- `default.nix` fails the build when `version` is not X.Y.Z and keeps `build/`
  out of the tree, as before.

### Changed

- The unlock is no longer this repository's to keep: the harness reads
  `PHONE_UNLOCK` (the laptop project's root-only `bin/phone-unlock`) and skips
  the steps that need an unlocked screen when it is not set, instead of
  assuming a path in another checkout.
- `version` is the one source of the app's version. The laptop project's flake
  used to compare it with its own; it no longer has one to compare.
