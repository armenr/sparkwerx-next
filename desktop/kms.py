"""Inspect or explicitly stage NVIDIA KMS on DGX OS Ubuntu GRUB."""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

from . import kms_grub as grub
from .kms_host import (
    CUSTOM,
    ENV,
    GRUB,
    STATE,
    STREAM_UNITS,
    Host,
    no_transition,
    sha,
    system_locks,
)

TRIAL_FILES = ("grub.cfg", "grubenv", "custom.cfg")
PERSISTENT_FILES = ("grub.before", "defaults", "hook")
PERSISTENT_PATHS = ((grub.DEFAULTS, "defaults", 0o644), (grub.HOOK, "hook", 0o755))
ACTIVE_TRIAL = ("TRIAL_ARMED", "TRIAL_RECOVERY_REQUIRED", "TRIAL_BOOT_NEEDS_REVIEW")
ACTIVE_TRANSACTION = (
    "PERSISTENT_RECOVERY_REQUIRED",
    "PERSISTENT_PENDING_REBOOT",
    "FACTORY_PENDING_REBOOT",
)


def factory_policy(config):
    title = config.split("\nmenuentry ", 1)[0]
    grub.require(
        config.count(grub.ONE_SHOT) == 1
        and any(line.strip() == "load_env" for line in title.splitlines())
        and len(re.findall(r"^\s*set default=", title, re.M)) == 2,
        "GRUB's expected default and one-shot policy is missing",
    )


class Trial:
    def __init__(self, host):
        self.host = host

    def load(self):
        data = self.host.load("trial", ("prepared", "armed", "canceled"), TRIAL_FILES)
        if data:
            grub.require(
                re.fullmatch(r"[0-9a-f]{32}", data.get("nonce", "")),
                "invalid trial recovery marker",
            )
        return data

    def owned(self, data, values):
        h = self.host
        ticket = values.get(grub.TICKET, "")
        grub.require(
            ticket in ("", data["nonce"], "consumed-" + data["nonce"]),
            "foreign GRUB marker requires review",
        )
        if h.exists(CUSTOM):
            grub.require(
                h.read(CUSTOM) == h.snapshot(data, "custom.cfg"),
                "custom.cfg differs from the owned trial entry",
            )
        return ticket

    def status(self):
        h = self.host
        data = self.load()
        if not data or data["phase"] == "canceled":
            return {"status": "TRIAL_IDLE"}
        values = h.environment()
        ticket = self.owned(data, values)
        selected = values.get("next_entry") == grub.TRIAL_ENTRY
        consumed = ticket == "consumed-" + data["nonce"]
        intact = h.exists(CUSTOM)
        original = sha(h.read(GRUB)) == data["hashes"]["grub.cfg"]
        new_boot = h.boot_id() != data["bootId"]
        loaded = h.loaded()
        if not intact or not original:
            status = "TRIAL_RECOVERY_REQUIRED"
        elif not new_boot:
            status = (
                "TRIAL_ARMED"
                if selected and ticket == data["nonce"]
                else "TRIAL_RECOVERY_REQUIRED"
            )
        elif consumed and not selected and loaded == "Y" and h.boot_argument(grub.ON):
            status = "KMS_TEST_BOOT"
        elif consumed and not selected and loaded == "N":
            status = "TRIAL_CONSUMED"
        else:
            status = "TRIAL_BOOT_NEEDS_REVIEW"
        return {
            "status": status,
            "modeset": loaded,
            "newBoot": new_boot,
            "trialMarkerConsumed": consumed,
            "nextEntryPending": selected,
            "normalGrubConfigUnchanged": original,
        }

    def arm(self, reviewed, running_release):
        h = self.host
        original, values = check_factory(h, running_release, "arm")
        grub.require(sha(original) == reviewed, "GRUB changed since the reviewed check")
        nonce = os.urandom(16).hex()
        candidate = grub.trial_entry(original.decode(), running_release, nonce)
        h.syntax(candidate)
        original_env = h.read(ENV)
        data = h.create_transaction(
            "trial",
            {"grub.cfg": original, "grubenv": original_env, "custom.cfg": candidate},
            {"phase": "prepared", "nonce": nonce, "bootId": h.boot_id()},
        )
        try:
            grub.require(
                h.read(GRUB) == original
                and h.read(ENV) == original_env
                and h.environment() == values
                and not h.exists(CUSTOM),
                "boot state changed during preparation",
            )
            h.publish(CUSTOM, candidate)
            h.edit_environment("set", grub.TICKET, nonce)
            with_marker = dict(values, **{grub.TICKET: nonce})
            grub.require(
                h.environment() == with_marker,
                "GRUB environment changed before selecting the trial",
            )
            # A partial arming can never select a trial without its marker.
            h.edit_environment("set", "next_entry", grub.TRIAL_ENTRY)
            expected = dict(with_marker, next_entry=grub.TRIAL_ENTRY)
            grub.require(
                h.environment() == expected,
                "trial selection did not persist as expected",
            )
            data["phase"] = "armed"
            h.save("trial", data)
        except (Exception, KeyboardInterrupt):
            rollback(self.cancel)
            raise
        return self.status()

    def cancel(self):
        h = self.host
        data = self.load()
        if not data or data["phase"] == "canceled":
            return self.status()
        values = h.environment()
        ticket = self.owned(data, values)
        selected = values.get("next_entry") == grub.TRIAL_ENTRY
        if ticket:
            h.edit_environment("unset", grub.TICKET)
            del values[grub.TICKET]
        if selected:
            grub.require(
                h.environment() == values,
                "GRUB environment changed before cancellation",
            )
            h.edit_environment("unset", "next_entry")
            del values["next_entry"]
        grub.require(
            h.environment() == values, "GRUB did not retain the expected environment"
        )
        if h.exists(CUSTOM):
            h.remove(CUSTOM, h.snapshot(data, "custom.cfg"))
        data["phase"] = "canceled"
        h.save("trial", data)
        return self.status()


