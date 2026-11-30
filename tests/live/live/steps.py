"""Every live step, in the order a full run takes them, with its claims.

This is the Python half of ``tests/live/proxy-app.sh``. A step is a function
named after the step (``card toggle`` is :func:`step_card_toggle`) and the
``@step`` decorator declares the claims it can print. The names and the wording
are the shell's, because they are what ``PHONE_LIVE_ONLY`` matches and what a
history grep reads.

A claim is decided by :meth:`live.runner.Driver.expect`: a green one prints
``PASS`` and the claim, a red one prints ``FAIL`` and the expected and actual
values underneath. The phone is only ever touched through the driver's thin
methods, which delegate to :class:`harness.phone.Phone`; no step imports adb.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from harness import uiautomator

if TYPE_CHECKING:
    from .runner import Driver


@dataclass(frozen=True)
class Step:
    """One step: the name the log prints, its function and its claims."""

    name: str
    run: Callable[["Driver"], None]
    claims: tuple[str, ...]
    # A filtered run can leave the phone in a state this step does not set
    # itself. Each name here is a step whose state this one reads.
    needs: tuple[str, ...] = ()


STEPS: list[Step] = []


def step(name: str, *claims: str, needs: tuple[str, ...] = ()):
    """Register a step in definition order, with the claims it may print."""

    def register(function: Callable[["Driver"], None]) -> Callable[["Driver"], None]:
        STEPS.append(Step(name, function, tuple(claims), tuple(needs)))
        return function

    return register


def _profile_detail(names: list[str]) -> str:
    """The names a failed saved-profile check saw, for its ``actual`` line."""
    if not names:
        return "no saved profiles"
    return "saved profiles: " + ", ".join(f'"{name}"' for name in names)


def _app_dump_detail(xml: str) -> str:
    """The labels on an app dump, for a failure's ``actual`` line."""
    if not xml:
        return "no app dump came back"
    try:
        screen = uiautomator.Screen.parse(xml)
    except ET.ParseError:
        return "the app dump did not parse"
    labels: list[str] = []
    for node in screen:
        label = node.text or node.content_desc
        if label and label not in labels:
            labels.append(label)
    if not labels:
        return "the app dump had no labels"
    shown = ", ".join(f'"{label}"' for label in labels[:6])
    if len(labels) > 6:
        shown += f", and {len(labels) - 6} more"
    return shown


BATTERY_DIALOG_TITLE = "Exempt the proxy from battery optimization"
BATTERY_DIALOG_OPEN = "Open settings"
BATTERY_REQUEST = "Let the proxy restart by itself"


# --- unlock ---------------------------------------------------------------


@step(
    "unlock",
    "the phone is unlocked",
    "the capture service answers a request",
)
def step_unlock(d: "Driver") -> None:
    if d.unlock_phone():
        d.expect("the phone is unlocked", True, True)
    else:
        print(
            "SKIP unlocking: phone-unlock is missing from PATH or did not "
            "clear the keyguard; install phone-tools and set PHONE_PIN or "
            "PHONE_SECRETS"
        )
    # The recorder needs an unlocked screen, and the snapshots are only useful
    # once the app is on it.
    d.quiet_autofill()
    d.quiet_play_protect()
    # The fast path for every dump in the run, when the capture app is there.
    # It is installed and its service enabled here, so even the first step uses
    # it, and it does not depend on PHONE_LIVE_CAPTURE: that switch is about the
    # artifacts, this is about how the steps read the screen.
    if d.capture_start():
        d.expect("the capture service answers a request", True, True)
    else:
        print(
            f"SKIP the capture service ({d.env.get('PROXY_CAPTURE_APK', d.capture_apk)}); "
            "dumps stay on uiautomator, which is"
        )
        print("     about 2.5 s each instead of about 0.3 s.")
    d.start_capture()


# --- install --------------------------------------------------------------


@step(
    "install",
    "installs",
    "the on-device checks install",
)
def step_install(d: "Driver") -> None:
    # What the other instance looks like before this run touches the phone: its
    # dump is empty when it is not installed or not running, and the check at
    # the end of the run is skipped then.
    d.stable_before = d.dumpsys_service(d.stable_service)
    if d.install(d.apk, "-r", "-g"):
        d.expect("installs", True, True)
        # The build the phone now runs, for the run's settings: the APK is this
        # tree's, but the manifest's version is stamped into it at build time.
        d.app_version = d.package_version() or d.version_text()
    else:
        d.expect("installs", True, False)
        print(f"\n{d.passed} passed, {d.failed} failed")
        d.abort(1)
    if d.install(d.devicetest_apk, "-r"):
        d.expect("the on-device checks install", True, True)
    else:
        d.expect("the on-device checks install", True, False)
    # A run that was killed leaves its own harness-* profiles behind, and a pile
    # of them pushes the next run's cards off the screen. They belong to this
    # harness, so they go before anything looks at the list.
    leftovers = d.leftover_profiles()
    if leftovers:
        print(f"  clearing profiles left by an earlier run: {' '.join(leftovers)}")
        for name in leftovers:
            d.delete_profile_by_adb(name, pause=False)
            d.sleep(1)


# --- panel ----------------------------------------------------------------


@step(
    "panel",
    "the panel opens",
    "the panel opens on the list of proxies",
    "the list offers a new proxy",
)
def step_panel(d: "Driver") -> None:
    # Only a crash from this run should fail the step, and the buffer can still
    # hold one from before.
    d.logcat("-b", "crash", "-c")
    d.expect("the panel opens", True, d.panel_opens())
    if d.panel_home():
        d.expect("the panel opens on the list of proxies", True, True)
    else:
        d.expect("the panel opens on the list of proxies", True, False)
        d.panel_where()
    d.expect("the list offers a new proxy", True, d.ui_has("new_profile"))


# --- auto start -----------------------------------------------------------


@step(
    "auto start",
    "auto_start starts the service",
    "a card opens that proxy",
    "the open proxy shows auto_start on",
)
def step_auto_start(d: "Driver") -> None:
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ez", "auto_start", "true",
    )
    if d.wait_foreground():
        d.expect("auto_start starts the service", True, True)
    else:
        d.expect("auto_start starts the service", True, False)
        for line in d.dumpsys_services().splitlines()[:3]:
            print(line)
        for line in d.logcat("-d", "-s", "phone-link-proxy").splitlines()[-5:]:
            print(line)
    d.save_profile("harness-panel")
    d.open_panel()
    if d.panel_open("harness-panel"):
        d.expect("a card opens that proxy", True, True)
    else:
        d.expect("a card opens that proxy", True, False)
        d.panel_where()
    d.expect(
        "the open proxy shows auto_start on",
        True,
        d.panel_auto_start_checked(),
    )


# --- header warning -------------------------------------------------------


