"""Check the actual local transaction and receipt using a small fixture build."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lib import standalone_node as node


class StandaloneRuntimeTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.base = Path(workspace.name).resolve() / "sparkwerx"
        self.enterContext(patch.object(node, "BASE", self.base))
        self.enterContext(patch.object(node, "prerequisites"))
        self.build_prereqs = self.enterContext(patch.object(node, "build_prerequisites"))
        self.enterContext(patch.object(node, "check_runtime"))

    @staticmethod
    def build(env, _work, _log):
        lib = env / "lib/libnccl.so.2"
        lib.parent.mkdir()
        lib.write_bytes(b"fixture runtime")
        (env / "sparkwerx.json").write_text(json.dumps({
            "recipe": node.RECIPE, "source_revision": node.REVISION,
            "source_sha256": node.ARCHIVE_SHA256, "library_sha256": node.digest(lib),
        }))

    def run_mode(self, mode):
        output = StringIO()
        with redirect_stdout(output):
            node.configure(mode)
        return output.getvalue()

    def test_plan_is_inert_and_apply_converges(self):
        with patch.object(node, "build", side_effect=self.build) as build:
            self.assertIn("build and activate", self.run_mode("plan"))
            self.assertFalse(self.base.exists())
            self.assertIn("activation verified", self.run_mode("apply"))
            current = node.current_release()
            self.assertIn("changes: none", self.run_mode("plan"))
            self.assertIn("changes: none", self.run_mode("apply"))
            self.assertEqual(node.current_release(), current)
            self.assertEqual(build.call_count, 1)

    def test_verified_release_remains_usable_without_a_compiler(self):
        with patch.object(node, "build", side_effect=self.build):
            self.run_mode("apply")
        self.build_prereqs.side_effect = RuntimeError("Compiler unavailable")
        self.assertEqual(json.loads(self.run_mode("status"))["status"], "no-change")
        self.assertIn("changes: none", self.run_mode("apply"))

    def test_failed_repair_preserves_previous_release(self):
        with patch.object(node, "build", side_effect=self.build):
            self.run_mode("apply")
        old = node.current_release()
        (old / "sparkwerx.json").write_text("[]")
        with patch.object(node, "build", side_effect=RuntimeError("fixture error")):
            with self.assertRaisesRegex(RuntimeError, "fixture error"):
                self.run_mode("apply")
        self.assertEqual(node.current_release(), old)
        self.assertEqual(list((self.base / "releases").iterdir()), [old])
        with patch.object(node, "build", side_effect=self.build):
            self.run_mode("apply")
        self.assertNotEqual(node.current_release(), old)
        self.assertIn("changes: none", self.run_mode("plan"))

    def test_unmanaged_activation_is_preserved(self):
        self.base.mkdir()
        foreign = self.base / "unmanaged"
        foreign.mkdir()
        (self.base / "current").symlink_to(foreign)
        with self.assertRaisesRegex(RuntimeError, "outside"):
            self.run_mode("apply")
        self.assertEqual((self.base / "current").resolve(), foreign)
