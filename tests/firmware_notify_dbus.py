"""Run via dbus-run-session as an ordinary user after a disposable timer check.

The test environment supplies python's dbus-next package and an empty XDG_CACHE_HOME.
With --desktop, first enable the schedule, then disable it after the test to release the watcher.
"""

import asyncio
import os
from pathlib import Path
import sys

from dbus_next.aio import MessageBus
from dbus_next.service import ServiceInterface, method


# dbus-next reads D-Bus wire signatures from the annotated methods.
class Notifications(ServiceInterface):
    def __init__(self):
        super().__init__("org.freedesktop.Notifications")
        self.received = []
        self.delivered = asyncio.Event()

    @method()
    def GetServerInformation(self) -> 'ssss':  # noqa: F821
        return ["fixture", "SparkWerx", "1", "1.2"]

    @method()
    def GetCapabilities(self) -> 'as':  # noqa: F722
        return ["body"]

    @method()
    def Notify(self, app: 's', replace: 'u', icon: 's', title: 's', body: 's', actions: 'as',  # noqa: F722, F821
               hints: 'a{sv}', expire: 'i') -> 'u':  # noqa: F722, F821
        self.received.append((app, title, body))
        self.delivered.set()
        return len(self.received)


async def main():
    if os.geteuid() == 0 or not os.environ.get("XDG_CACHE_HOME"):
        raise ValueError("use a disposable ordinary account and an empty notification cache")
    package = Path(sys.argv[1]).resolve(strict=True)
    bus = await MessageBus().connect()
    service = Notifications()
    bus.export("/org/freedesktop/Notifications", service)
    await bus.request_name("org.freedesktop.Notifications")
    if "--desktop" in sys.argv[2:]:
        # GIO starts the same application and arguments that the desktop session reads at login.
        desktop = "/etc/xdg/autostart/sparkwerx-firmware.desktop"
        child = await asyncio.create_subprocess_exec("gio", "launch", desktop,
                                                    stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.DEVNULL)
        assert await asyncio.wait_for(child.wait(), 12) == 0
        await asyncio.wait_for(service.delivered.wait(), 12)
        # Wait for the watcher to persist the successful notification before testing deduplication.
        cache = Path(os.environ["XDG_CACHE_HOME"]) / "sparkwerx/firmware-notice"
        async with asyncio.timeout(10):
            while not cache.exists():
                await asyncio.sleep(0.05)
    for _ in range(2):
        child = await asyncio.create_subprocess_exec(package / "bin/sparkwerx-firmware", "notify")
        assert await asyncio.wait_for(child.wait(), 12) == 0
    assert len(service.received) == 1, service.received
    app, title, body = service.received[0]
    assert app == "SparkWerx" and title == "SparkWerx firmware" and body
    print(f"{title} delivered once over the user session bus: {body}")


if __name__ == "__main__":
    asyncio.run(main())
