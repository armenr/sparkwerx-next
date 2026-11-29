"""Synthetic boot trees and mocked vendor commands for the public KMS operator."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from desktop import kms, kms_grub as grub
from desktop.kms_host import (
    BOOT_ID,
    CUSTOM,
    ENV,
    GRUB,
    MODESET,
    STATE,
    Host,
    efi_route,
    sha,
)

RELEASE = "6.17.0-fixture"
NONCE = "b" * 32
BOOT = "23456789-0123-4567-89ab-cdef01234567"
NEXT_BOOT = "b3456789-0123-4567-89ab-cdef01234567"
PART = "12345678-1111-2222-3333-0123456789ab"
ROOT_UUID = "abcdef01-1111-2222-3333-0123456789ab"
BODY = """  recordfail
  load_video
  insmod gzio
  insmod part_gpt
  insmod ext2
  set root='hd0,gpt2'
  if [ x$feature_platform_search_hint = xy ]; then
    search --no-floppy --fs-uuid --set=root --hint-efi=hd0,gpt2 PRIVATE-ROOT
  else
    search --no-floppy --fs-uuid --set=root PRIVATE-ROOT
  fi
  linux /boot/vmlinuz-RELEASE root=UUID=PRIVATE-ROOT ro FLAGS $vt_handoff
  initrd /boot/initrd.img-RELEASE
"""
TIMEOUTS = """if [ "${recordfail}" = 1 ] ; then
  set timeout=FAILTIME
else
  if [ x$feature_timeout_style = xy ] ; then
    set timeout_style=STYLE
    set timeout=NORMALTIME
  FALLBACK_BRANCH
    set timeout=NORMALTIME
  fi
