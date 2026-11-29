#!/usr/bin/env bash
# Hermetic tests for the capture app's raw-event record: EventLog's CSV row,
# the elapsed/uptime stamps, the capture join, the coalescing and the cap.
# Also guards that the flash and clock.csv, which only tied screenrecord to the
# UI clock, stay out of the service now that screenstream records every run.
# Plain JDK, no phone, no Android SDK and no network.
#
#   bash tests/capture.test.sh
#
# EventLog is Android-free on purpose, so the same test compiles under the
# Android build's `--release 11` as well as on the host JDK.
set -u

ROOT=$(cd "$(dirname "$0")/.." && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

JAVAC=${JAVAC:-javac}
JAVA=${JAVA:-java}
for tool in "$JAVAC" "$JAVA"; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    printf 'missing %s: run this in nix develop .#android, or install a JDK\n' "$tool" >&2
    exit 2
  fi
done

for source in \
  "$ROOT/capture/src/org/phonelink/capture/DumpService.java" \
  "$ROOT/capture/src/org/phonelink/capture/DumpReceiver.java" \
  "$ROOT/capture/AndroidManifest.xml"; do
  if grep -nE 'FLASH|FLASH_COLOUR|flash\(|setFlash|removeFlash|clock\.csv' \
      "$source"; then
    printf 'the removed flash/clock.csv code is back in %s\n' "$source" >&2
    printf '\n0 passed, 1 failed\n'
    exit 1
  fi
done

sources=(
  "$ROOT/capture/src/org/phonelink/capture/EventLog.java"
  "$ROOT/tests/java/org/phonelink/capture/EventLogTest.java"
)

if ! "$JAVAC" --release 11 -encoding UTF-8 -Xlint:all -Werror \
    -d "$TMP/classes" "${sources[@]}"; then
  printf '\n0 passed, 1 failed\n'
  exit 1
fi

"$JAVA" -cp "$TMP/classes" org.phonelink.capture.EventLogTest
