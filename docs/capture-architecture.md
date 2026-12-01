# One capture service for pixels and UI: decision

**Decision:** keep two test-only services. `capture/` stays the accessibility
and input service — XML snapshots, gestures, `WAIT`/`SEQUENCE` — and
screenstream stays the pixel source on the #96 path. The event record lives in
`capture/` as `events.csv`
([#97](https://github.com/MBanucu/phone-link-proxy/issues/97)); add a UI socket
there only if a consumer needs the screen while a step runs. Do not
embed screenstream in the capture app and do not add a `screenstream-ui` module.

This records the answer to
[#98](https://github.com/MBanucu/phone-link-proxy/issues/98), in the context of
the recording evaluation
[#96](https://github.com/MBanucu/phone-link-proxy/issues/96) and the
screenstream UI epic
[MBanucu/screenstream#31](https://github.com/MBanucu/screenstream/issues/31).

## Why two services

The run needs two different things, and they are already split along the
permission boundary:

- **Pixels** come from screenstream: raw/fMP4 on 7100/7101, the compositor's
  frames, no accessibility grant.
- **Structure and input** come from `capture/`: the accessibility tree on
  demand and on change, taps/swipes/Back/Home, the `WAIT` result code and the
  `SEQUENCE` grammar (`scroll-top`, `scroll-to`, `tap-scroll`, `read`,
  `keyboard-off`, `expect`).

screenstream 0.3.0 ships an **opt-in** UI stream on 127.0.0.1:7102 and its own
gestures, but the shipped app still declares the service **disabled**: no
install, start, record or control call enables it. That is the contract in
[docs/ui-stream.md](https://github.com/MBanucu/screenstream/blob/main/docs/ui-stream.md).
Even with the service enabled, screenstream's UI side is not a drop-in for
`capture/`: its `ui_sequence` deliberately leaves out the scroll helpers and
`keyboard-off`, and its waits poll rather than block until the screen produces a
result, as `capture/`'s `WAIT` does. The snapshot/event stream does not replace
the app that owns input, and its gesture set is narrower.

| Option | What it buys | What it costs | Accessibility boundary |
|---|---|---|---|
| **(a) Two apps; UI/events in `capture/`** | No new package, port or build dependency. The XML and `SEQUENCE` contracts are unchanged. | The run still installs and removes two test APKs; `events.csv` is the event file ([#97](https://github.com/MBanucu/phone-link-proxy/issues/97)), and a socket exists only if asked for. | One grant, to `capture/`, test-only. screenstream stays pixels-only. |
| (b) `capture/` as the single e2e app, screenstream embedded | One install and one lifecycle for pixels + UI + input. | Vendoring or an AAR plus a build dependency and a pinned version; a test app carrying both MediaProjection and accessibility; a fork of the pixel path that must track screenstream. | One app, but both an accessibility and a projection grant on it. Still test-only, but broader than today. |
| (c) Optional `screenstream-ui` module beside the pixel app | A supported home for the UI stream, if one did not exist. | In 0.3.0 the UI service is already inside screenstream, so the module has no separate job. Enabling it adds a second accessibility service beside `capture/`; replacing `capture/` loses the scroll ops and `WAIT`/`SEQUENCE` behaviour. Two apps and a second port/lifecycle remain. | A second accessibility grant unless `capture/` is dropped, which it cannot be yet. |

Option (a) is the smallest change that keeps the existing contracts and the
narrowest grant. It does not remove the second install; the second install is
already the price of keeping pixels out of the accessibility app, and it is
paid only by a test run. Option (b) saves one install by adding a permanent
source dependency and MediaProjection to the app that already reads the screen.
Option (c) is the same split with an extra package, and 0.3.0 makes it
redundant.

## Cost and cleanup

A run builds and installs `phone-link-proxy-test.apk`, `capture.apk`,
`devicetest.apk` and the pinned screenstream 0.6.2 APK. screenstream
(implemented in
[#94](https://github.com/MBanucu/phone-link-proxy/issues/94) and
[#95](https://github.com/MBanucu/phone-link-proxy/issues/95)) adds the
`PROJECT_MEDIA` app-op and its restore. `capture/` keeps its current cleanup:
append its component to
`enabled_accessibility_services`, put both accessibility settings back, then
uninstall. No shipped proxy or screenstream app changes, and no accessibility
service is enabled outside that test install.

## The clock

The lifecycle that produces `screen.mp4`, `screen.frames.csv` and the run index
is the published `screenstream_client.run.Run` helper, pinned in
`tests/live/requirements.txt` and built by the flake for the hermetic checks.
This repo still owns the policy around it: which checks run, what a verdict is,
the capture app's event record, `clock.txt`, and the ffprobe/first-box checks
that make a recording usable. The helper's `run.json` records the source, the
version and `recording_from_ns` beside the MP4 and sidecar.

Both services stamp `SystemClock.elapsedRealtimeNanos()`, so a frame and a UI
record can be placed on one line:

- `capture/`: `index.csv` (`device_ns`) and `actions.csv` (`start_ns`,
  `end_ns`) are elapsed realtime; the harness's `input.csv` brackets the same
  clock with its two readings. The `events.csv` row (#97) also carries
  `event_time_ms` from `AccessibilityEvent.getEventTime()`, which is
  `uptimeMillis` and **excludes deep sleep**; record both and never treat their
  difference as a constant.
- screenstream: each frame's `Image.getTimestamp()` is elapsed realtime, and
  [#96](https://github.com/MBanucu/phone-link-proxy/issues/96) maps it with
  `recording_from_ns + pts * 1e9 / 90000` — no flash fit. Its UI snapshots use
  `device_ns` on the same clock; its events use the uptime clock as above.

screenstream is the pixel source; the capture files and their joins stay as
they are. The service no longer paints flash markers or writes `clock.csv`.

## What would change this

Revisit if screenstream's `ui_sequence` and snapshot/files contract reach parity
with `capture/` — the scroll helpers, `WAIT`'s result code and a
byte-compatible action/event record — and the harness can move by swapping a
port rather than rewriting steps. Then use screenstream alone and delete
`capture/`; that is not option (b) or (c), and it removes the second install
without an embedded fork. Revisit (b) only if the second install becomes a real
operational cost (for example, the capture app breaks on an Android update and
the fix is the pixel path) and screenstream offers a supported embedding
with a test build. A live UI socket in `capture/` stays the answer if a consumer
needs pixels and UI at the same instant, because the two files already answer
the post-run question.
