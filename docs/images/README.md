# Images

The pictures the README shows, where they came from and how to make them again.
House rules: [MBanucu/phone-link-proxy#141](https://github.com/MBanucu/phone-link-proxy/issues/141).

All three are frames from screenstream, not screenshots of the store listing.
They are the app the phone lives on (`org.phonelink.proxy`), so the listener is
the real daily uplink. The home Wi-Fi SSID is replaced with `redacted` in the
two pictures that show it; nothing else was painted.

| file | alt text | provenance |
|---|---|---|
| `proxy-list.png` | phone-link proxy's Proxies screen: one saved listener named PhoneLink, Running, in use on port 1081, with the SSID redacted | Blackview XPLORE 2, Android 15 (DokeOS 4.2), screenstream app 0.5.1, APK sha256 `93839572e162f6081d6440333793b26576bb2f513bf45bc338583fd4c3efddba`, 2026-11-30. Frame `51`, `ts 261685162896827 ns` of run `plx-all2-run` (`recording_from_ns 261669493677000`), captured with `capture start --source stream` and `screenstream-stream --frames-dir`; the screen was changing because the detail tabs were opened and closed. 720x1600, 55 KB. |
| `proxy-listener.png` | The PhoneLink listener page: port 1081, user proxy, a masked password, the SSID redacted, and "listening on 0.0.0.0:1081 · 56 clients" | Same phone and screenstream 0.5.1 APK, 2026-11-30. Frame `17`, `ts 261737088966907 ns` of run `plx-listener-run` (`recording_from_ns 261730942958000`); the Listener tab was selected while the stream was attached. 720x1600, 101 KB. |
| `proxy-log.png` | The Log page for the listener: 18.1 GB down and 10.8 GB up, a traffic graph, start/stop entries, and "listening on 0.0.0.0:1081 · 93 clients" | Same phone and APK, 2026-11-30. Frame `40`, `ts 261682081877365 ns` of run `plx-all2-run`; the Log tab was selected while the stream was attached. 720x1600, 114 KB. |

The log records service transitions and the traffic counters, not one row per
client. The picture shows what a real listener has carried (18.1 GB down, 10.8
GB up) and the live client count at the bottom (`93 clients`), which is the
closest the app's Log page comes to a connection list.

## Regenerating

```console
$ capture start --dir run --serial XPLO2EEA0001541 --source stream
capture: stream recording, events in run/events.jsonl
$ PORT=$(adb -s XPLO2EEA0001541 shell 'content call --uri content://io.github.mbanucu.screenstream.control --method status' \
    | sed -n 's/.*port=\([0-9]*\).*/\1/p' | head -1)
$ adb -s XPLO2EEA0001541 forward "tcp:$PORT" "tcp:$PORT"
$ screenstream-stream --port "$PORT" --seconds 18 --frames-dir out/frames
$ capture stop --dir run
```

The stream is VFR: a still screen sends nothing after the attach keyframe, so
change the tab (or reopen the detail) while the client is attached and take the
frame after the change. Open one proxy's detail for the Listener and Log
pictures; the Proxies list is the hero. Pick frames under 500 KB, keep the
alt text beside the image in the README, and record the run, frame number,
`ts_ns` and redaction here.