class Persistent:
    def __init__(self, host):
        self.host = host

    def load(self):
        return self.host.load(
            "persistent",
            ("prepared", "enabled", "disabled", "recovered"),
            PERSISTENT_FILES,
            ("grub.after",),
        )

    def ownership(self, data):
        h = self.host
        present = set()
        for path, snapshot, mode in PERSISTENT_PATHS:
            if h.exists(path):
                grub.require(
                    data is not None
                    and h.read(path) == h.snapshot(data, snapshot)
                    and h.mode(path) == mode,
                    "foreign persistent KMS settings require review",
                )
                present.add(path)
        return present

    def set_settings(self, data, enabled):
        h = self.host
        present = self.ownership(data)
        actions = PERSISTENT_PATHS if enabled else reversed(PERSISTENT_PATHS)
        for path, snapshot, mode in actions:
            contents = h.snapshot(data, snapshot)
            if enabled and path not in present:
                h.publish(path, contents, mode=mode)
            elif not enabled and path in present:
                h.remove(path, contents)

    def status(self):
        h = self.host
        data = self.load()
        if not data:
            self.ownership(None)
            return {"status": "FACTORY_DEFAULT", "persistentConfiguration": False}
        if data["phase"] == "prepared":
            return {"status": "PERSISTENT_RECOVERY_REQUIRED"}
        paths = self.ownership(data)
        enabled = data["phase"] == "enabled" or (
            data["phase"] == "recovered" and data["wasEnabled"]
        )
        grub.require(
            paths == ({grub.DEFAULTS, grub.HOOK} if enabled else set()),
            "persistent boot state is incomplete",
        )
        config = h.read(GRUB).decode()
        loaded = h.loaded()
        if enabled:
            grub.check_enabled(config)
            booted_since_change = h.boot_id() != data["bootId"] or data["wasEnabled"]
            if booted_since_change and loaded == "Y" and h.boot_argument(grub.ON):
                status = "PERSISTENT_KMS_ACTIVE"
            elif booted_since_change and loaded == "N" and h.boot_argument(grub.OFF):
                status = "PERSISTENT_FACTORY_FALLBACK_BOOT"
            else:
                status = "PERSISTENT_PENDING_REBOOT"
        else:
            grub.require(
                grub.FALLBACK not in config and grub.ON not in config,
                "factory GRUB still contains persistent KMS",
            )
            status = (
                "FACTORY_PENDING_REBOOT"
                if loaded == "Y" and h.boot_id() == data["bootId"]
                else "FACTORY_DEFAULT"
            )
        return {
            "status": status,
            "persistentConfiguration": enabled,
            "modeset": loaded,
            "fallbackEntry": grub.FALLBACK if enabled else None,
        }

    def apply(self, enabled, reviewed=None, running_release=None):
        h = self.host
        previous = self.load()
        grub.require(
            not previous or previous["phase"] != "prepared",
            "interrupted persistent transaction. Run recover first.",
        )
        paths = self.ownership(previous)
        grub.require(len(paths) in (0, 2), "persistent KMS settings are incomplete")
        if bool(paths) == enabled:
            return self.status()
        if enabled:
            original, values = check_factory(h, running_release, "enable")
            grub.require(
                sha(original) == reviewed, "GRUB changed since the reviewed check"
            )
            files = {
                "defaults": grub.DEFAULTS_BYTES,
                "hook": b"#!/usr/bin/python3 -I\n" + Path(grub.__file__).read_bytes(),
            }
        else:
            h.prepare_host()
            original, values = h.read(GRUB), h.environment()
            no_transition(values)
            grub.require(
                not h.exists(CUSTOM) and grub.TICKET not in values,
                "one-boot trial needs cancellation before changing persistent KMS",
            )
            grub.check_enabled(original.decode())
            files = {name: h.snapshot(previous, name) for name in ("defaults", "hook")}
        inputs = h.fingerprint()
        baseline = h.generate()
        grub.require(
            baseline == original, "current GRUB differs from a fresh factory generation"
        )
        h.syntax(baseline)
        grub.require(
            h.fingerprint() == inputs and h.environment() == values,
            "factory boot inputs changed during generation",
        )
        data = h.create_transaction(
            "persistent",
            dict(files, **{"grub.before": original}),
            {
                "phase": "prepared",
                "wasEnabled": bool(paths),
                "inputs": inputs,
                "bootId": h.boot_id(),
                "grubMode": h.mode(GRUB),
            },
        )
        try:
            grub.require(
                h.read(GRUB) == original and h.environment() == values,
                "boot state changed during preparation",
            )
            self.set_settings(data, enabled)
            candidate = h.generate()
            factory, active = (
                (baseline, candidate) if enabled else (candidate, baseline)
            )
            grub.verify_change(factory.decode(), active.decode())
            h.syntax(candidate)
            grub.require(
                h.fingerprint() == inputs and h.environment() == values,
                "factory boot inputs changed before publication",
            )
            h.save_snapshot(data, "grub.after", candidate)
            h.save("persistent", data)
            h.publish(GRUB, candidate, before=original, mode=data["grubMode"])
            h.prepare_host()
            grub.require(
                h.fingerprint() == inputs
                and h.environment() == values
                and h.read(GRUB) == candidate
                and self.ownership(data)
                == ({grub.DEFAULTS, grub.HOOK} if enabled else set()),
                "persistent boot configuration failed postflight",
            )
            data["phase"] = "enabled" if enabled else "disabled"
            h.save("persistent", data)
        except (Exception, KeyboardInterrupt):
            rollback(self.recover)
            raise
        return self.status()

    def recover(self):
        h = self.host
        data = self.load()
        grub.require(
            data and data["phase"] == "prepared",
            "no interrupted persistent transaction to recover",
        )
        grub.require(
            h.fingerprint() == data["inputs"],
            "factory boot inputs changed. The saved GRUB was preserved for review.",
        )
        values = h.environment()
        no_transition(values)
        grub.require(
            not h.exists(CUSTOM) and grub.TICKET not in values,
            "another trial or custom entry requires review",
        )
        self.ownership(data)
        current = h.read(GRUB)
        grub.require(
            sha(current)
            in {data["hashes"].get(name) for name in ("grub.before", "grub.after")},
            "GRUB changed outside the KMS transaction. Preserve the recovery state.",
        )
        original = h.snapshot(data, "grub.before")
        if original != current:
            h.publish(GRUB, original, before=current, mode=data["grubMode"])
        self.set_settings(data, data["wasEnabled"])
        data["phase"] = "recovered"
        h.save("persistent", data)
        return self.status()