@step(
    "header warning",
    "the header warns while a reboot restart cannot work",
    "the mark explains the battery request",
    "Open settings asks the system for the exemption",
    "the mark goes away with the exemption",
    needs=("auto start",),
)
def step_header_warning(d: "Driver") -> None:
    # The mark only renders when the saved proxy has auto_start on; the
    # "auto start" step saves that state. A filtered run that skips it has no
    # mark to find, which is why this step declares the dependency.
    #
    # The mark in the header is the battery warning, so take the exemption away
    # and put it back exactly as it was found.
    exempt = d.battery_exempt()
    d.shell("cmd", "deviceidle", "whitelist", "-" + d.pkg)
    # renderBattery() runs on resume, so leave the panel and come back.
    d.home()
    d.open_panel()
    d.expect(
        "the header warns while a reboot restart cannot work",
        True,
        d.ui_has("warning"),
    )
    d.panel_tap("warning")
    # The mark opens the app's own explanation first. That dialog is in the
    # app-only capture dump, which is the fast look; the system request is
    # only asked for once its Open settings button is pressed.
    dialog = d.app_dialog_dump(
        BATTERY_DIALOG_TITLE, BATTERY_DIALOG_OPEN, 3000
    )
    d.expect(
        "the mark explains the battery request",
        True,
        bool(dialog),
        expected_detail=(
            f'the app dialog "{BATTERY_DIALOG_TITLE}" '
            f'or its "{BATTERY_DIALOG_OPEN}" button'
        ),
        actual_detail=_app_dump_detail(dialog or d.ui_dump_text()),
    )
    tapped = d.ui_tap_id("button1") if dialog else False
    # Open settings asks the system. The wording moves between releases
    # (Android 12: "Let the proxy restart by itself"; Android 16: "Let app
    # always run in background?"), so the full uiautomator dump is accepted in
    # two forms: the old request text, or a platform dialog owned by a package
    # other than the app's. #92's dump is the only look that can see either;
    # the app-only dump is never used for this claim. A dialog window often
    # has no `pkg/activity` in `mCurrentFocus`, so focus is the last resort.
    system_text = (
        d.system_window_has(BATTERY_REQUEST, 2000) if tapped else False
    )
    system_dialog = (
        d.system_dialog_package(2000) if tapped and not system_text else ""
    )
    opened = bool(system_text or system_dialog)
    if not opened and tapped:
        opened = d.system_window_opened(2000)
    if system_text:
        actual = "the full dump held the system request text"
    elif system_dialog:
        actual = f"a system dialog from {system_dialog} took the screen"
    elif opened:
        actual = "a system window took the focus"
    elif tapped:
        focus = d.system_window_package()
        actual = (
            f"no request text; system window focus: {focus}"
            if focus
            else "no request text and no system window took the focus"
        )
    elif dialog:
        actual = "the app dialog's Open settings button was not pressed"
    else:
        actual = "the app dialog was not there, so Open settings was not pressed"
    d.expect(
        "Open settings asks the system for the exemption",
        True,
        opened,
        expected_detail=(
            f'the request text "{BATTERY_REQUEST}" in a full uiautomator dump, '
            "a system dialog owned by another package, "
            "or a system package taking the focus"
        ),
        actual_detail=actual,
    )
    if dialog:
        # One Back closes the system request. A build that only opens Settings
        # can leave the app's dialog behind; close that too, then come back to
        # the list.
        d.back()
        d.settle()
        if d.app_dialog_dump(
            BATTERY_DIALOG_TITLE, BATTERY_DIALOG_OPEN, 0
        ):
            d.back()
            d.settle()
        d.panel_home()
    if exempt:
        d.shell("cmd", "deviceidle", "whitelist", "+" + d.pkg)
        d.home()
        d.settle()
        d.open_panel()
        d.expect(
            "the mark goes away with the exemption",
            False,
            d.ui_has("warning"),
        )
    else:
        print("SKIP the mark going away: the phone was not exempt before this run")


# --- panel state ----------------------------------------------------------


@step(
    "panel state",
    "the panel says what wireless debugging is doing",
)
def step_panel_state(d: "Driver") -> None:
    d.open_panel()
    d.panel_open("harness-panel")
    d.panel_tab("service")
    state = d.ui_text_seek("adb_state")
    d.prefix(
        "the panel says what wireless debugging is doing",
        state,
        (
            "Wireless debugging: on",
            "Wireless debugging: off",
            "Wireless debugging: this build cannot change it",
        ),
    )


# --- allowed network ------------------------------------------------------


@step(
    "allowed network",
    "service is foreground",
    "request through the tunnel",
    "the app's egress is cellular",
    "a wrong password is refused",
)
def step_allowed_network(d: "Driver") -> None:
    d.start_app("--es", "ssid", d.ssid, "--ez", "any_network", "false")
    d.expect("service is foreground", True, d.wait_foreground())
    d.tunnel_check("request through the tunnel")
    # The app's own line, not the phone's default route: the AP link is Wi-Fi,
    # so this is the hairpin's live check. It must name a cellular network.
    egress = d.egress_line()
    d.expect(
        "the app's egress is cellular",
        True,
        egress.startswith("cellular network "),
        note=f"({egress})" if egress.startswith("cellular network ") else "",
        expected_detail="an egress line starting with 'cellular network '",
        actual_detail=egress or "none in the dump",
    )
    d.expect(
        "a wrong password is refused",
        False,
        d.through(d.port, d.user_name, "wrong"),
    )


# --- anonymous from the panel --------------------------------------------


@step(
    "anonymous from the panel",
    "the anonymous checkbox is applied by Start",
    "unticking it asks for a password again",
    "and the credentials still work",
    "the panel controls are reachable",
)
def step_anonymous_from_the_panel(d: "Driver") -> None:
    # The open proxy is the one that starts: Start stores the form first, so the
    # anonymous box is applied to that saved configuration and not just to a
    # form. The one button is Start only while nothing runs, so stop first.
    d.stop_service()
    d.sleep(2)
    d.open_panel()
    if (
        d.panel_open("harness-panel")
        and d.panel_tab("listener")
        and d.panel_tap("anonymous")
        and d.panel_toggle()
    ):
        d.expect(
            "the anonymous checkbox is applied by Start",
            True,
            d.wait_anonymous("yes"),
        )
        # Put authentication back through the same controls: the running proxy
        # is stopped, the box is ticked again and it is started, so the tunnel
        # works with credentials again and nobody without them does.
        d.panel_toggle()
        d.panel_tab("listener")
        d.panel_tap("anonymous")
        d.panel_toggle()
        d.expect(
            "unticking it asks for a password again",
            True,
            d.wait_anonymous("no"),
        )
        d.tunnel_check("and the credentials still work")
    else:
        d.fail("the panel controls are reachable")


# --- unrelated SSID -------------------------------------------------------


@step(
    "unrelated SSID",
    "the port is closed",
    "the service keeps running while paused",
)
def step_unrelated_ssid(d: "Driver") -> None:
    d.start_app(
        "--es", "ssid", "not-" + d.ssid, "--ez", "any_network", "false"
    )
    d.sleep(2)
    d.expect("the port is closed", True, d.port_closed())
    d.expect("the service keeps running while paused", True, d.foreground())


