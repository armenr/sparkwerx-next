"""Keep credentials and program input separate with fresh and cached sudo tickets."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from lib.fabric_auth import _ASKPASS_RUNNER, run_root


class FabricAuthorizationTests(unittest.TestCase):
    def test_optional_prompt_cannot_turn_credential_into_program_input(self):
        with tempfile.TemporaryDirectory() as directory:
            sudo = Path(directory) / "sudo"
            sudo.write_text(f"#!{sys.executable}\n" + """
import os, sys
if not os.environ.get("CACHED"):
    sys.stderr.write(sys.argv[sys.argv.index("-p") + 1])
    sys.stderr.flush()
    if sys.stdin.readline().strip() != "fixture-test":
        sys.exit(1)
os.execv(sys.executable, [sys.executable, *sys.argv[sys.argv.index("--")+2:]])
""")
            sudo.chmod(0o755)
            for cached, password, code in [("", "fixture-test", 0), ("yes", "unused-code()", 0),
                                           ("", "bad", 1)]:
                with self.subTest(cached=cached, code=code):
                    p = subprocess.run([sys.executable, "-c", _ASKPASS_RUNNER],
                                       input=json.dumps({"password": password, "program": "print('receipt')"}),
                                       text=True, capture_output=True, timeout=5,
                                       env=dict(os.environ, CACHED=cached, PATH=directory + ":" + os.environ["PATH"]))
                    self.assertEqual(p.returncode, code)
                    self.assertEqual(p.stdout.strip(), "" if code else "receipt")

    def test_credentials_never_appear_in_ssh_command_or_environment(self):
        with patch("subprocess.run") as run, patch("lib.fabric_auth.require_tailscale", return_value="tailscale"):
            run_root("account@fixture", b"print('receipt')", "private-fixture")
            args, kwargs = run.call_args
        self.assertNotIn("private-fixture", str(args))
        self.assertNotIn("env", kwargs)
        self.assertEqual(json.loads(kwargs["input"])["password"], "private-fixture")