def rollback(action):
    try:
        action()
        print("KMS restored the pre-transaction boot settings.", file=sys.stderr)
    except (Exception, KeyboardInterrupt):
        print(
            "KMS recovery required. Inspect status and preserve the private recovery state.",
            file=sys.stderr,
        )


def check_factory(host, release, action):
    host.prepare_host()
    boot = host.read(GRUB)
    config = boot.decode()
    values = host.environment()
    no_transition(values)
    grub.require(
        grub.TICKET not in values and not host.exists(CUSTOM),
        "a trial or existing custom.cfg requires review",
    )
    grub.require(
        not any(
            host.exists(path)
            for path in (
                grub.DEFAULTS,
                grub.HOOK,
                "/etc/default/grub.d/90-sparkwerx-kms.cfg",
            )
        )
        and grub.FALLBACK not in config
        and not re.search(r"(?:nvidia_drm|nvidia-drm)\.modeset=", config),
        "an existing KMS configuration requires its original recovery tool",
    )
    factory_policy(config)
    grub.first_entry(config, release)
    if action == "arm":
        grub.require(
            host.loaded() == "N", "one-boot trial begins with loaded factory KMS off"
        )
        grub.require(
            config.count(grub.CUSTOM_HOOK) == 1, "expected one factory custom.cfg hook"
        )
    trial = Trial(host).load()
    grub.require(
        not trial or trial["phase"] == "canceled", "cancel the existing trial first"
    )
    persistent = Persistent(host).load()
    grub.require(
        not persistent or persistent["phase"] != "prepared",
        "interrupted persistent transaction. Run recover first.",
    )
    host.syntax(boot)
    return boot, values


