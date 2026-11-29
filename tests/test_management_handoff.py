"""Exercise first contact through the public CLI and the exact streamed endpoint worker."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import runpy
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from bootstrap import management, package
from lib import commission, management_identity


ROOT = Path(__file__).resolve().parents[1]
DNS = "enrolled-1.example.test"
DEVICE = "fixture-enrolled-node"
PRIVATE = "fixture-private-machine-key"


class FirstContactTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # Linux CI may start as root. Give the real SSH worker only an ordinary UID.
        self.root.chmod(0o755)
        self.account = pwd.getpwnam("nobody") if os.geteuid() == 0 else pwd.getpwuid(os.geteuid())
        self.login = f"{self.account.pw_name}@{DNS}"
        self.managed = self.root / "managed"
        self.system = self.root / "system"
        self.managed.mkdir()
        self.system.mkdir()
        self.trace = self.root / "calls"
        self.trace.touch(mode=0o600)
        if os.geteuid() == 0:
            os.chown(self.trace, self.account.pw_uid, self.account.pw_gid)
        self.status = self.root / "status.json"
        self.daemon = {"BackendState": "Running", "Self": {"DNSName": DNS.upper() + ".", "ID": DEVICE},
                       "PrivateNodeKey": PRIVATE, "Peer": {"unused": PRIVATE}}
        self.status.write_text(json.dumps(self.daemon))
        # No endpoint answer is manufactured by SSH. The selected fake vendor CLI
        # only supplies daemon JSON; factory Python executes every byte of the worker.
        self.cli = f"""#!{sys.executable}
import os, sys
from pathlib import Path
with Path({str(self.trace)!r}).open('a') as out:
    print(sys.argv[0], *sys.argv[1:], file=out)
if sys.argv[1:] == ['status', '--json', '--peers=false']:
    print(Path({str(self.status)!r}).read_text())
    raise SystemExit(0)
if len(sys.argv) != 4 or sys.argv[1] != 'ssh' or sys.argv[3] != '/usr/bin/python3 -I -B -':
    raise SystemExit(90)
if os.environ.get('FIXTURE_SSH_DENIED'):
    print({PRIVATE!r}, file=sys.stderr)
    raise SystemExit(255)
if os.geteuid() == 0:
    os.setgroups([])
    os.setgid({self.account.pw_gid})
    os.setuid({self.account.pw_uid})
