"""Exercise optional binary promotion using the public CLI and a local SSH transport."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import shlex
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from lib import qualify, standalone, standalone_node as node, transport
from lib.standalone_bundle import BUNDLE_LOADER, read_bundle
from test_onboard_plan import inventory, PILOT, SIBLING, REPO


class RuntimeBundleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch("lib.tailscale_cli.MANAGED_TAILSCALE", self.root / "uninstalled"))
        self.bundle = self.root / "bundle ; no shell expansion"
        self.library = self.bundle / "lib/libnccl.so.2"
        self.library.parent.mkdir(parents=True)
        self.license = self.bundle / "share/licenses/nccl/LICENSE.txt"
        self.license.parent.mkdir(parents=True)
        self.license.write_bytes(b"fixture license")
        header = bytearray(64)
        header[:7] = b"\x7fELF\x02\x01\x01"
        header[16:20] = b"\x03\x00\xb7\x00"
        self.library.write_bytes(header + b"\x00fake-runtime\xff\n" * 200000)
        self.manifest = {key: node.NCCL[key] for key in ("version", "revision", "archiveSha256", "cudaArch")}
        self.manifest.update(schemaVersion=1, system="aarch64-linux", soname="libnccl.so.2",
                             librarySha256=node.digest(self.library), buildRecipe="gb10-portable-v1",
                             patches=["fixture-abi-compat"])
        self.manifest_path = self.bundle / "runtime.json"
        self.write_manifest()
        self.uploads = self.root / "uploads"
        shim = self.root / "tailscale"
        shim.write_text(f"#!{sys.executable}\n" + textwrap.dedent(f"""\
            import os, shlex, sys
            from pathlib import Path
            assert len(sys.argv) == 4 and sys.argv[1] == "ssh"
            peer, command = sys.argv[2:]
            assert command in ("python3 - adoption-status", "python3 - status", {shlex.join(["python3", "-I", "-c", BUNDLE_LOADER, "apply"])!r})
            os.environ["FIXTURE_PEER"] = peer.split("@")[0]
            argv = shlex.split(command)
            os.execv(sys.executable, [sys.executable, *argv[1:]])
            """))
        shim.chmod(0o755)
        self.enterContext(patch.dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"],
                                    FIXTURE_ROOT=str(self.root)))
        real_worker = standalone.worker_source
        # Keep the wire protocol, venv creation, filesystem transaction, receipts
        # and SHA checks real. Substitute only host-specific hardware/build checks.
        fixture = textwrap.dedent("""
            BASE = Path(os.environ["FIXTURE_ROOT"]) / os.environ["FIXTURE_PEER"]
            prerequisites = lambda: None
            def build_prerequisites():
                raise RuntimeError("unexpected attempt to compile from source")
            def check_runtime(env):
                if b"bad-abi" in (env / "lib/libnccl.so.2").read_bytes():
                    raise subprocess.CalledProcessError(1, "ncclGetVersion")
            install = install_bundle
            def install_bundle(env, bundle, stream):
                with (Path(os.environ["FIXTURE_ROOT"]) / "uploads").open("a") as f:
                    print(os.environ["FIXTURE_PEER"], file=f)
                install(env, bundle, stream)
        """).encode()

        def worker(bundle=None):
            return real_worker(bundle).replace(b'if __name__ == "__main__":', fixture + b'\nif __name__ == "__main__":')
        self.enterContext(patch.object(standalone, "worker_source", side_effect=worker))
        self.main = runpy.run_path(str(REPO / "sparkwerx"))["main"]

        def inspect(peer, *_args):
            account = peer.split("@")[0]
            digest = "a" if peer == PILOT else "b"
            facts = inventory(account + "-fixture", account, digest * 64, digest * 64, "7.5", "6.17", False)
            for path in facts["interfaces"]:
                path["carrier"] = path["qsfp_port"] == 0
            return facts, None
        self.enterContext(patch.object(transport, "inspect", side_effect=inspect))
        self.qualify = self.enterContext(patch.object(qualify, "qualify", return_value=0))

    def write_manifest(self):
        self.manifest_path.write_text(json.dumps(self.manifest, sort_keys=True) + "\n")

    def run_cli(self, mode, *peers, bundle=True):
        args = ["sparkwerx", "onboard", mode]
        if bundle:
            args.extend(["--runtime-bundle", str(self.bundle)])
        output = StringIO()
        with patch.object(sys, "argv", args + list(peers)), redirect_stdout(output), redirect_stderr(output):
            return self.main(), output

    def test_public_pair_plan_and_apply_only_transfer_nodes_that_need_the_selected_bytes(self):
        code, plan = self.run_cli("--plan", PILOT, SIBLING)
        self.assertEqual(code, 0, plan.getvalue())
        self.assertIn("Configuration plan: changes", plan.getvalue())
        self.assertFalse(self.uploads.exists())
        self.assertFalse((self.root / "ada").exists())
        code, applied = self.run_cli("--apply", PILOT)
        self.assertEqual(code, 0, applied.getvalue())
        self.assertEqual(self.uploads.read_text().splitlines(), ["ada"])
        code, applied = self.run_cli("--apply", PILOT, SIBLING)
        self.assertEqual(code, 0, applied.getvalue())
        self.assertEqual(self.uploads.read_text().splitlines(), ["ada", "sam"])
        self.assertEqual(self.qualify.call_count, 1)
        for peer in ("ada", "sam"):
            env = (self.root / peer / "current").resolve(strict=True)
            receipt = json.loads((env / "sparkwerx.json").read_text())
            self.assertEqual(receipt["manifest_sha256"], node.digest(self.manifest_path))
            self.assertEqual(receipt["library_sha256"], node.digest(env / "lib/libnccl.so.2"))
            self.assertEqual(receipt["license_sha256"], node.digest(env / "NCCL-LICENSE.txt"))
        code, plan = self.run_cli("--plan", PILOT, SIBLING)
        self.assertEqual(code, 0, plan.getvalue())
        self.assertIn("Configuration plan: no-change", plan.getvalue())
        self.assertEqual(self.run_cli("--apply", SIBLING)[0], 0)
        self.assertEqual(self.run_cli("--plan", PILOT, bundle=False)[0], 0)
        self.assertEqual(self.uploads.read_text().splitlines(), ["ada", "sam"])

    def test_adoption_observes_verified_bytes_and_never_builds_a_missing_runtime(self):
        choice = standalone.ADOPT_VERIFIED
        self.assertEqual(standalone.inspect_environment(PILOT, choice), ("changes", None))
        self.assertNotEqual(standalone.configure(PILOT, "apply", choice), 0)
        self.assertFalse((self.root / "ada").exists())
        self.assertEqual(self.run_cli("--apply", PILOT)[0], 0)
        self.assertEqual(standalone.inspect_environment(PILOT, choice)[0], "no-change")
        self.assertEqual(standalone.configure(PILOT, "apply", choice), 0)
        current = (self.root / "ada/current").resolve(strict=True)
        (current / "lib/libnccl.so.2").write_bytes(b"drifted")
        self.assertNotEqual(standalone.configure(PILOT, "apply", choice), 0)
        self.assertEqual((self.root / "ada/current").resolve(strict=True), current)
        self.assertEqual(self.uploads.read_text().splitlines(), ["ada"])

    def test_local_activation_and_receipt_do_not_launch_ssh(self):
        (self.root / "tailscale").unlink()
        bundle = read_bundle(self.bundle)
        with patch.object(transport, "FACTORY_PYTHON", sys.executable), \
                patch.dict(os.environ, FIXTURE_PEER="local-box", PATH=str(self.root)):
            self.assertEqual(standalone.inspect_environment(transport.LOCAL, bundle)[0], "changes")
            self.assertEqual(standalone.configure(transport.LOCAL, "apply", bundle), 0)
            self.assertEqual(standalone.inspect_environment(transport.LOCAL, bundle)[0], "no-change")
            self.assertEqual(standalone.configure(transport.LOCAL, "apply", bundle), 0)
        self.assertEqual(self.uploads.read_text().splitlines(), ["local-box"])

    def test_concurrent_promotions_request_one_upload_under_the_install_lock(self):
        bundle = read_bundle(self.bundle)
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(standalone.configure, PILOT, "apply", bundle) for _ in range(2)]
            self.assertEqual([request.result() for request in requests], [0, 0])
        self.assertEqual(self.uploads.read_text().splitlines(), ["ada"])

    def test_valid_source_receipt_is_accepted_by_default_and_promoted_only_on_request(self):
        base = self.root / "ada"
        old = base / "releases" / "older-source"
        (old / "lib").mkdir(parents=True)
        library = old / "lib/libnccl.so.2"
        library.write_bytes(b"previous source build")
        (old / "sparkwerx.json").write_text(json.dumps({"recipe": node.RECIPE, "source_revision": node.REVISION,
            "source_sha256": node.ARCHIVE_SHA256, "library_sha256": node.digest(library)}))
        (base / "current").symlink_to(old)
        code, plan = self.run_cli("--plan", PILOT, bundle=False)
        self.assertEqual(code, 0, plan.getvalue())
        self.assertIn("Configuration plan: no-change", plan.getvalue())
        code, plan = self.run_cli("--plan", PILOT)
        self.assertIn("Configuration plan: changes", plan.getvalue())
        self.assertEqual(self.run_cli("--apply", PILOT)[0], 0)
        self.assertNotEqual((base / "current").resolve(), old)
        self.assertTrue(old.is_dir())

    def test_bad_abi_and_corrupted_transfer_preserve_the_active_venv(self):
        self.assertEqual(self.run_cli("--apply", PILOT)[0], 0)
        active = self.root / "ada/current"
        before = active.resolve(strict=True)
        self.library.write_bytes(self.library.read_bytes() + b"bad-abi")
        self.manifest["librarySha256"] = node.digest(self.library)
        self.write_manifest()
        self.assertNotEqual(self.run_cli("--apply", PILOT)[0], 0)
        self.assertEqual(active.resolve(), before)
        bundle = read_bundle(self.bundle)
        blob = self.library.read_bytes()
        self.library.write_bytes(blob[:-1] + b"x")
        self.assertNotEqual(standalone.configure(PILOT, "apply", bundle), 0)
        self.assertEqual(active.resolve(), before)
        self.assertEqual(list(before.parent.iterdir()), [before])

    def test_validate_manifest_and_actual_architecture_and_digest(self):
        for key, value in (("revision", "a" * 40), ("cudaArch", "sm_80"),
                           ("soname", "libnccl.so.1"), ("librarySha256", "0" * 64)):
            with self.subTest(field=key), patch.dict(self.manifest, {key: value}):
                self.write_manifest()
                with self.assertRaises(ValueError):
                    read_bundle(self.bundle)
        self.write_manifest()
        self.library.write_bytes(b"x" * 64)
        with self.assertRaisesRegex(ValueError, "AArch64 ELF"):
            read_bundle(self.bundle)

    def test_changed_producer_metadata_marks_same_library_as_a_different_selection(self):
        self.assertEqual(self.run_cli("--apply", PILOT)[0], 0)
        self.manifest["patches"].append("another-patch")
        self.write_manifest()
        code, plan = self.run_cli("--plan", PILOT)
        self.assertEqual(code, 0, plan.getvalue())
        self.assertIn("Configuration plan: changes", plan.getvalue())
        self.assertEqual(self.uploads.read_text().splitlines(), ["ada"])


if __name__ == "__main__":
    unittest.main()