def require_quiescent(host=None):
    """Check boot transitions while the caller holds the desktop lock."""
    h = Host() if host is None else host
    if h.exists(ENV):
        values = h.environment()
        no_selection = not any(
            values.get(key) for key in ("next_entry", "prev_entry", "prev_saved_entry")
        )
        ticket = values.get(grub.TICKET, "")
        grub.require(
            no_selection and (not ticket or ticket.startswith("consumed-")),
            "a one-boot GRUB selection is still pending",
        )
    if h.exists(STATE):
        grub.require(
            Trial(h).status()["status"] not in ACTIVE_TRIAL
            and Persistent(h).status()["status"] not in ACTIVE_TRANSACTION,
            "a KMS boot transition is pending, interrupted, or awaiting review",
        )


def inspect(host, release):
    def review(action):
        try:
            check_factory(host, release, action)
        except (grub.KMSError, OSError, subprocess.SubprocessError) as exc:
            return str(exc) if isinstance(exc, grub.KMSError) else type(exc).__name__
        return None

    boot = host.read(GRUB)
    return {
        "kernel": release,
        "grubSha256": sha(boot),
        "modeset": host.loaded(),
        "armFinding": review("arm"),
        "enableFinding": review("enable"),
        "bootloaderWriteVerified": False,
    }