os.execv(sys.executable, [sys.executable, '-I', '-B', '-'])
"""
        self.install(self.system)
        self.enterContext(patch.object(management, "BASE", self.managed))
        self.enterContext(patch.object(management, "PATH", str(self.system)))
        self.enterContext(patch.dict(os.environ, {"PATH": str(self.system)}))

    def install(self, directory):
        path = directory / "tailscale"
        path.write_text(self.cli)
        path.chmod(0o755)

    def command(self, action, answer=""):
        output = io.StringIO()
        with (redirect_stdout(output), redirect_stderr(output),
              patch.object(sys, "argv", [str(ROOT / "sparkwerx"), "management", action]),
              patch.object(sys, "stdin", io.StringIO(answer))):
            try:
                code = runpy.run_path(str(ROOT / "sparkwerx"))["main"]()
            except SystemExit as error:
                code = error.code
        return code, output.getvalue()

    def handoff(self):
        with (patch.object(management.platform, "system", return_value="Linux"),
              patch.object(management.platform, "machine", return_value="aarch64"),
              patch.object(os, "getuid", return_value=self.account.pw_uid),
              patch.object(os, "geteuid", return_value=self.account.pw_uid)):
            return self.command("handoff")

    def verify(self, login=None, node=DEVICE):
        return self.command("verify", f"{login or self.login}\n{node}\n")

    def test_replay_and_workstation_verification_for_both_providers(self):
        for provider in (self.system, self.managed):
            with self.subTest(provider=provider.name):
                self.install(provider)
                first = self.handoff()
                self.assertEqual(first, self.handoff())
                self.assertEqual(first[0], 0, first[1])
                for value in (self.login, DEVICE, f"Unix account: {self.account.pw_name}"):
                    self.assertIn(value, first[1])
                self.assertNotIn(PRIVATE, first[1])
                code, output = self.verify()
                self.assertEqual(code, 0, output)
                self.assertIn("Verified the intended Unix account", output)
                for value in (self.login, DEVICE, PRIVATE, DNS):
                    self.assertNotIn(value, output)
                self.assertEqual(self.trace.read_text().splitlines()[-1],
                                 f"{provider}/tailscale status --json --peers=false")

    def test_stale_device_wrong_account_and_dns_rejected_by_actual_worker(self):
        for login, device in ((self.login, "prior-device"), (f"another@{DNS}", DEVICE),
                              (f"{self.account.pw_name}@stale.example.test", DEVICE)):
            with self.subTest(login=login, device=device):
                code, output = self.verify(login, device)
                self.assertEqual(code, 1)
                self.assertIn("differs from the console handoff", output)
                self.assertNotIn("Verified the intended", output)
                self.assertNotIn(DNS, output)
                self.assertNotIn(DEVICE, output)
                self.assertNotIn(PRIVATE, output)
        self.assertEqual(self.trace.read_text().count("status --json --peers=false"), 3)

    def test_denied_ssh_is_actionable_and_never_exposes_diagnostic(self):
        with patch.dict(os.environ, {"FIXTURE_SSH_DENIED": "yes"}):
            code, output = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("SSH rule for the requested Unix account", output)
        self.assertNotIn(PRIVATE, output)
        self.assertNotIn("status --json", self.trace.read_text())

    def test_signed_out_provider_and_invalid_console_values_fail_closed(self):
        self.daemon["BackendState"] = "NeedsLogin"
        self.status.write_text(json.dumps(self.daemon))
        self.assertIn("Complete Tailscale enrollment", self.handoff()[1])
        code, output = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("SSH reached an endpoint", output)
        for login in (f"root@{DNS}", "ordinary@192.0.2.50", "ordinary@bare", "ordinary@example.test -oX"):
            before = self.trace.read_text()
            self.assertEqual(self.verify(login)[0], 1)
            self.assertEqual(before, self.trace.read_text())
        with patch.object(os, "geteuid", return_value=0), self.assertRaisesRegex(ValueError, "without sudo"):
            management_identity.current_identity(self.managed / "tailscale", str(self.system))

    def test_local_probe_and_routine_management_plan_withhold_private_handoff(self):
        node = {"peer": "local", "hostname": DNS, "account": self.account.pw_name,
                "model": "DGX Spark", "architecture": "aarch64", "gpu": "GB10", "dgx_release": "7.5.0",
                "kernel": "fixture", "nix": None, "ordinary_ipv4_default": None, "interfaces": [], "issues": []}
        output = io.StringIO()
        with redirect_stdout(output):
            commission.report(node)
        self.assertIn("Workstation SSH has not been tested", output.getvalue())
        self.assertNotIn(DNS, output.getvalue())
        self.assertNotIn("Unix account: " + self.account.pw_name, output.getvalue())
        with patch("lib.management_local.inspect", return_value=dict(ownership="existing", status="no-change",
                   message="Retain the existing provider.", active=True, enabled=True, enrolled=True,
                   run_ssh=True, kernel_tunnel=True, selected_version="1.0", active_version="1.0")):
            code, report = self.command("plan")
        self.assertEqual(code, 0)
        for value in (DNS, DEVICE, PRIVATE, self.login):
            self.assertNotIn(value, report)

    def test_standalone_zipapp_launches_same_real_worker(self):
        archive = self.root / "upstream.tgz"
        with tarfile.open(archive, "w:gz") as vendor:
            for name in ("tailscale", "tailscaled"):
                entry = tarfile.TarInfo("tailscale_1.2.3_arm64/" + name)
                entry.size = 1
                vendor.addfile(entry, io.BytesIO(b"x"))
        binary_hash = hashlib.sha256(b"x").hexdigest()
        pin = self.root / "pin.json"
        pin.write_text(json.dumps({"version": "1.2.3", "archiveSha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                    "files": {"tailscale": binary_hash, "tailscaled": binary_hash,
                              "tailscaled.service": hashlib.sha256((ROOT / "bootstrap/tailscaled.service").read_bytes()).hexdigest()}}))
        package.package(pin, archive, self.root)
        # Bind the managed directory to this fixture even when the suite runs
        # on an enrolled Spark. The archive supplies all verifier and worker code.
        launcher = ("import runpy,sys;from pathlib import Path;"
                    "main=runpy.run_path(sys.argv[1])['main'];main.__globals__['BASE']=Path(sys.argv[2]);"
                    "sys.argv=sys.argv[1:2]+['--verify'];main()")
        result = subprocess.run([sys.executable, "-I", "-c", launcher, self.root / "sparkwerx-management.pyz",
                                 self.managed], input=f"{self.login}\n{DEVICE}\n", capture_output=True, text=True,
                                cwd=self.root, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Verified the intended Unix account", result.stdout)
        self.assertNotIn(DEVICE, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