# --- predicate bypass -----------------------------------------------------


@step("predicate bypass", "any_network serves requests")
def step_predicate_bypass(d: "Driver") -> None:
    d.start_app(
        "--es", "ssid", "not-" + d.ssid, "--ez", "any_network", "true"
    )
    d.sleep(2)
    d.tunnel_check("any_network serves requests")


# --- profiles over adb ----------------------------------------------------


@step(
    "profiles over adb",
    "SAVE_PROFILE keeps the running configuration",
    "dumpsys lists what is saved",
    "the panel lists a configuration saved over adb",
    "START --es profile brings a saved configuration back",
    "the saved auto-start comes back with the configuration",
    "the saved wireless-debugging switch comes back with it",
    "an unknown profile name starts nothing",
    "and says why",
    "DELETE_PROFILE removes a saved configuration",
)
def step_profiles_over_adb(d: "Driver") -> None:
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(d.port),
    )
    d.sleep(2)
    if d.save_profile("harness-one"):
        d.contains(
            "SAVE_PROFILE keeps the running configuration",
            'saved configuration "harness-one"',
            d.logcat("-d", "-s", "phone-link-proxy"),
        )
        d.contains(
            "dumpsys lists what is saved",
            '"harness-one" — port',
            d.dumpsys(),
        )
        d.open_panel()
        if d.panel_home() and d.card_named("harness-one"):
            d.expect(
                "the panel lists a configuration saved over adb", True, True
            )
        else:
            d.expect(
                "the panel lists a configuration saved over adb", True, False
            )
            d.panel_where()
        # Move the running configuration somewhere else, then start the saved
        # one by name: it has to come back exactly as it was saved.
        d.start_app(
            "--es", "ssid", d.ssid, "--ez", "any_network", "false",
            "--ei", "port", "19999",
        )
        d.sleep(2)
        d.start_profile_broadcast("harness-one")
        d.sleep(3)
        d.expect(
            "START --es profile brings a saved configuration back",
            True,
            d.through_proxy(),
        )
        # A configuration is the whole panel, so the two service switches come
        # back with it: turn them off, start the saved one by name, and read the
        # store's answer out of dumpsys.
        d.start_app(
            "--es", "ssid", d.ssid, "--ez", "any_network", "false",
            "--ez", "auto_start", "false", "--ez", "adb_wifi", "false",
        )
        d.sleep(2)
        d.start_profile_broadcast("harness-one")
        d.sleep(3)
        now = d.dumpsys()
        d.contains(
            "the saved auto-start comes back with the configuration",
            "auto-start  true",
            now,
        )
        d.contains(
            "the saved wireless-debugging switch comes back with it",
            "adb_wifi    true",
            now,
        )
        d.stop_service()
        d.sleep(2)
        d.start_profile_broadcast("harness-absent")
        d.sleep(2)
        d.expect(
            "an unknown profile name starts nothing", True, d.port_closed()
        )
        d.contains(
            "and says why",
            'no saved configuration called "harness-absent"',
            d.logcat("-d", "-s", "phone-link-proxy"),
        )
        # Leave the harness on the configuration the remaining steps expect.
        d.start_app(
            "--es", "ssid", d.ssid, "--ez", "any_network", "false",
            "--ei", "port", str(d.port),
        )
        d.sleep(2)
        d.delete_profile_by_adb("harness-one")
        d.sleep(2)
        # Only the saved lines: the dump also names the proxy that is in use.
        d.expect(
            "DELETE_PROFILE removes a saved configuration",
            False,
            '"harness-one"' in d.saved_lines(),
        )


# --- plain Save -----------------------------------------------------------


@step(
    "plain Save",
    "the card opens the proxy to save",
    "the port field takes a number",
    "Save writes the form to the open proxy",
    "the Service segment opens from the field the keyboard raised",
    "Save writes the switches too",
)
def step_plain_save(d: "Driver") -> None:
    # Save on the open proxy writes the whole form back to it — listener and the
    # service switches — without going through Save as….
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(d.port),
    )
    d.sleep(2)
    d.save_profile("harness-save")
    d.open_panel()
    if d.panel_open("harness-save"):
        d.expect("the card opens the proxy to save", True, True)
    else:
        d.expect("the card opens the proxy to save", True, False)
        d.panel_where()
    d.panel_tab("listener")
    d.panel_tap("port")
    # Typing here replaces the field in place rather than clearing it with a
    # dozen Backspaces and an `input text` of its own: the field already has the
    # focus, and a sequence takes it from there. Tapping the field raised the
    # keyboard, which covers the Save row, so the phone puts it away before
    # anything looks for that button — and only if one is really up.
    if not d.sequence("text 18099; wait-quiet 250; keyboard-off; wait-quiet 300"):
        d.fail("the port field takes a number")
        d.panel_where()
    d.panel_tap("save")
    d.settle()
    d.contains(
        "Save writes the form to the open proxy",
        re.compile(r"harness-save.*port 18099"),
        d.dumpsys(),
    )
    if d.panel_tab("service"):
        d.expect(
            "the Service segment opens from the field the keyboard raised",
            True,
            True,
        )
    else:
        d.expect(
            "the Service segment opens from the field the keyboard raised",
            True,
            False,
        )
        d.panel_where()
    d.panel_tap("auto_start")
    want = "on" if d.panel_checked("auto_start") == "yes" else "off"
    d.panel_tap("save_service")
    d.settle()
    d.contains(
        "Save writes the switches too",
        re.compile(rf"harness-save.*auto-start {want}"),
        d.dumpsys(),
        expected_detail=f"a line naming harness-save and auto-start {want}",
    )
    d.delete_profile_by_adb("harness-save")


# --- save as --------------------------------------------------------------