fi
"""


def section(name, body):
    return f"\n### BEGIN /etc/grub.d/{name} ###\n{body}### END /etc/grub.d/{name} ###\n"


def fixture(enabled=False, release=RELEASE):
    policy = TIMEOUTS.replace("FAILTIME", "30" if enabled else "0")
    policy = policy.replace("NORMALTIME", "5" if enabled else "0")
    policy = policy.replace("STYLE", "menu" if enabled else "hidden")
    policy = policy.replace(
        "FALLBACK_BRANCH", "else" if enabled else "elif sleep --interruptible 0 ; then"
    )
    header = "if [ -s $prefix/grubenv ]; then\n  load_env\nfi\n"
    header += grub.ONE_SHOT + "\n" + policy
    base_body = BODY.replace("RELEASE", release)
    normal = base_body.replace("FLAGS", "quiet" + (" " + grub.ON if enabled else ""))
    recovery = base_body.replace("FLAGS", "recovery nomodeset")
    entries = "menuentry 'PRIVATE FACTORY TITLE' --id private-id {\n" + normal + "}\n"
    entries += "submenu 'Advanced options' --id advanced {\n"
    entries += "  menuentry 'Recovery' --id recovery {\n" + recovery + "  }\n}\n"
    config = "# Ubuntu GRUB fixture.\n" + section("00_header", header)
    config += section("10_linux", entries) + section(
        "41_custom", grub.CUSTOM_HOOK + "\n"
    )
    if enabled:
        config += section("42_sparkwerx_kms", grub.fallback_entry(entries))
    return config


class LayoutTests(unittest.TestCase):
    def test_trial_appends_only_the_gated_argument_to_original_body(self):
        rendered = grub.trial_entry(fixture(), RELEASE, NONCE).decode()
        body = rendered[rendered.index("  recordfail\n") : -2]
        self.assertEqual(
            body.replace(" $sparkwerx_kms_arg\n", "\n"),
            BODY.replace("RELEASE", RELEASE).replace("FLAGS", "quiet"),
        )
        self.assertNotIn("PRIVATE FACTORY TITLE", rendered)
        self.assertEqual(rendered.count(grub.ON), 1)

    def test_trial_rejects_unexpected_first_entry_and_custom_hook(self):
        for config in (
            fixture().replace(grub.CUSTOM_HOOK, ""),
            fixture().replace("quiet", "quiet nomodeset"),
            fixture().replace("quiet", "quiet nvidia-drm.modeset=0"),
            fixture().replace("quiet", "quiet systemd.unit=graphical.target"),
            fixture().replace("quiet", "quiet ; reboot"),
            fixture().replace("initrd.img-" + RELEASE, "initrd.img-other", 1),
            fixture().replace("  load_video", "  configfile /private/file", 1),
            fixture().replace("  load_video", "  function nested { }", 1),
            fixture().replace(
                "menuentry 'PRIVATE", "submenu 'other' {\n  menuentry 'PRIVATE", 1
            ),
        ):
            with self.subTest(config=config), self.assertRaises(grub.KMSError):
                grub.trial_entry(config, RELEASE, NONCE)

    def test_trial_gate_requires_fresh_disk_marker_and_successful_readback(self):
        candidate = grub.trial_entry(fixture(), RELEASE, NONCE).decode()
        gate = candidate.split("\n", 2)[2].split("  recordfail\n", 1)[0]
        for marker, save, load, persists, should_enable in (
            (NONCE, True, True, True, True),
            (NONCE, False, True, True, False),
            (NONCE, True, False, True, False),
            (NONCE, True, True, False, False),
            ("consumed-" + NONCE, True, True, True, False),
            ("", True, True, True, False),
        ):
            with self.subTest(marker=marker, save=save, load=load, persists=persists):
                script = f"""
                    set() {{ printf -v "${{1%%=*}}" "%s" "${{1#*=}}"; }}
                    sparkwerx_kms_ticket='{marker}'
                    disk='{marker}'
                    save_env() {{
                        {"disk=$sparkwerx_kms_ticket" if persists else ":"}
                        {"return 0" if save else "return 1"}
                    }}
                    load_env() {{
                        sparkwerx_kms_ticket=$disk
                        {"return 0" if load else "return 1"}
                    }}
                    {gate}
                    printf '%s' "$sparkwerx_kms_arg"
                """
                outcome = subprocess.run(
                    ["/bin/bash", "-c", script],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(outcome.stdout, grub.ON if should_enable else "")

    def test_persistent_policy_updates_current_kernel_and_preserves_recovery(self):
        for release in (RELEASE, "6.18.0-fixture"):
            factory, active = fixture(release=release), fixture(True, release)
            grub.verify_change(factory, active)
            parts = grub.check_enabled(active)
            fallback = parts[grub.HOOK]
            self.assertEqual(fallback.count(grub.OFF), 1)
            self.assertIn(f"initrd.img-{release}", fallback)
            self.assertNotIn(grub.ON, fallback)
            self.assertIn("root=UUID=PRIVATE-ROOT ro quiet", fallback)
            self.assertIn("ro recovery nomodeset $vt_handoff", parts[grub.GENERATOR])

    def test_fallback_default_recovery_timeout_and_generator_order_are_checked(self):
        active = fixture(True)
        for changed in (
            active.replace("set timeout=30", "set timeout=0"),
            active.replace("set timeout=30", "set timeout=5"),
            active.replace("set timeout=5", "set timeout=0"),
            active.replace("set timeout_style=menu", "set timeout_style=hidden"),
            active + "set timeout=0 # hidden override\n",
            active.replace(grub.OFF, grub.ON),
            active.replace("recovery nomodeset", "recovery nomodeset " + grub.ON),
            active.replace(grub.ON, grub.ON + " " + grub.ON, 1),
            active.replace('set default="0"', 'set default="1"'),
            active.replace("root=UUID=PRIVATE-ROOT", "root=UUID=OTHER"),
            active.replace("42_sparkwerx_kms", "42_foreign"),
            active.replace("41_custom", "43_custom"),
        ):
            with self.subTest(changed=changed), self.assertRaises(grub.KMSError):
                grub.verify_change(fixture(), changed)

    def test_dropin_orders_after_vendor_and_overrides_both_factory_timeouts(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / "menu.cfg").write_text(
                "GRUB_TIMEOUT_STYLE=menu\nGRUB_TIMEOUT=5\n"
            )
            (directory / "no-grubmenu.cfg").write_text(
                "GRUB_TIMEOUT_STYLE=hidden\nGRUB_TIMEOUT=0\nGRUB_RECORDFAIL_TIMEOUT=0\n"
            )
            (directory / Path(grub.DEFAULTS).name).write_bytes(grub.DEFAULTS_BYTES)
            output = subprocess.check_output(
                [
                    "/bin/sh",
                    "-c",
                    'for file in ./*.cfg; do . "$file"; done; '
                    'printf "%s\\n" "$GRUB_TIMEOUT_STYLE" "$GRUB_TIMEOUT" "$GRUB_RECORDFAIL_TIMEOUT"',
                ],
                text=True,
                cwd=directory,
                env={"LC_ALL": "C"},
            )
            self.assertEqual(output.splitlines(), ["menu", "5", "30"])

    def test_installed_generator_uses_vendor_entries_and_current_menu_settings(self):
        linux = grub.sections(fixture(True, "6.18.0-fixture"))[grub.GENERATOR]
        environment = {
            "GRUB_CMDLINE_LINUX_DEFAULT": f"quiet {grub.ON}",
            "GRUB_TIMEOUT_STYLE": "menu",
            "GRUB_TIMEOUT": "5",
            "GRUB_RECORDFAIL_TIMEOUT": "30",
        }
        with mock.patch.dict(os.environ, environment, clear=True):
            with mock.patch.object(grub, "command", return_value=linux) as command:
                with contextlib.redirect_stdout(io.StringIO()) as stdout:
                    grub.emit_fallback()
                command.assert_called_once_with([grub.GENERATOR], timeout=180)
                self.assertIn("initrd.img-6.18.0-fixture", stdout.getvalue())
                self.assertIn(grub.OFF, stdout.getvalue())
                os.environ["GRUB_RECORDFAIL_TIMEOUT"] = "0"
                with self.assertRaisesRegex(grub.KMSError, "overridden"):
                    grub.emit_fallback()

    def test_efi_route_rejects_different_esp_forwarder_and_loader(self):
        boot = f"BootCurrent: 0001\nBoot0001* Ubuntu HD(1,GPT,{PART},0x800,0x100)/"
        boot += r"File(\EFI\ubuntu\shimaa64.efi)" + "\n"
        stub = f"search.fs_uuid {ROOT_UUID} root hd0,gpt2\n"
        stub += "set prefix=($root)'/boot/grub'\nconfigfile $prefix/grub.cfg\n"
        efi_route(boot, PART, stub, ROOT_UUID)
        for data in (
            (boot, ROOT_UUID, stub, ROOT_UUID),
            (boot, PART, stub, PART),
            (boot.replace("shimaa64", "shimx64"), PART, stub, ROOT_UUID),
        ):
            with self.subTest(data=data), self.assertRaises(grub.KMSError):
                efi_route(*data)

    @unittest.skipUnless(
        shutil.which("grub-script-check"), "native GRUB syntax checker unavailable"
    )
    def test_native_syntax_checker_accepts_trial_and_persistent_menu(self):
        for boot in (
            grub.trial_entry(fixture(), RELEASE, NONCE),
            fixture(True).encode(),
        ):
            parsed = subprocess.run(
                ["grub-script-check"], input=boot, capture_output=True
            )
            self.assertEqual(parsed.returncode, 0, parsed.stderr.decode())


class FakeHost(Host):
    """Use real publication and ownership checks, with isolated vendor effects."""

    def __init__(self, root):
        super().__init__(root, owner=os.geteuid())
        self.edits = []
        self.failure = None
        self.wrong_generator = False
        self.after_publish = None
        self.stream_busy = False
        self.release = RELEASE
        for folder in (
            "boot/grub",
            "etc/default/grub.d",
            "etc/grub.d",
            "var/lib",
            "proc/sys/kernel/random",
            "sys/module/nvidia_drm/parameters",
        ):
            self.path(folder).mkdir(parents=True, exist_ok=True)
        self.path(GRUB).write_bytes(fixture().encode())
        self.path(GRUB).chmod(0o640)
        self.set_env({"unrelated": "PRIVATE=VALUE"})
        self.boot(BOOT, "N")

    def boot(self, boot, loaded, argument=""):
        self.path(BOOT_ID).write_text(boot)
        self.path(MODESET).write_text(loaded)
        self.path("proc/cmdline").write_text(f"root=PRIVATE-ROOT {argument}")

    def set_env(self, values):
        self.path(ENV).write_text(json.dumps(values))

    def environment(self):
        return json.loads(self.read(ENV))

    def edit_environment(self, action, key, value=None):
        self.edits.append((action, key))
        values = self.environment()
        if action == "set":
            values[key] = value
        else:
            values.pop(key, None)
        self.set_env(values)
        if (action, key) == self.failure:
            self.failure = None
            raise grub.KMSError("injected environment write failure")

    def prepare_host(self):
        pass

    def require_unit_idle(self, *units):
        if self.stream_busy:
            raise grub.KMSError("streaming unit active")

    def syntax(self, data):
        if b"invalid syntax" in data:
            raise grub.KMSError("syntax failed")

    def fingerprint(self):
        return {"vendor": [getattr(self, "vendor", "before"), 0o644]}

    def generate(self):
        enabled = self.exists(grub.HOOK) and self.exists(grub.DEFAULTS)
        output = fixture(enabled, self.release)
        if enabled and self.wrong_generator:
            output = output.replace("set timeout=30", "set timeout=0")
        return output.encode()

    def publish(self, name, data, **kwargs):
        super().publish(name, data, **kwargs)
        if name == GRUB and self.after_publish:
            failure = self.after_publish
            self.after_publish = None
            raise failure


class TransactionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.host = FakeHost(Path(temporary.name))
        self.original = self.host.read(GRUB)
        self.reviewed = sha(self.original)
        self.trial = kms.Trial(self.host)
        self.persistent = kms.Persistent(self.host)

    def quiet_failure(self, callback):
        with contextlib.redirect_stderr(io.StringIO()):
            return callback()

    def test_public_plan_is_available_without_privileged_host_checks(self):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(kms.main(["plan"]), 0)
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["defaultPolicy"], "preserve-factory")
        self.assertEqual(report["failedBootMenuSeconds"], 30)

    def test_check_and_arm_require_fresh_review_and_omit_private_data(self):
        report = kms.inspect(self.host, RELEASE)
        self.assertEqual(report["grubSha256"], self.reviewed)
        self.assertIsNone(report["armFinding"])
        self.assertNotIn("PRIVATE", json.dumps(report))
        for review in ("0" * 64, "1" * 64):
            with self.assertRaisesRegex(grub.KMSError, "reviewed"):
                self.trial.arm(review, RELEASE)
            with self.assertRaisesRegex(grub.KMSError, "reviewed"):
                self.persistent.apply(True, review, RELEASE)
        self.assertFalse(self.host.exists(STATE))
        self.assertEqual(self.host.read(GRUB), self.original)

    def test_one_boot_trial_and_later_factory_boot(self):
        self.assertEqual(
            self.trial.arm(self.reviewed, RELEASE)["status"], "TRIAL_ARMED"
        )
        self.assertEqual(self.host.edits, [("set", grub.TICKET), ("set", "next_entry")])
        self.assertEqual(self.host.read(GRUB), self.original)
        self.assertEqual(self.host.path(STATE).stat().st_mode & 0o777, 0o700)
        with self.assertRaisesRegex(grub.KMSError, "pending"):
            kms.require_quiescent(self.host)
        nonce = self.host.environment()[grub.TICKET]
        self.host.set_env(
            {"unrelated": "PRIVATE=VALUE", grub.TICKET: "consumed-" + nonce}
        )
        self.host.boot(NEXT_BOOT, "Y", grub.ON)
        self.assertEqual(self.trial.status()["status"], "KMS_TEST_BOOT")
        kms.require_quiescent(self.host)
        self.host.boot(BOOT, "N")
        self.assertEqual(self.trial.status()["status"], "TRIAL_RECOVERY_REQUIRED")
        self.host.boot(NEXT_BOOT, "N")
        self.assertEqual(self.trial.status()["status"], "TRIAL_CONSUMED")
        self.assertEqual(self.trial.cancel()["status"], "TRIAL_IDLE")
        self.assertFalse(self.host.exists(CUSTOM))
        self.assertEqual(self.host.environment(), {"unrelated": "PRIVATE=VALUE"})

    def test_failed_write_cancels_an_owned_selection_and_preserves_unrelated_values(
        self,
    ):
        self.host.failure = ("set", "next_entry")
        with self.assertRaisesRegex(grub.KMSError, "injected"):
            self.quiet_failure(lambda: self.trial.arm(self.reviewed, RELEASE))
        self.assertEqual(
            self.host.edits,
            [
                ("set", grub.TICKET),
                ("set", "next_entry"),
                ("unset", grub.TICKET),
                ("unset", "next_entry"),
            ],
        )
        self.assertEqual(self.host.read(GRUB), self.original)
        self.assertEqual(self.host.environment(), {"unrelated": "PRIVATE=VALUE"})
        self.assertFalse(self.host.exists(CUSTOM))
        self.trial.arm(self.reviewed, RELEASE)
        values = self.host.environment()
        values["next_entry"] = "another-kernel"
        self.host.set_env(values)
        self.trial.cancel()
        self.assertEqual(
            self.host.environment(),
            {"next_entry": "another-kernel", "unrelated": "PRIVATE=VALUE"},
        )

    def test_foreign_trial_and_persistent_files_are_preserved(self):
        self.host.path(CUSTOM).symlink_to(self.host.path(GRUB))
        with self.assertRaisesRegex(grub.KMSError, "custom.cfg"):
            self.trial.arm(self.reviewed, RELEASE)
        self.assertTrue(self.host.path(CUSTOM).is_symlink())
        self.host.path(CUSTOM).unlink()
        self.host.path(grub.DEFAULTS).write_bytes(b"foreign")
        with self.assertRaisesRegex(grub.KMSError, "foreign"):
            self.persistent.apply(True, self.reviewed, RELEASE)
        self.assertEqual(self.host.read(grub.DEFAULTS), b"foreign")

    def test_persistent_enable_fallback_and_disable_after_kernel_update(self):
        outcome = self.persistent.apply(True, self.reviewed, RELEASE)
        self.assertEqual(outcome["status"], "PERSISTENT_PENDING_REBOOT")
        self.assertEqual(self.host.mode(GRUB), 0o640)
        with self.assertRaisesRegex(grub.KMSError, "pending"):
            kms.require_quiescent(self.host)
        self.host.boot(NEXT_BOOT, "N", grub.OFF)
        self.assertEqual(
            self.persistent.status()["status"], "PERSISTENT_FACTORY_FALLBACK_BOOT"
        )
        self.host.boot(NEXT_BOOT, "Y", grub.ON)
        self.assertEqual(self.persistent.status()["status"], "PERSISTENT_KMS_ACTIVE")
        kms.require_quiescent(self.host)
        self.host.release = "6.18.0-fixture"
        self.host.path(GRUB).write_bytes(fixture(True, self.host.release).encode())
        self.assertEqual(
            self.persistent.apply(False)["status"], "FACTORY_PENDING_REBOOT"
        )
        self.assertEqual(
            self.host.read(GRUB), fixture(False, self.host.release).encode()
        )
        self.assertFalse(self.host.exists(grub.DEFAULTS))
        self.assertFalse(self.host.exists(grub.HOOK))
        self.assertEqual(self.host.environment(), {"unrelated": "PRIVATE=VALUE"})
        self.host.boot(BOOT, "N")
        self.assertEqual(self.persistent.status()["status"], "FACTORY_DEFAULT")

    def test_generation_failure_and_postpublication_failure_restore_factory_exactly(
        self,
    ):
        failure = grub.KMSError("simulated postpublication failure")
        for invalid in (True, False):
            self.host.wrong_generator = invalid
            self.host.after_publish = None if invalid else failure
            with self.assertRaises(grub.KMSError):
                self.quiet_failure(
                    lambda: self.persistent.apply(True, self.reviewed, RELEASE)
                )
            self.assertEqual(self.host.read(GRUB), self.original)
            self.assertEqual(self.persistent.status()["status"], "FACTORY_DEFAULT")
            self.assertFalse(self.host.exists(grub.DEFAULTS))
            self.assertFalse(self.host.exists(grub.HOOK))

    def test_interruption_recovers_owned_publication_and_refuses_factory_drift(self):
        self.host.after_publish = SystemExit(9)
        with self.assertRaises(SystemExit):
            self.persistent.apply(True, self.reviewed, RELEASE)
        self.assertEqual(
            self.persistent.status()["status"], "PERSISTENT_RECOVERY_REQUIRED"
        )
        self.assertTrue(self.host.exists(grub.HOOK))
        self.host.vendor = "changed"
        with self.assertRaisesRegex(grub.KMSError, "factory boot inputs changed"):
            self.persistent.recover()
        self.assertEqual(self.host.read(GRUB), fixture(True).encode())
        self.host.vendor = "before"
        self.assertEqual(self.persistent.recover()["status"], "FACTORY_DEFAULT")
        self.assertEqual(self.host.read(GRUB), self.original)
        self.assertFalse(self.host.exists(grub.HOOK))

    def test_interrupted_disable_restores_previous_enabled_configuration(self):
        self.persistent.apply(True, self.reviewed, RELEASE)
        self.host.boot(NEXT_BOOT, "Y", grub.ON)
        active = {
            path: self.host.read(path) for path in (GRUB, grub.DEFAULTS, grub.HOOK)
        }
        self.host.after_publish = SystemExit(9)
        with self.assertRaises(SystemExit):
            self.persistent.apply(False)
        self.assertEqual(
            self.persistent.status()["status"], "PERSISTENT_RECOVERY_REQUIRED"
        )
        self.assertEqual(self.persistent.recover()["status"], "PERSISTENT_KMS_ACTIVE")
        self.assertEqual({path: self.host.read(path) for path in active}, active)

    def test_stream_unit_prevents_boot_mutations_through_the_command_dispatch(self):
        self.host.stream_busy = True
        for action in ("arm", "enable", "cancel", "disable", "recover"):
            options = mock.Mock(action=action, reviewed_grub=self.reviewed)
            with self.assertRaisesRegex(grub.KMSError, "streaming"):
                kms.handle(self.host, options)
        self.assertFalse(self.host.exists(STATE))
        self.assertEqual(self.host.read(GRUB), self.original)


if __name__ == "__main__":
    unittest.main()
