"""Run the unprivileged Noctalia greeter with the factory GB10 driver."""

import os
import tempfile
from pathlib import Path

from .graphics import factory_environment, require, require_greeter_kms
from .runtime import managed_child


def main(upstream, greeter, compositor, gbm, drm, wayland_server):
    require(
        os.getuid() != 0 and os.environ.get("GREETD_SOCK"),
        "start the greeter from greetd",
    )
    # greetd installations differ in supplying pam_systemd to the greeter. A
    # fresh directory bounds discovery to this launch even without a user bus.
    with tempfile.TemporaryDirectory(
        prefix="sparkwerx-greeter-", dir="/tmp"
    ) as directory:
        path = Path(directory)
        devices, variables = factory_environment(
            path / "driver",
            {
                "libgbm.so.1": gbm,
                "libdrm.so.2": drm,
                "libwayland-server.so.0": wayland_server,
            },
            devices=require_greeter_kms(),
        )
        env = dict(
            os.environ,
            **variables,
            WLR_DRM_DEVICES=str(devices["card"]),
            XDG_RUNTIME_DIR=directory,
            NOCTALIA_GREETER_BIN=greeter,
            NOCTALIA_GREETER_COMPOSITOR_BIN=compositor,
        )
        return managed_child([upstream], env)