@step(
    "save as",
    "the card opens the proxy to copy",
    "the form takes another port to copy",
    "Save as asks for a name",
    "the proxy it was copied from is left alone",
    "the copy is saved under its new name",
    "and the copy is the proxy that opened",
    "Save as asks before taking a name that is in use",
    "and says which name it would replace",
    "Cancel leaves the name it would have replaced alone",
    "OK replaces the name with the form",
    "and opens the proxy it replaced",
    "the overwrite can be accepted",
)
def step_save_as(d: "Driver") -> None:
    # Save as… copies what the form holds under another name: the proxy it was
    # copied from keeps its settings, and the copy opens. A name that is already
    # taken asks first, because saving over it is a decision; Cancel leaves it.
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(d.port),
    )
    d.sleep(2)
    d.save_profile("harness-saveas")
    d.open_panel()
    if d.panel_open("harness-saveas"):
        d.expect("the card opens the proxy to copy", True, True)
    else:
        d.expect("the card opens the proxy to copy", True, False)
        d.panel_where()
    d.panel_tab("listener")
    d.panel_tap("port")
    if not d.sequence("text 18097; wait-quiet 250; keyboard-off; wait-quiet 300"):
        d.fail("the form takes another port to copy")
        d.panel_where()
    if d.menu_pick("Save as…") and d.sequence(
        "wait class=android.widget.EditText 2000; text harness-saveas-new; "
        "tap-id button1 3000; wait id=back 3000; wait-quiet 250"
    ):
        d.expect("Save as asks for a name", True, True)
    else:
        d.expect("Save as asks for a name", True, False)
        d.panel_where()
    saved_lines = d.saved_lines()
    d.contains(
        "the proxy it was copied from is left alone",
        f'"harness-saveas" — port {d.port}',
        saved_lines,
    )
    d.contains(
        "the copy is saved under its new name",
        '"harness-saveas-new" — port 18097',
        saved_lines,
    )
    d.expect(
        "and the copy is the proxy that opened",
        "harness-saveas-new",
        d.ui_text("header_title"),
    )
    # The same name again: it must ask before replacing what is there.
    if d.menu_pick("Save as…") and d.sequence(
        "wait class=android.widget.EditText 2000; text harness-saveas; "
        "tap-id button1 3000; wait id=alertTitle 3000; wait-quiet 250"
    ):
        d.expect(
            "Save as asks before taking a name that is in use", True, True
        )
    else:
        d.expect(
            "Save as asks before taking a name that is in use", True, False
        )
        d.panel_where()
    d.contains(
        "and says which name it would replace",
        "Overwrite harness-saveas",
        d.ui_text("alertTitle"),
    )
    d.ui_tap_id("button2")
    saved_lines = d.saved_lines()
    d.contains(
        "Cancel leaves the name it would have replaced alone",
        f'"harness-saveas" — port {d.port}',
        saved_lines,
    )
    # And once more with OK: the answer is yes, so the old settings go.
    if (
        d.menu_pick("Save as…")
        and d.sequence(
            "wait class=android.widget.EditText 2000; text harness-saveas; "
            "tap-id button1 3000; wait id=alertTitle 3000; wait-quiet 250"
        )
        and d.ui_tap_id("button1")
    ):
        d.settle()
        saved_lines = d.saved_lines()
        d.contains(
            "OK replaces the name with the form",
            '"harness-saveas" — port 18097',
            saved_lines,
        )
        d.expect(
            "and opens the proxy it replaced",
            "harness-saveas",
            d.ui_text("header_title"),
        )
    else:
        d.fail("the overwrite can be accepted")
        d.panel_where()
    d.delete_profile_by_adb("harness-saveas")
    d.delete_profile_by_adb("harness-saveas-new")


# --- card toggle ----------------------------------------------------------


@step(
    "card toggle",
    "the card starts that proxy",
    "and requests go through it",
    "a second press stops it",
    "the card button can be pressed again",
    "the card button can be pressed",
    "the list is reachable",
)
def step_card_toggle(d: "Driver") -> None:
    # The card starts and stops a proxy by itself. What the words on it say while
    # it does that is checked on the phone, inside the app (step 'the page from
    # the inside'); what only the laptop can see is the listener: up after the
    # press, serving this proxy's credentials, and gone after the second one.
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(d.port),
    )
    d.sleep(2)
    d.save_profile("harness-card")
    d.stop_service()
    d.sleep(2)
    d.open_panel()
    if d.panel_home():
        if d.card_toggle("harness-card"):
            d.sleep(2)
            d.expect("the card starts that proxy", True, d.foreground())
            d.tunnel_check("and requests go through it")
            if d.card_toggle("harness-card"):
                d.sleep(2)
                d.expect("a second press stops it", False, d.foreground())
            else:
                d.fail("the card button can be pressed again")
        else:
            d.fail("the card button can be pressed")
            d.panel_where()
    else:
        d.fail("the list is reachable")
    d.delete_profile_by_adb("harness-card")


# --- rename ---------------------------------------------------------------


@step(
    "rename",
    "the proxy to rename opens",
    "the menu renames a proxy",
    "and the old name is gone",
    "the page follows the new name",
    "the rename dialog can be answered",
    "the menu offers Rename",
    "RENAME_PROFILE renames from adb",
    "and the proxy in use keeps its place",
)
def step_rename(d: "Driver") -> None:
    # A name is a label on the settings, so renaming moves the settings, the
    # service switches and the mark of which proxy is in use under the new name.
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(d.port),
    )
    d.sleep(2)
    d.save_profile("harness-old")
    # Start it by name, so that proxy is the one the service reports as in use.
    d.start_profile_broadcast("harness-old")
    d.sleep(3)
    d.open_panel()
    if d.panel_open("harness-old"):
        d.expect("the proxy to rename opens", True, True)
    else:
        d.expect("the proxy to rename opens", True, False)
        d.panel_where()
    if d.menu_pick("Rename"):
        # The dialog opens on its name field, so the new name goes straight into
        # the focused field and the button follows it — one straight line, one
        # message. The dialog's buttons leaving the screen is what says it
        # closed: the page behind has edit fields of its own and would answer any
        # question about "no EditText on screen" wrongly.
        if d.sequence(
            "wait class=android.widget.EditText 2000; text harness-renamed; "
            "tap-id button1 3000; wait-gone id=button1 3000"
        ):
            if '"harness-renamed"' in d.saved_lines():
                d.expect("the menu renames a proxy", True, True)
            else:
                d.expect("the menu renames a proxy", True, False)
                d.panel_where()
            d.expect(
                "and the old name is gone",
                False,
                '"harness-old"' in d.saved_lines(),
            )
            d.expect(
                "the page follows the new name",
                "harness-renamed",
                d.ui_text("header_title"),
            )
        else:
            d.fail("the rename dialog can be answered")
            d.panel_where()
    else:
        d.fail("the menu offers Rename")
    # The service does the same from adb, for an agent with no screen.
    d.rename_profile_by_adb("harness-renamed", "harness-adb")
    d.expect(
        "RENAME_PROFILE renames from adb",
        True,
        d.watch_dump('"harness-adb"', 6000),
    )
    d.expect(
        "and the proxy in use keeps its place",
        True,
        d.watch_dump('profile *"harness-adb"', 3000),
    )
    d.delete_profile_by_adb("harness-adb")


# --- info marks -----------------------------------------------------------


