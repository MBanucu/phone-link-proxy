"""A phone object the driver tests can script: no adb, no device."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

from harness import uiautomator


class FakePhone:
    """The handful of methods the driver calls, answering from a table."""

    def __init__(self) -> None:
        self.serial = "SERIAL"
        self.artifacts = Path(".")
        self.pkg = "org.phonelink.proxy.test"
        self.res = "org.phonelink.proxy"
        self.service = "org.phonelink.proxy.test/org.phonelink.proxy.ProxyService"
        self.activity = "org.phonelink.proxy.test/org.phonelink.proxy.MainActivity"
        self.stable_pkg = "org.phonelink.proxy"
        self.capture_pkg = "org.phonelink.capture"
        self.devicetest_pkg = "org.phonelink.proxytest"
        self.capture_apk = None
        self.screenrecord_pid = ""
        self.capture_dumps = False
        self.screen_timeout = None
        self.unlocked = False
        self.clock_summary = ""
        self.clock_fit = ""
        self.clock_failed = False
        self.remuxed = False
        self.remux_failed = False
        self.shell_answers: list[tuple[str, str]] = []
        self.result_answers: list[tuple[str, int, str]] = []
        self.foreground = False
        self.ui_xml: str | None = None
        self.calls: list[str] = []

    # -- the shell -----------------------------------------------------
    def shell(self, *args) -> str:
        key = " ".join(str(argument) for argument in args)
        self.calls.append(key)
        for needle, answer in self.shell_answers:
            if needle in key:
                return answer
        return ""

    def shell_result(self, *args):
        key = " ".join(str(argument) for argument in args)
        self.calls.append(key)
        for needle, code, out in self.result_answers:
            if needle in key:
                return SimpleNamespace(code=code, out=out, err="")
        return SimpleNamespace(code=1, out="", err="")

    def phone(self, *args):
        self.calls.append(" ".join(str(argument) for argument in args))
        return SimpleNamespace(code=0, out="", err="")

    # -- the panel and the screen --------------------------------------
    def ui_dump(self) -> str | None:
        return self.ui_xml

    def ui_screen(self):
        if self.ui_xml is None:
            return None
        try:
            return uiautomator.Screen.parse(self.ui_xml)
        except ET.ParseError:
            return None

    def ui_text(self, resource_id: str) -> str:
        return ""

    def ui_text_seek(self, resource_id: str) -> str | None:
        return None

    def ui_tap_id(self, resource_id: str) -> bool:
        return False

    def card_state(self, name: str) -> str:
        return ""

    def card_toggle(self, name: str) -> bool:
        return False

    def panel_where(self, out=None):
        return []

    def open_panel(self) -> bool:
        return False

    def panel_home(self) -> bool:
        return False

    def panel_open(self, name: str) -> bool:
        return False

    def panel_tap(self, resource_id: str) -> bool:
        return False

    def panel_toggle(self) -> bool:
        return False

    def menu_pick(self, text: str) -> bool:
        return False

    def sequence(self, script: str) -> bool:
        return False

    def wait_for(self, needle: str, milliseconds: int = 3000) -> bool:
        return False

    def wait_gone(self, needle: str, milliseconds: int = 3000) -> bool:
        return False

    def wait_change(self, milliseconds: int = 2000) -> bool:
        return False

    def system_window_has(self, text: str, milliseconds: int = 3000) -> bool:
        return False

    def system_window_opened(self, milliseconds: int = 3000) -> bool:
        return False

    def system_window_package(self) -> str:
        return ""

    def settle(self, quiet_ms: int = 250) -> bool:
        return False

    def back(self) -> bool:
        return False

    def home(self) -> bool:
        return False

    def watch_dump(self, pattern: str, milliseconds: int = 5000) -> bool:
        return False

    def keyguard_showing(self) -> bool:
        return False

    def unlock_phone(self) -> bool:
        return False

    # -- settings, recording and package facts -------------------------
    def quiet_autofill(self) -> None:
        return None

    def quiet_play_protect(self) -> None:
        return None

    def restore_autofill(self) -> None:
        return None

    def restore_play_protect(self) -> None:
        return None

    def capture_start(self) -> bool:
        return False

    def capture_stop(self) -> None:
        return None

    def start_capture(self, out=None) -> bool:
        return False

    def stop_capture(self) -> None:
        return None

    def device_ns(self) -> int:
        return 1_000_000_000

    def service_foreground(self) -> bool:
        return self.foreground

    def activity_up(self) -> bool:
        return False

    def package_version(self) -> str | None:
        return None

    def wifi_link(self) -> tuple[str, str]:
        return "192.168.77.232", "PhoneLink"
