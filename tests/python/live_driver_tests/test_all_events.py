"""The all-events step, decided from fake panel dumps.

Opening the panel can start the service, so the ring already has this step's
own starts before All events is picked. The step clears the ring through the
app's existing Clear button first; these fakes prove the empty dump passes
then, and that an uncleared ring makes the same claim fail.
"""

from __future__ import annotations

import io
import unittest
from types import SimpleNamespace

from ..live_harness_tests import support
from live.runner import Driver
from live.steps import step_all_events
from .fake import FakePhone


def dialog(lines: tuple[str, ...]) -> str:
    """The All events dialog as uiautomator would dump it."""
    body = "&#10;".join(lines)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<hierarchy rotation="0">'
        '<node index="0" text="Everything that happened" '
        'resource-id="android:id/alertTitle" '
        'class="android.widget.TextView" package="org.phonelink.proxy.test"/>'
        f'<node index="1" text="{body}" resource-id="" '
        'class="android.widget.TextView" package="org.phonelink.proxy.test"/>'
        "</hierarchy>"
    )


EMPTY_EVENTS = dialog(("Nothing has happened yet in this session.",))
STARTED_EVENTS = dialog(
    (
        "23:14:47  starting on port 18098",
        "23:14:47  starting on port 18080",
    )
)
PROXY_LOG = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<hierarchy rotation="0">'
    '<node text="Log" resource-id="org.phonelink.proxy.test:id/tab_log" '
    'class="android.widget.RadioButton" package="org.phonelink.proxy.test"/>'
    '<node text="No traffic in this run yet" '
    'resource-id="org.phonelink.proxy.test:id/traffic" '
    'class="android.widget.TextView" package="org.phonelink.proxy.test"/>'
    '<node text="saved configuration" '
    'resource-id="org.phonelink.proxy.test:id/log_text" '
    'class="android.widget.TextView" package="org.phonelink.proxy.test"/>'
    '<node text="Clear" '
    'resource-id="org.phonelink.proxy.test:id/log_clear" '
    'class="android.widget.Button" package="org.phonelink.proxy.test"/>'
    "</hierarchy>"
)


class PanelPhone(FakePhone):
    """A panel with a ring that Clear empties, and a start that refills it.

    The ring starts as if the service had already logged a start while the
    panel opened, which is the setup that made the old check unreachable.
    """

    def __init__(self, *, clear_works: bool = True) -> None:
        super().__init__()
        self.clear_works = clear_works
        self.ring_empty = False
        self.dialog: str | None = None
        self.log_clears = 0

    def open_panel(self) -> bool:
        self.dialog = None
        return True

    def panel_home(self) -> bool:
        return True

    def panel_open(self, name: str) -> bool:
        return True

    def ui_screen(self):
        # Driver.panel_tab asks the parsed screen for the page's anchor.
        return SimpleNamespace(has_resource_id=lambda _id: True)

    def ui_tap_id(self, resource_id: str) -> bool:
        return True

    def sequence(self, script: str) -> bool:
        return True

    def panel_tap(self, resource_id: str) -> bool:
        if resource_id != "log_clear":
            return False
        self.log_clears += 1
        if self.clear_works:
            self.ring_empty = True
        return True

    def menu_pick(self, text: str) -> bool:
        if text != "All events":
            return False
        self.dialog = EMPTY_EVENTS if self.ring_empty else STARTED_EVENTS
        return True

    def wait_for(self, needle: str, milliseconds: int = 3000) -> bool:
        return needle in (self.dialog if self.dialog is not None else PROXY_LOG)

    def back(self) -> bool:
        self.dialog = None
        return True

    def settle(self, quiet_ms: int = 250) -> bool:
        return True

    def ui_dump_text(self) -> str:
        return PROXY_LOG

    def shell(self, *args) -> str:
        key = " ".join(str(argument) for argument in args)
        if "org.phonelink.proxy.action.START" in key:
            self.ring_empty = False
        return super().shell(*args)

    def shell_result(self, *args):
        self.calls.append(" ".join(str(argument) for argument in args))
        return SimpleNamespace(code=0, out="", err="")


class AllEventsStepTest(support.Case):
    def run_step(self, phone: PanelPhone) -> tuple[str, Driver]:
        stream = io.StringIO()
        driver = Driver(
            env={
                "PATH": self.sandbox.env["PATH"],
                "PHONE_LIVE_ETA": "0",
                "PHONE_LIVE_ARTIFACTS": str(self.sandbox.artifacts),
            },
            root=self.sandbox.root,
            run_id="20261128T120000Z",
            artifacts=self.sandbox.artifacts,
            phone=phone,
            serial="SERIAL",
            out=stream,
            now_ms=lambda: 1000,
            sleep=lambda _seconds: None,
        )
        driver.ssid = "PhoneLink"
        driver.open_evidence()
        step_all_events(driver)
        return stream.getvalue(), driver

    def test_clear_makes_the_empty_state_reachable(self) -> None:
        phone = PanelPhone()
        output, driver = self.run_step(phone)
        self.contains(
            output,
            "PASS an empty log says what it is",
            "the empty dump passes after Clear",
        )
        self.contains(
            output,
            "PASS All events shows what another proxy did",
            "the start after Clear is what All events shows",
        )
        self.same(phone.log_clears, 1, "the shared Clear is used once")
        self.same(driver.failed, 0, "the step has no failed claims")

    def test_an_uncleared_ring_fails_the_empty_state(self) -> None:
        phone = PanelPhone(clear_works=False)
        output, driver = self.run_step(phone)
        self.contains(
            output,
            "FAIL an empty log says what it is",
            "events in the ring make the empty claim fail",
        )
        self.contains(
            output,
            "PASS All events shows what another proxy did",
            "the meaningful half still passes",
        )
        self.same(driver.failed, 1, "only the empty claim failed")


if __name__ == "__main__":
    unittest.main()