@step(
    "info marks",
    "a proxy opens for its info marks",
    "the i next to a field explains that field",
    "the field carries an i",
    "the log page carries one too",
    "the log page carries an i",
    "About this app is in the menu and shows the contract",
    "the menu has About this app",
)
def step_info_marks(d: "Driver") -> None:
    # Every control carries its own i, and the app's own Info is behind the burger.
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(d.port),
    )
    d.sleep(2)
    d.save_profile("harness-info")
    d.open_panel()
    if d.panel_open("harness-info"):
        d.expect("a proxy opens for its info marks", True, True)
    else:
        d.expect("a proxy opens for its info marks", True, False)
        d.panel_where()
    if d.panel_tab("listener") and d.sequence(
        "tap-id info_port 5000; wait id=alertTitle 2000"
    ):
        d.contains(
            "the i next to a field explains that field",
            "Port",
            d.ui_text("alertTitle"),
        )
        if "Port" not in d.ui_text("alertTitle"):
            d.panel_where()
        d.back()
        d.settle()
    else:
        d.fail("the field carries an i")
    if d.panel_tab("log") and d.sequence(
        "tap-id info_log 5000; wait id=alertTitle 2000"
    ):
        d.expect("the log page carries one too", True, d.ui_has("alertTitle"))
        d.back()
        d.settle()
    else:
        d.fail("the log page carries an i")
    if d.menu_pick("About this app") and d.wait_for("RENAME_PROFILE", 2000):
        d.expect(
            "About this app is in the menu and shows the contract",
            True,
            d.ui_has_text("RENAME_PROFILE"),
        )
        d.back()
        d.settle()
    else:
        d.fail("the menu has About this app")
    d.delete_profile_by_adb("harness-info")


# --- all events -----------------------------------------------------------


@step(
    "all events",
    "an empty log says what it is",
    "a proxy opens on its own log",
    "a proxy log keeps to its own proxy",
    "All events shows what another proxy did",
)
def step_all_events(d: "Driver") -> None:
    # The app's ring holds everything this process has seen; a proxy's page shows
    # only its own. All events is the difference, and an empty ring says what it
    # is instead of opening on nothing.
    #
    # Opening the panel can start the service, so the ring already holds this
    # step's own starts by the time All events can be picked. The app's Clear
    # empties the whole ring (EventLog.clear), and the log page it sits on is
    # reachable without a product command: clear there, then open All events.
    d.shell("am", "force-stop", d.pkg)
    d.open_panel()
    if not (
        d.panel_open("harness-panel")
        and d.panel_tab("log")
        and d.panel_tap("log_clear")
    ):
        d.panel_where()
    if d.menu_pick("All events") and d.wait_for(
        "Nothing has happened yet in this session", 3000
    ):
        d.expect("an empty log says what it is", True, True)
    else:
        d.expect("an empty log says what it is", True, False)
        d.panel_where()
    d.back()
    d.settle()
    # Two proxies, one of them started on a port of its own: that start is an
    # event the other proxy's page must not show.
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(d.port),
    )
    d.sleep(2)
    d.save_profile("harness-events-a")
    d.save_profile("harness-events-b")
    d.start_profile_broadcast("harness-events-b", "--ei", "port", "18098")
    d.sleep(3)
    d.open_panel()
    if d.panel_open("harness-events-a"):
        d.expect("a proxy opens on its own log", True, True)
    else:
        d.expect("a proxy opens on its own log", True, False)
        d.panel_where()
    d.panel_tab("log")
    d.wait_for('id/traffic"', 3000)
    page_dump = d.ui_dump_text()
    d.expect(
        "a proxy log keeps to its own proxy",
        False,
        "18098" in page_dump,
    )
    if d.menu_pick("All events") and d.wait_for("18098", 3000):
        d.expect("All events shows what another proxy did", True, True)
    else:
        d.expect("All events shows what another proxy did", True, False)
        d.panel_where()
    d.back()
    d.settle()
    d.stop_service()
    d.delete_profile_by_adb("harness-events-a")
    d.delete_profile_by_adb("harness-events-b")


# --- new proxy ------------------------------------------------------------


@step(
    "new proxy",
    "New proxy is saved under its name",
    "and it opens for its settings",
    "the list has a New proxy button",
)
def step_new_proxy(d: "Driver") -> None:
    # The list's way in: name it, and the proxy that was created opens itself.
    d.panel_home()
    if d.panel_tap("new_profile") and d.sequence(
        "wait class=android.widget.EditText 2000; text harness-new; "
        "tap-id button1 3000; wait id=back 3000; wait-quiet 250"
    ):
        opened = d.ui_has("back")
        names = d.saved_profiles()
        # The page is open, so the list is one Back away when the service is
        # stopped and neither its dump nor the store index can answer.
        if "harness-new" not in names and d.panel_home():
            names = d.saved_profiles()
        if "harness-new" in names:
            d.expect("New proxy is saved under its name", True, True)
        else:
            d.expect(
                "New proxy is saved under its name",
                True,
                False,
                expected_detail='a saved profile named "harness-new"',
                actual_detail=_profile_detail(names),
            )
            d.panel_where()
        d.expect("and it opens for its settings", True, opened)
    else:
        d.fail("the list has a New proxy button")
        d.panel_where()
    d.delete_profile_by_adb("harness-new")


# --- ten proxies ----------------------------------------------------------


@step(
    "ten proxies",
    "the list is showing",
    "ten proxies are saved",
    "New proxy is still reachable under ten cards",
    "and it saves an eleventh proxy",
    "New proxy can be tapped",
    "the ten are gone again",
)
def step_ten_proxies(d: "Driver") -> None:
    # Ten saved proxies push the list past one screen. `New proxy` sits under it,
    # so it has to stay reachable by scrolling and still save an eleventh.
    for i in range(1, 11):
        d.shell(
            "am", "start-foreground-service", "-n", d.service,
            "-a", "org.phonelink.proxy.action.SAVE_PROFILE",
            "--es", "profile", f"harness-{i}",
        )
        d.sleep(1)
    d.open_panel()
    if d.panel_home():
        d.expect("the list is showing", True, True)
    else:
        d.expect("the list is showing", True, False)
        d.panel_where()
    names = d.saved_profiles()
    wanted = {f"harness-{i}" for i in range(1, 11)}
    missing = sorted(wanted - set(names))
    d.expect(
        "ten proxies are saved",
        True,
        not missing,
        expected_detail="harness-1 through harness-10 saved",
        actual_detail=(
            _profile_detail(names)
            if not missing
            else "missing " + ", ".join(missing) + "; " + _profile_detail(names)
        ),
    )
    # A dump holds only what is on screen, so the button is reached the way a
    # hand would reach it: the phone scrolls the list until it is there.
    if d.sequence("scroll-to id=new_profile 10000"):
        d.expect("New proxy is still reachable under ten cards", True, True)
        if d.ui_tap_id("new_profile") and d.sequence(
            "wait class=android.widget.EditText 2000; text harness-eleven; "
            "tap-id button1 3000; wait id=back 3000; wait-quiet 250"
        ):
            names = d.saved_profiles()
            if "harness-eleven" not in names and d.panel_home():
                names = d.saved_profiles()
            if "harness-eleven" in names:
                d.expect("and it saves an eleventh proxy", True, True)
            else:
                d.expect(
                    "and it saves an eleventh proxy",
                    True,
                    False,
                    expected_detail='a saved profile named "harness-eleven"',
                    actual_detail=_profile_detail(names),
                )
                d.panel_where()
        else:
            d.fail("New proxy can be tapped")
            d.panel_where()
    else:
        d.fail("New proxy is still reachable under ten cards")
        d.panel_where()
    # Leave the list as short as the next steps expect: the panel reads the store
    # on resume, so it is left and re-opened after the ten are gone.
    for suffix in [str(i) for i in range(1, 11)] + ["eleven"]:
        d.shell(
            "am", "start-foreground-service", "-n", d.service,
            "-a", "org.phonelink.proxy.action.DELETE_PROFILE",
            "--es", "profile", f"harness-{suffix}",
        )
        d.sleep(1)
    d.home()
    d.open_panel()
    names = d.saved_profiles()
    left = [
        name for name in names if re.fullmatch(r"harness-(?:\d+|eleven)", name)
    ]
    d.expect(
        "the ten are gone again",
        True,
        not left,
        actual_detail=(
            _profile_detail(left) if left else "no harness profiles left"
        ),
    )