def handle(host, options):
    action = options.action
    release = os.uname().release
    if action == "check":
        return inspect(host, release)
    if action == "status":
        return {"trial": Trial(host).status(), "persistent": Persistent(host).status()}
    host.require_unit_idle(*STREAM_UNITS)
    if action == "arm":
        return Trial(host).arm(options.reviewed_grub, release)
    if action == "cancel":
        return Trial(host).cancel()
    if action == "recover":
        return Persistent(host).recover()
    return Persistent(host).apply(
        action == "enable", getattr(options, "reviewed_grub", None), release
    )


def interrupted(_signum, _frame):
    raise KeyboardInterrupt


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sparkwerx desktop kms", description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name, summary in (
        ("plan", "print the boot changes and defaults"),
        ("check", "inspect and fingerprint protected factory boot configuration"),
        ("status", "report trial and persistent boot state"),
        ("arm", "stage exactly one KMS trial boot"),
        ("cancel", "revoke an owned trial selection and remove its entry"),
        ("enable", "stage persistent KMS and a factory-off menu entry"),
        ("disable", "remove the owned persistent settings using current kernels"),
        ("recover", "restore the interrupted persistent transaction before reboot"),
    ):
        command = sub.add_parser(name, help=summary)
        if name in ("arm", "enable"):
            command.add_argument("--console-ready", required=True, action="store_true")
            command.add_argument("--reviewed-grub", required=True, metavar="SHA256")
    options = parser.parse_args(argv)
    if options.action == "plan":
        result = {
            "defaultPolicy": "preserve-factory",
            "oneBootEntry": grub.TRIAL_ENTRY,
            "persistentFiles": [grub.DEFAULTS, grub.HOOK],
            "factoryFallbackEntry": grub.FALLBACK,
            "normalMenuSeconds": 5,
            "failedBootMenuSeconds": 30,
            "rebootPerformed": False,
        }
        print(json.dumps(result, indent=2))
        return 0
    host = Host()
    mutating = options.action not in ("check", "status")
    try:
        grub.require(os.geteuid() == 0, "KMS boot operations need sudo")
        grub.require(
            sys.platform == "linux" and os.uname().machine == "aarch64",
            "KMS boot operations require ARM64 Linux",
        )
        grub.require(
            re.search(
                rb'^ID=(?:ubuntu|"ubuntu")$', host.read("usr/lib/os-release"), re.M
            )
            and host.path("sys/firmware/efi").is_dir(),
            "KMS boot operations require an Ubuntu EFI boot",
        )
        if options.action in ("arm", "enable"):
            grub.require(
                re.fullmatch(r"[a-f0-9]{64}", options.reviewed_grub),
                "use the grubSha256 digest from the preceding check",
            )
        if mutating:
            from .lock import host_lock
            from .mode import require_quiescent as mode_quiescent

            with host_lock(), system_locks(host, mutating=True):
                mode_quiescent()
                original_handlers = {
                    sig: signal.signal(sig, interrupted)
                    for sig in (signal.SIGHUP, signal.SIGTERM)
                }
                try:
                    result = handle(host, options)
                finally:
                    for sig, handler in original_handlers.items():
                        signal.signal(sig, handler)
        else:
            with system_locks(host, mutating=False):
                result = handle(host, options)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except KeyboardInterrupt:
        print(
            "KMS interrupted. Inspect status and retain the private recovery state.",
            file=sys.stderr,
        )
        return 130
    except (
        OSError,
        ValueError,
        RuntimeError,
        KeyError,
        subprocess.SubprocessError,
    ) as exc:
        diagnostic = (
            str(exc)
            if isinstance(exc, (grub.KMSError, RuntimeError))
            else type(exc).__name__
        )
        print(f"KMS failed. {diagnostic}", file=sys.stderr)
        return 1
