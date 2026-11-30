# The twelve phone repositories

One unrooted phone, twelve maintained repositories around it, and no page that
says how they fit. This is that page: what each repository is the only
implementation of, where it runs, the one command that proves it today, and who
calls it. Paths and names only; each repository keeps its own install and usage
notes.

The recorder is `screenstream`, the host edge is `adb-harness`, the device-state
toolkit is `phone-tools`, and the boot/link pair is `blackview-autostart` and
`wireless-adb-keeper`. Everything else is either a surface the phone shows
(proxy, terminal, coding agents) or a way to look at the phone's filesystem and
shell.

| Repository | Role | Surface | Test entry point | Consumed by |
|---|---|---|---|---|
| [phone-link-proxy](https://github.com/MBanucu/phone-link-proxy) | The SOCKS5 proxy app the phone-link tunnel talks to: SSID gate, listener, `dumpsys` contract, no Gradle | Phone app (`org.phonelink.proxy`) | `nix flake check` (hermetic; the live harness needs the phone) | `phone-link`'s tunnel and `phone_proxy_install` |
| [screenstream](https://github.com/MBanucu/screenstream) | The recorder, and the only one: the phone's screen as raw RGBA frames on a local port, the library, and the host `capture` client | Phone app, Java library, Python client | `python3 -m unittest discover -s test -v` (hermetic); `emulator-e2e.yml` needs an emulator or phone | `adb-harness` `capture`, and every suite that records a run |
| [adb-harness](https://github.com/MBanucu/adb-harness) | The host edge: find the wireless-debugging port, keep adb attached, record a run, show the frame at a mark | Host CLI (Python + flake) | `python3 -m unittest discover -s tests -v` (hermetic); `emulator-e2e.yml` for the recorded path | the suites that record a run, and by hand |
| [phone-tools](https://github.com/MBanucu/phone-tools) | Device state as commands: unlock, prepare, `phone-state` JSON | Host CLI (flake, one version in `VERSION`) | `python -m unittest discover -s test -t . -v` | the daily workflow; other tools assume the state it reports |
| [wireless-adb-keeper](https://github.com/MBanucu/wireless-adb-keeper) | The link: wireless debugging stays enabled and `adbd` is pinned to 5555 | Phone app + Termux scripts | `bash tests/unit.sh` (hermetic); the device job needs Termux | everything in this table that connects over TCP |
| [blackview-autostart](https://github.com/MBanucu/blackview-autostart) | The DokeOS autostart allowlist, as an AAR and as an adb CLI over the vendor screen | Phone library + `cli/autostart-allow.sh` | `bash tests/run.sh` | `phone-link-proxy` and `wireless-adb-keeper` (AAR), and the boot path |
| [android-accessible-terminal](https://github.com/MBanucu/android-accessible-terminal) | The terminal `View` that publishes its grid as rows and its prompt as an editable node | Phone library (AAR) + sample | `bash terminal/test.sh` (JVM, no device) | terminal-like UI (epic #49); measured in `opencode-termux-setup` |
| [opencode-termux-setup](https://github.com/MBanucu/opencode-termux-setup) | opencode running natively in Termux, with the companion app and the installer | Phone app + Termux installer | `bash test/android-e2e.sh` (phone or emulator) | the user; it is the daily coding surface |
| [freebuff-native-termux](https://github.com/MBanucu/freebuff-native-termux) | The Freebuff CLI natively in Termux: glibc-runner, no proot, one `LD_PRELOAD` shim | Termux packages + companion app | `bash test/installer-test.sh` (hermetic); `emulator-e2e.yml` for the app | the user |
| [termux-adb-bridge](https://github.com/MBanucu/termux-adb-bridge) | Run a command inside Termux from the PC over plain adb (`./phone-cmd`) | Host CLI + phone-side contract | `bash tests/run.sh` | ad-hoc operator work; the `phone-cmd` transport |
| [phone-termux-mount](https://github.com/MBanucu/phone-termux-mount) | The phone's Termux home as a mounted directory, with the `adb forward` and `sshd` kept alive by systemd | NixOS module | `nix flake check` | the host, when a task wants the phone's files as files |
| [p2p-self-probe](https://github.com/MBanucu/p2p-self-probe) | The evidence app for "can a phone give itself a link over Wi-Fi Direct" | Throwaway phone app + `docs/` | `nix flake check` | nothing at runtime; its findings feed the `phone-link` AP and bootstrap decisions |

## How a run flows

A suite starts on the host: `phone-tools` says whether the phone is awake and
unlocked, `adb-harness` finds the wireless-debugging port and keeps adb attached,
then `screenstream` records the screen while the suite acts. The frame at each
mark is pulled afterwards, so a check can point at the pixels it caused. The
boot and link path sits under all of that: `blackview-autostart` lets the app
start after a reboot, and `wireless-adb-keeper` keeps the TCP transport at 5555
so the next run finds the phone without a cable.

The two cross-cutting documents are the contracts, not this page:

- the end-to-end contract a recorded run must satisfy: [`screenstream#102`](https://github.com/MBanucu/screenstream/issues/102);
- the README-picture rules every repository's `docs/images/` follows: [`phone-link-proxy#141`](https://github.com/MBanucu/phone-link-proxy/issues/141).

One repository sits above this table: [`MBanucu/phone-link`](https://github.com/MBanucu/phone-link)
is the laptop side — the tunnel, the access point, the NixOS module and the GTK
panel — and its [`docs/architecture.md`](https://github.com/MBanucu/phone-link/blob/main/docs/architecture.md)
is the map for that side. The ownership boundary between it and
`phone-link-proxy` is
[`docs/proxy-boundary.md`](https://github.com/MBanucu/phone-link/blob/main/docs/proxy-boundary.md).

## Keeping this page true

Every row's test entry point is a command that exists in the repository today.
When a command moves, fix the row in the same change that moves it; a row that
names planned tooling is a bug in this page.