# --- several at once ------------------------------------------------------


@step(
    "several at once",
    "two proxies serve at once",
    "each proxy keeps its own credentials",
    "dumpsys lists both, with their ports",
    "the list marks both of them running",
    "the list is showing",
    "a stop by name closes one port and leaves the other",
    "and the one left is the one that was not named",
    "stop stops them all",
)
def step_several_at_once(d: "Driver") -> None:
    # The list is a list of listeners: two saved proxies, on two ports, with
    # their own credentials, both serving at the same time.
    port2 = d.port + 1
    user2 = "phonelink-second"
    password2 = "phonelink-second-password"
    d.start_app("--es", "ssid", d.ssid, "--ez", "any_network", "false")
    d.wait_foreground()
    d.save_profile("harness-a")
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(port2),
        "--es", "user", user2, "--es", "password", password2,
    )
    d.wait_foreground()
    d.save_profile("harness-b")
    d.stop_service()
    d.sleep(2)
    d.start_profile_broadcast("harness-a")
    d.sleep(2)
    d.start_profile_broadcast("harness-b")
    d.sleep(3)
    failed_port = None
    if not d.through(d.port, d.user_name, d.password):
        failed_port = d.port
    if failed_port is None and not d.through(port2, user2, password2):
        failed_port = port2
    if failed_port is None:
        d.expect("two proxies serve at once", True, True)
    else:
        d.expect("two proxies serve at once", True, False)
        d.uplink_diag(failed_port)
        print(d.right_now())
    # Each one's own credentials, not the other's: the ports are not just both open.
    d.expect(
        "each proxy keeps its own credentials",
        False,
        d.through(d.port, user2, password2),
    )
    # dumpsys indents a service's own lines by four spaces, so the block is taken
    # out first and the lines are matched without an anchor on the left.
    now = d.right_now()
    running = d.count_running(now)
    listed = d.expect(
        "dumpsys lists both, with their ports",
        True,
        running == 2
        and f'"harness-a" · port {d.port} ' in now
        and f'"harness-b" · port {port2} ' in now,
        actual_detail=f"{running} listed",
    )
    if not listed:
        print(now)
    d.open_panel()
    if d.panel_home():
        a_state = d.card_state("harness-a")
        b_state = d.card_state("harness-b")
        d.expect(
            "the list marks both of them running",
            True,
            a_state == "Running" and b_state == "Running",
            actual_detail=f"{a_state}/{b_state}",
        )
        if not (a_state == "Running" and b_state == "Running"):
            d.panel_where()
    else:
        d.fail("the list is showing")
    # One by name, and the other is left alone.
    d.stop_profile_broadcast("harness-b")
    d.sleep(2)
    d.expect(
        "a stop by name closes one port and leaves the other",
        True,
        d.closed(port2) and d.through(d.port, d.user_name, d.password),
    )
    now = d.right_now()
    remaining = d.count_running(now)
    d.expect(
        "and the one left is the one that was not named",
        True,
        remaining == 1 and d.running_contains(now, "harness-a"),
        actual_detail=f"{remaining} listed",
    )
    d.stop_service()
    d.sleep(2)
    d.expect(
        "stop stops them all",
        True,
        d.closed(d.port) and d.closed(port2) and not d.foreground(),
    )
    d.delete_profile_by_adb("harness-a")
    d.delete_profile_by_adb("harness-b")


# --- deleting a proxy while it runs --------------------------------------


@step(
    "deleting a proxy while it runs",
    "both serve before one of them is deleted",
    "deleting a running proxy over adb closes its port and leaves the other",
    "and the service reports only the one that is left",
    "the menu's Delete stops the proxy it deletes",
    "and the store no longer has it",
    "the menu offers Delete",
    "the running proxy to delete opens",
)
def step_deleting_a_proxy_while_it_runs(d: "Driver") -> None:
    # A saved proxy is its listener's name, so deleting it has to take the
    # listener with it: a port the list cannot show is a port the panel cannot
    # stop. Both ways of deleting one — over adb and from the menu — have to end
    # the same.
    port5 = d.port + 4
    port6 = d.port + 5
    user2 = "phonelink-second"
    password2 = "phonelink-second-password"
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(port5),
    )
    d.sleep(2)
    d.save_profile("gone-a")
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(port6),
        "--es", "user", user2, "--es", "password", password2,
    )
    d.sleep(2)
    d.save_profile("gone-b")
    d.start_profile_broadcast("gone-a")
    d.sleep(2)
    d.start_profile_broadcast("gone-b")
    d.sleep(3)
    d.expect(
        "both serve before one of them is deleted",
        True,
        d.through(port5, d.user_name, d.password)
        and d.through(port6, user2, password2),
    )
    d.delete_profile_by_adb("gone-a")
    d.expect(
        "deleting a running proxy over adb closes its port and leaves the other",
        True,
        d.closed(port5) and d.through(port6, user2, password2),
    )
    now = d.right_now()
    kept = d.expect(
        "and the service reports only the one that is left",
        True,
        d.count_running(now) == 1 and d.running_contains(now, "gone-b"),
    )
    if not kept:
        print(now)
    # The menu's Delete, on the other running one: the panel stops it and goes
    # back to the list, where its card is gone.
    d.open_panel()
    if d.panel_open("gone-b"):
        if d.menu_pick("Delete") and d.sequence(
            "wait id=button1 2000; tap-id button1 3000; wait id=new_profile 3000"
        ):
            d.sleep(2)
            d.expect(
                "the menu's Delete stops the proxy it deletes",
                True,
                d.closed(port6) and not d.foreground(),
            )
            d.expect(
                "and the store no longer has it",
                False,
                '"gone-b"' in d.saved_lines(),
            )
        else:
            d.fail("the menu offers Delete")
            d.panel_where()
    else:
        d.fail("the running proxy to delete opens")
        d.panel_where()


# --- the page from the inside --------------------------------------------


@step("the page from the inside")
def step_the_page_from_the_inside(d: "Driver") -> None:
    # The same claims about the page and the cards, decided where the views are.
    # An instrumentation starts the app's process again, so this runs with
    # nothing listening and starts what it needs from the page itself; the port
    # stays the laptop's business, and the step before this one is where it is
    # proven.
    port3 = d.port + 2
    port4 = d.port + 3
    user2 = "phonelink-second"
    password2 = "phonelink-second-password"
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(port3),
        "--es", "user", d.user_name, "--es", "password", d.password,
    )
    d.wait_foreground()
    d.save_profile("inside-a")
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(port4),
        "--es", "user", user2, "--es", "password", password2,
    )
    d.wait_foreground()
    d.save_profile("inside-b")
    d.stop_service()
    d.sleep(2)
    d.device_checks("inside-a", "inside-b")
    d.delete_profile_by_adb("inside-a")
    d.delete_profile_by_adb("inside-b")


# --- proxy log ------------------------------------------------------------


@step(
    "proxy log",
    "the listener still serves",
    "the proxy with its log is reachable",
    "the proxy page shows the traffic line",
    "the counters moved bytes",
    "the page shows what happened to this proxy",
    "and the state changes with their port",
    "Clear empties the log",
)
def step_proxy_log(d: "Driver") -> None:
    # Start the saved proxy by name so its events carry its name, and move some
    # bytes through it: the page shows this run's counters and this proxy's log.
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(d.port),
    )
    d.sleep(2)
    d.save_profile("harness-panel")
    d.start_profile_broadcast("harness-panel")
    d.sleep(3)
    d.expect("the listener still serves", True, d.through_proxy())
    d.open_panel()
    if d.panel_open("harness-panel"):
        d.expect("the proxy with its log is reachable", True, True)
    else:
        d.expect("the proxy with its log is reachable", True, False)
        d.panel_where()
    # The counters and the log share the Log segment now, so nothing has to be
    # scrolled: a node below the fold would not be in a dump at all.
    d.panel_tab("log")
    d.wait_for('id/traffic"', 3000)
    traffic = d.ui_dump_text()
    if 'id/traffic"' in traffic:
        d.expect("the proxy page shows the traffic line", True, True)
        d.expect(
            "the counters moved bytes",
            False,
            "No traffic in this run yet" in traffic,
            actual_detail=(
                d.traffic_line()
                if "No traffic in this run yet" in traffic
                else ""
            ),
        )
    else:
        d.fail("the proxy page shows the traffic line")
        d.fail("the counters moved bytes")
        d.panel_where()
    d.contains(
        "the page shows what happened to this proxy",
        "saved configuration",
        traffic,
    )
    d.contains(
        "and the state changes with their port",
        f"listening on 0.0.0.0:{d.port}",
        traffic,
    )
    d.panel_tap("log_clear")
    # Clearing is a redraw like any other: the screen is watched until it stops
    # saying what it said, rather than asked again and again.
    d.expect(
        "Clear empties the log",
        True,
        d.wait_gone("saved configuration", 3000),
    )
    d.delete_profile_by_adb("harness-panel")


# --- stop -----------------------------------------------------------------


@step("stop", "stop leaves no service", "the port is closed after stop")
def step_stop(d: "Driver") -> None:
    d.stop_service()
    d.sleep(2)
    d.expect("stop leaves no service", False, d.foreground())
    d.expect("the port is closed after stop", True, d.port_closed())


# --- tile -----------------------------------------------------------------


@step(
    "tile",
    "the tile settings go back to their narrow default",
    "the tile has no cycle until one is asked for",
    "the tile starts the service",
    "the tile start serves requests",
    "with nothing on it, the tile says so",
    "the tile stops the service",
    "the tile stop closes the port",
    "a proxy says it belongs on the tile",
    "dumpsys names both of them on the tile",
    "one click starts both proxies on the tile",
    "and the next click stops them both",
    "a proxy that is not on the tile is left as it is",
    "and stopping the tile leaves it alone",
    "the menu offers the tile's own page",
    "the menu offers the tile's page",
    "the page has a start side and a stop side",
    "a radio stores what a click stops",
    "the stop side can be chosen",
    "a cycle asks for every saved proxy between the two ends",
    "the first press is the tile's own set",
    "the second press adds the set the cycle names and starts only what is missing",
    "the third press is the stop side",
    "unticking the cycle leaves the tile with two states again",
)
def step_tile(d: "Driver") -> None:
    d.unlock_phone()
    if d.keyguard_showing():
        print("SKIP the tile: the shade ignores clicks while the phone is locked")
        return
    # Every question here is answered by the service's own view of the store,
    # and the step before this one left the service stopped: a start first.
    d.start_app("--es", "ssid", d.ssid, "--ez", "any_network", "false")
    d.sleep(2)

    # An earlier run may have left the tile's own settings changed, so they go
    # back to the narrow default before anything is asked: this step decides
    # what the tile is.
    d.shell("cmd", "statusbar", "collapse")
    d.sleep(1)
    d.open_panel()
    if d.menu_pick("The tile"):
        d.sequence("tap-id start_tile 3000; tap-id stop_tile 3000; tap-id button1 3000")
    d.sleep(1)
    d.expect(
        "the tile settings go back to their narrow default",
        True,
        "tile_start  tile" in d.dumpsys() and "tile_stop   tile" in d.dumpsys(),
    )

    # The cycle is empty until one is asked for, and a run that died before its
    # untick would leave it on: the store says which box is ticked, so each
    # visit clears one. Nothing to clear is the common case and costs no visit.
    for _ in range(3):
        cycle = d.first_match(r"^ *tile_cycle  *(.*)$")
        if "tile" in cycle.split(","):
            box = "cycle_tile"
        elif "in_use" in cycle.split(","):
            box = "cycle_in_use"
        elif "all" in cycle.split(","):
            box = "cycle_all"
        else:
            break
        if d.open_panel() and d.menu_pick("The tile") and d.panel_tap(box):
            pass
        d.back()
        d.settle()
    d.contains(
        "the tile has no cycle until one is asked for",
        "tile_cycle  none",
        d.dumpsys(),
    )

    # Nothing is on the tile, so it is the switch it always was: a click starts
    # the configuration the last start stored, and the next one stops
    # everything.
    d.stop_service()
    d.sleep(2)
    d.shell("cmd", "statusbar", "add-tile", f"{d.pkg}/{d.class_name}.ProxyTile")
    d.tile_click()
    d.expect("the tile starts the service", True, d.wait_foreground())
    d.expect("the tile start serves requests", True, d.through_proxy())
    d.expect(
        "with nothing on it, the tile says so",
        True,
        d.regex(r"tile  *nothing bound", d.dumpsys()),
    )
    d.tile_click()
    d.sleep(3)
    d.expect("the tile stops the service", False, d.foreground())
    d.expect("the tile stop closes the port", True, d.port_closed())

    # Two proxies on the tile: one click starts both, the next stops both, and a
    # proxy that is not on the tile keeps doing what it was doing.
    port_t1 = d.port + 1
    port_t2 = d.port + 2
    port_t3 = d.port + 3
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(port_t1),
    )
    d.sleep(2)
    d.save_profile("harness-tile-a")
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(port_t2),
    )
    d.sleep(2)
    d.save_profile("harness-tile-b")
    # The two proxies go on the tile from the tile's own page, which is where
    # the start and stop sides live too: one visit, one place, and the store is
    # what decides whether a question about the binding passed.
    d.shell("cmd", "statusbar", "collapse")
    d.sleep(1)
    bound_ok = False
    if (
        d.open_panel()
        and d.menu_pick("The tile")
        and d.sequence(
            'tap-scroll "text=harness-tile-a" 4000; '
            'tap-scroll "text=harness-tile-b" 4000; tap-id button1 3000'
        )
    ):
        d.sleep(1)
        if d.regex(r"tile  .*harness-tile-a.*harness-tile-b", d.dumpsys()):
            bound_ok = True
    if bound_ok:
        d.expect("a proxy says it belongs on the tile", True, True)
    else:
        d.expect("a proxy says it belongs on the tile", True, False)
        d.panel_where()
    on_tile = d.first_match(r"^ *tile  *(.*)$")
    d.expect(
        "dumpsys names both of them on the tile",
        True,
        "harness-tile-a" in on_tile
        and "harness-tile-b" in on_tile
        and on_tile.index("harness-tile-a") < on_tile.index("harness-tile-b"),
        actual_detail=on_tile,
    )
    d.stop_service()
    d.sleep(2)
    d.tile_click()
    d.sleep(3)
    d.expect(
        "one click starts both proxies on the tile",
        True,
        d.through(port_t1, d.user_name, d.password)
        and d.through(port_t2, d.user_name, d.password),
    )
    d.tile_click()
    d.sleep(3)
    d.expect(
        "and the next click stops them both",
        True,
        d.closed(port_t1) and d.closed(port_t2) and not d.foreground(),
    )

    # A third proxy that is not on the tile: the tile starts and stops its own
    # and leaves this one where it is.
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(port_t3),
    )
    d.sleep(2)
    d.save_profile("harness-tile-c")
    d.start_profile_broadcast("harness-tile-c")
    d.sleep(3)
    d.tile_click()
    d.sleep(3)
    d.expect(
        "a proxy that is not on the tile is left as it is",
        True,
        d.through(port_t1, d.user_name, d.password)
        and d.through(port_t3, d.user_name, d.password),
    )
    d.tile_click()
    d.sleep(3)
    d.expect(
        "and stopping the tile leaves it alone",
        True,
        d.closed(port_t1)
        and d.closed(port_t2)
        and d.through(port_t3, d.user_name, d.password),
    )

    # The tile's page is in the menu, not behind a long press: Android's long
    # press is App info, which is where a user looks for the app itself. What
    # the radios store is read out of the service's own view of the store, so a
    # start goes first — the last click left everything stopped.
    d.start_app("--es", "ssid", d.ssid, "--ez", "any_network", "false")
    d.sleep(2)
    # The shade is still down from the clicks, so it goes before the panel can
    # be touched.
    d.shell("cmd", "statusbar", "collapse")
    d.sleep(1)
    d.open_panel()
    if d.menu_pick("The tile") and d.wait_for(
        "A click while the tile is off starts", 2000
    ):
        d.expect("the menu offers the tile's own page", True, True)
        d.expect(
            "the page has a start side and a stop side",
            True,
            d.ui_has("start_all") and d.ui_has("stop_all"),
        )
        if d.panel_tap("stop_all"):
            # The radios store as they are tapped, so the service's own view of
            # the tile says what the next click will stop.
            d.sleep(1)
            stop_scope = d.first_match(r"^ *tile_stop  *(.*)$")
            d.expect(
                "a radio stores what a click stops",
                "all",
                stop_scope,
            )
        else:
            d.fail("the stop side can be chosen")
        d.panel_tap("cycle_all")
        d.sleep(1)
        d.contains(
            "a cycle asks for every saved proxy between the two ends",
            "tile_cycle  all",
            d.dumpsys(),
        )
        d.back()
        d.settle()
    else:
        d.fail("the menu offers the tile's page")
        d.panel_where()

    # Three presses now: the tile's own set, then the set the cycle adds, then
    # the stop side. The third proxy is saved but not on the tile, so the second
    # press is the only one that starts it — and the first must not, or the
    # press before it already meant everything.
    d.stop_service()
    d.sleep(2)
    d.tile_click()
    d.sleep(3)
    d.expect(
        "the first press is the tile's own set",
        True,
        d.through(port_t1, d.user_name, d.password)
        and d.through(port_t2, d.user_name, d.password)
        and d.closed(port_t3),
    )
    d.tile_click()
    d.sleep(3)
    d.expect(
        "the second press adds the set the cycle names and starts only what is missing",
        True,
        d.through(port_t3, d.user_name, d.password)
        and d.through(port_t1, d.user_name, d.password)
        and d.through(port_t2, d.user_name, d.password),
    )
    d.tile_click()
    d.sleep(3)
    d.expect(
        "the third press is the stop side",
        True,
        d.closed(port_t1)
        and d.closed(port_t2)
        and d.closed(port_t3)
        and not d.foreground(),
    )

    # The cycle goes back to empty, so the tile the next run meets has the two
    # states it always had. The store answers while the service runs, so a
    # start goes first.
    d.start_app("--es", "ssid", d.ssid, "--ez", "any_network", "false")
    d.sleep(2)
    d.shell("cmd", "statusbar", "collapse")
    d.sleep(1)
    if d.open_panel() and d.menu_pick("The tile") and d.panel_tap("cycle_all"):
        d.sleep(1)
        d.contains(
            "unticking the cycle leaves the tile with two states again",
            "tile_cycle  none",
            d.dumpsys(),
        )
        d.back()
        d.settle()
    else:
        d.fail("unticking the cycle leaves the tile with two states again")
        d.panel_where()

    d.stop_service()
    d.delete_profile_by_adb("harness-tile-a")
    d.delete_profile_by_adb("harness-tile-b")
    d.delete_profile_by_adb("harness-tile-c")
    d.shell("cmd", "statusbar", "collapse")


def preamble(d: "Driver") -> None:
    """The one proxy a filtered run needs, timed as a step of its own."""
    # A step of its own, because it is what a filtered run pays on top of the
    # steps it asked for: timed, written to timings.csv and priced like the rest,
    # instead of a cost no estimate and no history ever saw.
    d.step("preamble")
    d.start_app(
        "--es", "ssid", d.ssid, "--ez", "any_network", "false",
        "--ei", "port", str(d.port),
    )
    d.sleep(2)
    d.save_profile("harness-panel")


STEP_NAMES: tuple[str, ...] = tuple(item.name for item in STEPS)
STEP_BY_NAME: dict[str, Step] = {item.name: item for item in STEPS}
