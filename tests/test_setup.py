"""Exercise the public role wizard using isolated node homes and synthetic hardware."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import hashlib
import json
import os
from pathlib import Path
import pwd
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

from lib import setup_artifacts, standalone
from lib.release import NCCL
from lib.standalone_bundle import RuntimeBundle


ROOT = Path(__file__).resolve().parents[1]
SPARKWERX = str(ROOT / "sparkwerx")
LOCAL = "local"
FIRST = "ada@first.example.test"
JOIN = "sam@joining.example.test"
FLEET = "operator@controller.example.test"


def hardware(endpoint, index):
    account, hostname = endpoint.split("@")
    return {
        "account": account, "hostname": hostname, "model": "NVIDIA DGX Spark",
        "architecture": "aarch64", "dgx_release": "7.6.0", "kernel": "6.17.0",
        "gpu": "NVIDIA GB10", "gpu_digest": str(index) * 64, "boot_digest": str(index + 2) * 64,
        "nix": True, "ordinary_ipv4_default": True,
        "interfaces": [
            {"qsfp_port": 0, "pci_bdf": f"{domain}:01:00.0", "name": f"fab{path}",
             "roce": f"mlx5_{path}", "carrier": True, "speed_mbps": 200000, "mtu": 1500, "ipv4": []}
            for path, domain in enumerate(("0000", "0002"))
        ],
    }


def snapshot(directory):
    """Capture directories as well as files to detect writes from a preview."""
    return {p.relative_to(directory): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in directory.rglob("*")}


inspect_unrealized_runtime = standalone.inspect_environment


class Terminal(StringIO):
    def isatty(self):
        return True


class SetupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.homes = {}
        for endpoint in (FIRST, JOIN, FLEET):
            home = self.root / endpoint.split("@")[0]
            home.mkdir()
            self.homes[endpoint] = home
        self.facts = {FIRST: hardware(FIRST, 1), JOIN: hardware(JOIN, 2)}
        self.gids = {FIRST: "8" * 64, JOIN: "9" * 64}
        self.local = FIRST
        self.on_spark = True
        self.denied = set()
        self.aliases = {}
        self.fail_collective = False
        self.fail_gpu = False
        self.fail_accept = None
        self.events = []
        self.ready_runtimes = set()
        self.runtime_fingerprints = {FIRST: "f" * 64, JOIN: "f" * 64}
        self.provider_roles = set()
        self.actual_providers = False
        self.management = {"status": "no-change", "ownership": "existing", "message": "verified"}
        self.management_repair = None
        self.store = self.root / "store"
        self.package = self.store / ("0" * 32 + "-nccl-portable")
        self.nix = self.root / "nix"
        self.nix.touch()
        self.make_bundle(self.package)
        self.artifact_visible = True
        self.fail_build = False
        self.refresh_build = False
        self.artifact_links = []
        self.roots_at_acceptance = []
        self.artifact_calls = []
        self.runtime_choices = []
        self.installed_manifests = {}
        self.nix_error = None

    def make_bundle(self, directory, payload=b"fixture"):
        library = directory / "lib/libnccl.so.2"
        license = directory / "share/licenses/nccl/LICENSE.txt"
        library.parent.mkdir(parents=True, exist_ok=True)
        license.parent.mkdir(parents=True, exist_ok=True)
        header = bytearray(64)
        header[:7] = b"\x7fELF\x02\x01\x01"
        header[16:20] = b"\x03\x00\xb7\x00"
        library.write_bytes(header + payload)
        license.write_bytes(b"fixture license")
        manifest = {k: NCCL[k] for k in ("version", "revision", "archiveSha256", "cudaArch")}
        manifest.update(schemaVersion=1, system="aarch64-linux", soname="libnccl.so.2",
                        librarySha256=hashlib.sha256(library.read_bytes()).hexdigest())
        (directory / "runtime.json").write_text(json.dumps(manifest))

    def nix_command(self, args, **kwargs):
        self.assertEqual(args[0], self.nix)
        self.assertIn("--no-update-lock-file", args)
        self.assertIn("--no-write-lock-file", args)
        release = setup_artifacts.reference("nccl-portable")
        if args[3] == "eval":
            self.assertIn("--offline", args)
            self.assertEqual(args[-1], release + ".outPath")
            self.artifact_calls.append("eval")
            return subprocess.CompletedProcess(args, 0 if self.artifact_visible else 1, str(self.package))
        self.assertEqual(args[3], "build")
        self.assertTrue(kwargs["check"])
        self.assertEqual(args[-1], release)
        self.artifact_calls.append("build")
        if self.fail_build:
            raise subprocess.CalledProcessError(1, args)
        if self.refresh_build:
            self.make_bundle(self.package, b"different selected bytes")
        link = Path(args[args.index("--out-link") + 1])
        link.symlink_to(self.package)
        self.artifact_links.append(link)
        self.artifact_visible = True
        return subprocess.CompletedProcess(args, 0)

    def inspect_nix(self):
        self.events.append(("inspect-nix", self.local))
        if self.nix_error:
            raise ValueError(self.nix_error)
        return "current", "Pinned Nix available."

    def ensure_nix(self):
        self.events.append(("ensure-nix", self.local))
        return int(bool(self.nix_error))

    def env(self, endpoint):
        home = self.homes[endpoint]
        return {"HOME": str(home), "XDG_STATE_HOME": str(home / "state"),
                "XDG_DATA_HOME": str(home / "data"), "XDG_CONFIG_HOME": str(home / "config"),
                "XDG_CACHE_HOME": str(home / "cache"), "USER": endpoint.split("@")[0],
                "LOGNAME": endpoint.split("@")[0]}

    def endpoint(self, target):
        return self.local if target == LOCAL else self.aliases.get(target, target)

    def inspect(self, target, _program, port=None, existing=False):
        self.events.append(("inspect", target))
        endpoint = self.endpoint(target)
        if target in self.denied:
            return None, "SSH inspection failed; check peer access and remote Python 3"
        facts = deepcopy(self.facts[endpoint])
        facts["account"] = pwd.getpwuid(os.geteuid()).pw_name if target == LOCAL else target.split("@")[0]
        return facts, None

    def configure(self, target, mode, bundle=None):
        self.events.append(("runtime", target, mode))
        self.assertEqual(mode, "apply")
        endpoint = self.endpoint(target)
        if bundle is standalone.ADOPT_VERIFIED:
            self.assertIn(endpoint, self.ready_runtimes)
        else:
            self.ready_runtimes.add(endpoint)
            if isinstance(bundle, RuntimeBundle):
                self.installed_manifests[endpoint] = bundle.spec["manifest_sha256"]
        self.runtime_choices.append((target, bundle, any(link.exists() for link in self.artifact_links)))
        return 0

    def runtime(self, target, bundle=None):
        self.events.append(("inspect-runtime", target))
        endpoint = self.endpoint(target)
        if bundle is standalone.PENDING_PORTABLE:
            return inspect_unrealized_runtime(target, bundle)
        if endpoint in self.ready_runtimes and (not isinstance(bundle, RuntimeBundle)
                or self.installed_manifests.get(endpoint) == bundle.spec["manifest_sha256"]):
            return "no-change", self.runtime_fingerprints[endpoint]
        return "changes", None

    def apply_provider(self, role, *, cluster_only=False, invalidate_readiness=None, sudo_preference=None):
        self.events.append(("cluster-provider" if cluster_only else "provider", role))
        if not cluster_only:
            self.provider_roles.add((self.local, role))
        return 0

    def provider_plan(self, role, *, cluster_only=False, sudo_preference=None):
        if cluster_only:
            self.events.append(("plan-cluster-provider", role))
            return "no-change"
        self.events.append(("plan-provider", role))
        return "no-change" if (self.local, role) in self.provider_roles else "changes"

    def qualify(self, targets, endpoints=None, on_success=None):
        self.events.append(("qualify", tuple(targets)))
        if len(targets) == 1:
            self.assertIsNone(endpoints)
            return int(self.fail_gpu)
        self.assertEqual(len(endpoints), 2)
        if self.fail_collective:
            return 1
        ranks = [
            {"rank": rank, "gpu": self.facts[self.endpoint(target)]["gpu_digest"],
             "verified_elements": 64, "bytes": 256, "iterations": 2, "transport": "NET/IB",
             "roce_tx_rx_bytes": {row["roce"]: [1024, 1024] for row in paths},
             "nccl_version": 22900, "seconds": 0.1, "roce_version": 1,
             "gid_index": 0 if self.endpoint(target) == FIRST else 1,
             "gid_fingerprint": self.gids[self.endpoint(target)]}
            for rank, (target, paths) in enumerate(zip(targets, endpoints))
        ]
        if on_success is not None:
            on_success(ranks)
        return 0

    def survey_gids(self, targets, endpoints, selections):
        self.events.append(("survey", tuple(targets)))
        self.assertEqual(selections, [(1, 0 if self.endpoint(target) == FIRST else 1) for target in targets])
        return [self.gids[self.endpoint(target)] for target in targets]

    def state(self, endpoint):
        path = self.homes[endpoint] / "state/sparkwerx/setup.json"
        return json.loads(path.read_text()) if path.is_file() else None

    def patch_boundaries(self, stack):
        # Every actual provider command, local hardware probe and SSH process must have a fixture.
        stack.enter_context(patch("subprocess.Popen", side_effect=AssertionError("unexpected process")))
        stack.enter_context(patch("lib.setup_artifacts.NIX", self.nix))
        stack.enter_context(patch("lib.setup_artifacts.STORE", self.store))
        stack.enter_context(patch("subprocess.run", side_effect=self.nix_command))
        stack.enter_context(patch("lib.setup_runtime.userland.inspect_runtime", side_effect=self.inspect_nix))
        stack.enter_context(patch("lib.setup_runtime.userland.ensure_nix", side_effect=self.ensure_nix))
        stack.enter_context(patch("lib.transport.inspect", side_effect=self.inspect))
        stack.enter_context(patch("lib.standalone.inspect_environment", side_effect=self.runtime))
        stack.enter_context(patch("lib.standalone.configure", side_effect=self.configure))
        stack.enter_context(patch("lib.qualify.qualify", side_effect=self.qualify))
        stack.enter_context(patch("lib.qualify.survey_gid_fingerprints", side_effect=self.survey_gids))
        if self.actual_providers:
            self.patch_provider_system_calls(stack)
        else:
            stack.enter_context(patch("lib.setup_providers.plan", side_effect=self.provider_plan))
            stack.enter_context(patch("lib.setup_providers.apply", side_effect=self.apply_provider))
        stack.enter_context(patch("lib.setup_state.request", side_effect=self.state_request))

    def patch_provider_system_calls(self, stack):
        # Use the actual provider plan, Account ownership and launcher collision checks.
        # Substitute only the OS login and host providers that would install software.
        from nix.userland import manage
        account = SimpleNamespace(pw_name=self.local.split("@")[0], pw_dir=str(self.homes[self.local]))
        stack.enter_context(patch.dict(os.environ, NIX_STATE_DIR=str(self.root / "nix-state")))
        stack.enter_context(patch.object(manage, "pwd", SimpleNamespace(getpwuid=lambda uid: account)))
        stack.enter_context(patch("lib.management_local.inspect", side_effect=lambda: self.management.copy()))
        stack.enter_context(patch("lib.management_local.apply", side_effect=self.repair_management))
        for provider in ("lib.setup_firmware", "lib.desktop_policy", "lib.setup_sessions"):
            stack.enter_context(patch(provider + ".plan", return_value="changes"))
        for provider in ("lib.setup_firmware", "nix.userland.provider", "lib.desktop_policy", "lib.setup_sessions"):
            stack.enter_context(patch(provider + ".apply", side_effect=lambda p=provider: self.provider_step(p)))

    def provider_step(self, provider):
        self.events.append(("apply-step", provider))
        return 0

    def repair_management(self):
        self.events.append(("repair-management", self.state(self.local)["ready"]))
        return self.management_repair.copy()

    def membership(self, authorized_peer=None):
        from lib.setup import membership_observation
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, self.env(self.local)))
            stack.enter_context(redirect_stdout(StringIO()))
            self.patch_boundaries(stack)
            return membership_observation(authorized_peer)

    def run_cli(self, *args, answers=None):
        output = StringIO()
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, self.env(self.local)))
            stack.enter_context(patch.object(sys, "argv", [SPARKWERX, *args]))
            stack.enter_context(patch.object(sys, "stdin", Terminal() if answers is not None else StringIO()))
            stack.enter_context(redirect_stdout(output))
            stack.enter_context(redirect_stderr(output))
            self.patch_boundaries(stack)
            stack.enter_context(patch("lib.commission.on_local_spark", return_value=self.on_spark))
            if answers is not None:
                responses = iter(answers)

                def answer(prompt=""):
                    self.events.append(("prompt", output.getvalue() + prompt))
                    return next(responses)

                stack.enter_context(patch("builtins.input", side_effect=answer))
            try:
                main = runpy.run_path(SPARKWERX)["main"]
                result = main()
            except SystemExit as outcome:
                result = outcome.code
        return result, output.getvalue()

    def state_request(self, target, operation, **parameters):
        from lib import setup_state
        self.events.append(("state", target, operation))
        if operation == "accept":
            self.roots_at_acceptance.append(any(link.exists() for link in self.artifact_links))
        endpoint = self.endpoint(target)
        if target in self.denied or (operation == "accept" and target == self.fail_accept):
            raise RuntimeError("Unable to read the setup state response from the endpoint.")
        with patch.dict(os.environ, self.env(endpoint)):
            # Exercise the same account state and identity checks as the streamed target worker.
            identity = ("NVIDIA GB10", self.facts[endpoint]["gpu_digest"])
            with patch.object(setup_state, "gpu_identity", return_value=identity):
                return setup_state._dispatch(operation, parameters)

    def first(self):
        self.local = FIRST
        code, output = self.run_cli("setup", "--apply", "--role", "first", "--cluster", "render-lab")
        self.assertEqual(code, 0, output)
        return self.state(FIRST)

    def request_join(self, selector):
        self.local = JOIN
        return self.run_cli("setup", "--apply", "--role", "join", "--cluster", selector, "--peer", FIRST)

    def stage_assisted_join(self, cluster=None):
        first = self.first()
        self.denied.add(FIRST)
        _, output = self.request_join(cluster or first["cluster"])
        self.assertIn("cluster join", output)
        self.denied.remove(FIRST)
        return first

    def assisted(self, action):
        self.local = FLEET
        return self.run_cli("cluster", "join", f"--{action}", FIRST, JOIN)

    def ready_cluster_pair(self):
        scope = ("--cluster-only", "--runtime-bundle", str(self.package))
        code, output = self.run_cli("setup", "--apply", "--role", "first", *scope)
        self.assertEqual(code, 0, output)
        first = self.state(FIRST)
        self.local = JOIN
        code, output = self.run_cli("setup", "--apply", "--role", "join", "--cluster", first["cluster"],
                                    "--peer", FIRST, *scope)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.state(FIRST)["proof"], self.state(JOIN)["proof"])
        self.assertEqual([self.state(p)["ready_scope"] for p in (FIRST, JOIN)], ["cluster-only"] * 2)
        self.assert_pair_plan("no-change")
        self.local = FIRST

    def assert_pair_plan(self, expected):
        code, output = self.assisted("plan")
        self.assertEqual(code, 0, output)
        self.assertIn("Join plan: " + expected, output)
        return output

    def occupy_launcher(self):
        path = self.homes[FIRST] / ".local/share/applications/chatgpt.desktop"
        path.parent.mkdir(parents=True)
        path.write_text("[Desktop Entry]\nName=Existing installation\n")
        return path

    def test_unrelated_launcher_refusal_preserves_both_records_and_full_retry_proves_scope(self):
        self.ready_cluster_pair()
        self.actual_providers = True
        launcher = self.occupy_launcher()
        before = {peer: self.state(peer) for peer in (FIRST, JOIN)}
        receipts = {peer: snapshot(self.homes[peer] / "state") for peer in before}
        self.events.clear()
        code, output = self.run_cli("setup", "--apply")
        self.assertNotEqual(code, 0)
        self.assertIn("An existing account file occupies .local/share/applications/chatgpt.desktop", output)
        self.assertIn("Local setup plan: insufficient", output)
        self.assertFalse(any(row[0] in ("apply-step", "ensure-nix", "repair-management", "runtime", "qualify")
                             for row in self.events))
        self.assertEqual({peer: snapshot(self.homes[peer] / "state") for peer in before}, receipts)
        self.assert_pair_plan("no-change")
        self.assertEqual({peer: self.state(peer) for peer in before}, before)

        self.local = FIRST
        launcher.rename(launcher.with_suffix(".previous"))
        code, output = self.run_cli("setup", "--apply")
        self.assertEqual(code, 0, output)
        self.assertIn(("apply-step", "nix.userland.provider"), self.events)
        self.assertIn(("qualify", (LOCAL,)), self.events)
        self.assertEqual(self.state(FIRST), {**before[FIRST], "ready_scope": "full"})
        self.assertEqual(snapshot(self.homes[JOIN] / "state"), receipts[JOIN])
        self.assert_pair_plan("no-change")

    def test_candidate_bundle_change_is_distinct_from_installed_runtime_drift_at_refusal(self):
        self.ready_cluster_pair()
        self.actual_providers = True
        self.occupy_launcher()
        before = self.state(FIRST)
        other = self.root / "different-output"
        self.make_bundle(other, b"new candidate")
        code, output = self.run_cli("setup", "--apply", "--runtime-bundle", str(other))
        self.assertNotEqual(code, 0)
        self.assertIn("An existing account file occupies", output)
        self.assertEqual(self.state(FIRST), before)
        self.assert_pair_plan("no-change")

    def test_cluster_management_repair_revokes_readiness_before_attempt_and_needs_local_verification(self):
        self.ready_cluster_pair()
        self.actual_providers = True
        sibling = self.state(JOIN)
        self.management.update(status="changes", message="repair required")
        self.management_repair = dict(self.management, status="insufficient", message="enrollment failed")
        code, output = self.run_cli("setup", "--apply")
        self.assertNotEqual(code, 0, output)
        self.assertIn(("repair-management", False), self.events)
        self.assertFalse(self.state(FIRST)["ready"])
        self.assertEqual(self.state(JOIN), sibling)
        self.management.update(status="no-change", message="restored")
        code, output = self.assisted("plan")
        self.assertNotEqual(code, 0, output)
        self.assertNotIn("Join plan: no-change", output)
        self.local = FIRST
        code, output = self.run_cli("setup", "--cluster-only", "--apply")
        self.assertEqual(code, 0, output)
        self.assertTrue(self.state(FIRST)["ready"])
        self.assert_pair_plan("no-change")

    def test_failed_joiner_gpu_check_cannot_reuse_the_previous_collective_as_ready(self):
        self.ready_cluster_pair()
        before = self.state(FIRST)
        self.local = JOIN
        self.fail_gpu = True
        code, output = self.run_cli("setup", "--apply")
        self.assertNotEqual(code, 0, output)
        self.assertFalse(self.state(JOIN)["ready"])
        self.assertEqual(self.state(JOIN)["proof"], before["proof"])
        self.assertEqual(self.state(FIRST), before)
        self.assert_pair_plan("changes")
        self.fail_gpu = False
        # A workstation collective cannot substitute for an unready local role.
        code, output = self.assisted("apply")
        self.assertNotEqual(code, 0, output)
        self.assertIn("local management and GPU checks", output)
        self.local = JOIN
        code, output = self.run_cli("setup", "--apply")
        self.assertEqual(code, 0, output)
        self.assertTrue(self.state(JOIN)["ready"])
        self.assert_pair_plan("no-change")

    def test_stale_boot_or_installed_runtime_during_refusal_requires_new_local_and_pair_proof(self):
        self.ready_cluster_pair()
        self.actual_providers = True
        self.occupy_launcher()
        for fact in ("boot", "runtime"):
            with self.subTest(drift=fact):
                self.local = FIRST
                first, joining = self.state(FIRST), self.state(JOIN)
                if fact == "boot":
                    self.facts[FIRST]["boot_digest"] = "d" * 64
                else:
                    self.runtime_fingerprints[FIRST] = "c" * 64
                code, output = self.run_cli("setup", "--apply")
                self.assertNotEqual(code, 0)
                self.assertIn("An existing account file occupies", output)
                self.assertFalse(self.state(FIRST)["ready"])
                self.assertEqual(self.state(FIRST)["proof"], first["proof"])
                self.assertEqual(self.state(JOIN), joining)
                code, output = self.assisted("plan")
                self.assertNotEqual(code, 0, output)
                self.local = FIRST
                code, output = self.run_cli("setup", "--cluster-only", "--apply")
                self.assertEqual(code, 0, output)
                self.assertTrue(self.state(FIRST)["ready"])
                self.assert_pair_plan("changes")
                code, output = self.assisted("apply")
                self.assertEqual(code, 0, output)
                self.assertNotEqual(self.state(FIRST)["proof"], first["proof"])
                self.assertEqual(self.state(FIRST)["proof"], self.state(JOIN)["proof"])
                self.assert_pair_plan("no-change")

    def test_factory_plan_uses_offline_selection_and_apply_retains_exact_output_through_both_members(self):
        self.artifact_visible = False
        before = snapshot(self.root)
        code, output = self.run_cli("setup", "--plan", "--role", "first")
        self.assertEqual(code, 0, output)
        self.assertIn("realize #nccl-portable on apply", output)
        self.assertEqual(self.artifact_calls, ["eval"])
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual(self.runtime_choices, [])
        first = self.first()
        self.artifact_calls.clear()
        self.runtime_choices.clear()
        code, output = self.request_join(first["cluster"])
        self.assertEqual(code, 0, output)
        self.assertEqual(self.artifact_calls, ["eval", "build"])
        self.assertEqual([row[0] for row in self.runtime_choices], [LOCAL, LOCAL, FIRST])
        for _, bundle, rooted in self.runtime_choices:
            self.assertTrue(rooted)
            self.assertEqual(bundle.library, self.package / "lib/libnccl.so.2")
        self.assertEqual(self.roots_at_acceptance, [True, True])
        self.assertTrue(all(not link.exists() for link in self.artifact_links))
        self.artifact_calls.clear()
        code, output = self.run_cli("setup", "--plan")
        self.assertEqual(code, 0, output)
        self.assertIn("Join plan: no-change", output)
        self.assertEqual(self.artifact_calls, ["eval"])

    def test_explicit_bytes_override_flake_then_default_detects_release_drift(self):
        explicit = self.root / "explicit"
        self.make_bundle(explicit, b"explicit selected bytes")
        code, output = self.run_cli("setup", "--apply", "--role", "standalone", "--runtime-bundle", str(explicit))
        self.assertEqual(code, 0, output)
        self.assertEqual(self.artifact_calls, [])
        target, bundle, rooted = self.runtime_choices[-1]
        self.assertEqual((target, bundle.library, rooted), (LOCAL, explicit / "lib/libnccl.so.2", False))
        code, output = self.run_cli("setup", "--plan")
        self.assertEqual(code, 0, output)
        self.assertIn("Local setup plan: changes", output)
        self.fail_build = True
        before = dict(self.installed_manifests)
        code, output = self.run_cli("setup", "--apply")
        self.assertEqual(code, 1, output)
        self.assertIn("Could not realize and validate #nccl-portable", output)
        self.assertFalse(self.state(FIRST)["ready"])
        self.assertEqual(self.installed_manifests, before)
        self.assertEqual(len(self.runtime_choices), 1)
        self.fail_build = False
        code, output = self.run_cli("setup", "--apply")
        self.assertEqual(code, 0, output)
        self.assertNotEqual(self.installed_manifests, before)
        self.assertTrue(self.state(FIRST)["ready"])

    def test_changed_output_between_preview_and_activation_holds_without_fallback(self):
        self.refresh_build = True
        code, output = self.run_cli("setup", "--apply", "--role", "standalone")
        self.assertEqual(code, 1, output)
        self.assertIn("changed since preview", output)
        self.assertEqual(self.runtime_choices, [])
        self.assertFalse(self.state(FIRST)["ready"])
        self.assertFalse(self.artifact_links[-1].exists())

    def test_cluster_only_mixed_pair_acquires_only_the_missing_runtime(self):
        self.ready_runtimes.add(FIRST)
        self.nix_error = "unsupported existing Nix"
        code, output = self.run_cli("setup", "--cluster-only", "--apply", "--role", "first")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.artifact_calls, [])
        self.assertFalse(any(e[0] in ("inspect-nix", "ensure-nix") for e in self.events))
        self.local = JOIN
        args = ("--role", "join", "--peer", FIRST, "--cluster", self.state(FIRST)["cluster"], "--cluster-only")
        code, output = self.run_cli("setup", "--plan", *args)
        self.assertEqual(code, 1, output)
        self.assertIn("--runtime-bundle", output)
        self.assertEqual(self.artifact_calls, [])
        self.nix_error = None
        self.runtime_choices.clear()
        code, output = self.run_cli("setup", "--apply", *args)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.artifact_calls, ["eval", "build"])
        self.assertIn(("ensure-nix", JOIN), self.events)
        for peer, bundle, rooted in self.runtime_choices:
            self.assertTrue(rooted)
            if peer == FIRST:
                self.assertIs(bundle, standalone.ADOPT_VERIFIED)
            else:
                self.assertIsInstance(bundle, RuntimeBundle)
        self.assertEqual(self.state(FIRST)["proof"], self.state(JOIN)["proof"])
        self.artifact_calls.clear()
        self.events.clear()
        code, output = self.run_cli("setup", "--cluster-only", "--plan")
        self.assertEqual(code, 0, output)
        self.assertIn("Join plan: no-change", output)
        self.assertEqual(self.artifact_calls, [])
        self.assertFalse(any(e[0] in ("inspect-nix", "ensure-nix") for e in self.events))

    def test_missing_peer_runtime_with_cable_down_does_not_bootstrap_the_joining_spark(self):
        self.ready_runtimes.update((FIRST, JOIN))
        code, output = self.run_cli("setup", "--cluster-only", "--apply", "--role", "first")
        self.assertEqual(code, 0, output)
        self.ready_runtimes.remove(FIRST)
        for facts in self.facts.values():
            for row in facts["interfaces"]:
                row["carrier"] = False
        self.local = JOIN
        code, output = self.run_cli("setup", "--cluster-only", "--apply", "--role", "join", "--peer", FIRST,
                                    "--cluster", self.state(FIRST)["cluster"])
        self.assertEqual(code, 1, output)
        self.assertIn("disconnected", output)
        self.assertEqual(self.artifact_calls, [])
        self.assertFalse(any(e[0] in ("inspect-nix", "ensure-nix") for e in self.events))
        self.assertIsNone(self.state(JOIN)["proof"])

    def test_first_plan_on_a_prepared_runtime_leaves_pristine_node_untouched(self):
        self.ready_runtimes.add(FIRST)
        self.provider_roles.add((FIRST, "first"))
        original = snapshot(self.root)
        code, output = self.run_cli("setup", "--plan", "--role", "first", "--cluster", "render-lab")
        self.assertEqual(code, 0, output)
        self.assertIn("changes", output.lower())
        self.assertEqual(snapshot(self.root), original)
        self.assertFalse(any(event[0] in ("runtime", "provider", "qualify") for event in self.events))

    def test_bare_wizard_prompts_for_role_first_and_decline_leaves_no_writes(self):
        original = snapshot(self.root)
        self.run_cli(answers=["standalone", "n"])
        self.assertEqual(self.events[0][0], "prompt")
        prompt = self.events[0][1].lower()
        for role in ("standalone", "first", "join"):
            self.assertIn(role, prompt)
        prompts = [event[1] for event in self.events if event[0] == "prompt"]
        self.assertGreaterEqual(len(prompts), 2)
        self.assertRegex(prompts[-1].lower(), r"apply|confirm|proceed|continue")
        self.assertFalse(any(event[0] in ("runtime", "provider", "qualify") for event in self.events))
        self.assertEqual(snapshot(self.root), original)

    def test_bare_workstation_displays_fleet_commands_without_starting_local_setup(self):
        self.local = FLEET
        self.on_spark = False
        original = snapshot(self.root)
        code, output = self.run_cli(answers=[])
        self.assertEqual(code, 0, output)
        commands = ("./sparkwerx setup", "./sparkwerx management handoff", "./sparkwerx management verify",
                    "./sparkwerx onboard --plan", "./sparkwerx onboard --apply",
                    "./sparkwerx qualify", "./sparkwerx cluster join --plan")
        positions = [output.index(command) for command in commands]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(self.events, [])
        self.assertEqual(snapshot(self.root), original)

    def test_standalone_grows_to_first_locally_and_reuses_cluster_identity(self):
        code, output = self.run_cli("setup", "--apply", "--role", "standalone")
        self.assertEqual(code, 0, output)
        stand = self.state(FIRST)
        self.assertEqual(stand["role"], "standalone")
        self.assertTrue(stand["ready"])
        self.assertIsNone(stand["cluster"])
        original = snapshot(self.root)
        code, output = self.run_cli("setup", "--plan")
        self.assertEqual(code, 0, output)
        self.assertIn("local setup plan: no-change", output.lower())
        self.assertEqual(snapshot(self.root), original)
        first = self.first()
        self.assertEqual(first["role"], "first")
        self.assertEqual(first["name"], "render-lab")
        self.assertTrue(first["ready"])
        self.assertEqual(str(UUID(first["cluster"])), first["cluster"])
        self.assertIsNone(first["partner"])
        self.assertIsNone(first["proof"])
        self.assertEqual(self.first()["cluster"], first["cluster"])
        self.assertIn(("provider", "first"), self.events)
        self.assertIn(("runtime", LOCAL, "apply"), self.events)
        self.assertIn(("qualify", (LOCAL,)), self.events)
        for event in self.events:
            if event[0] in ("runtime", "inspect-runtime", "inspect"):
                self.assertEqual(event[1], LOCAL)
            if event[0] == "qualify":
                self.assertEqual(event[1], (LOCAL,))

    def test_cluster_only_extends_standalone_joins_through_fleet_and_returns_to_full(self):
        self.ready_runtimes.update((FIRST, JOIN))
        code, output = self.run_cli("setup", "--cluster-only", "--apply", "--role", "standalone")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.state(FIRST)["ready_scope"], "cluster-only")
        code, output = self.run_cli("setup", "--cluster-only", "--apply", "--role", "first", "--cluster", "staging")
        self.assertEqual(code, 0, output)
        first = self.state(FIRST)
        handoff = f"{first['cluster']}/{first['gpu']}/{first['port']}"
        self.local = JOIN
        self.denied.add(FIRST)
        code, output = self.run_cli("setup", "--cluster-only", "--apply", "--role", "join",
                                    "--peer", FIRST, "--cluster", handoff)
        self.assertEqual(code, 1, output)
        self.assertIn("cluster join --plan", output)
        self.assertEqual(self.state(JOIN)["ready_scope"], "cluster-only")
        self.denied.remove(FIRST)
        code, output = self.assisted("apply")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.state(FIRST)["proof"], self.state(JOIN)["proof"])
        self.assertFalse(any(e[0] == "provider" for e in self.events))

        self.local = FIRST
        # Even already-converged full providers still need completion recorded.
        self.provider_roles.add((FIRST, "first"))
        code, output = self.run_cli("setup", "--plan")
        self.assertEqual(code, 0, output)
        self.assertIn("Previously verified setup scope: cluster-only", output)
        self.assertIn("Local setup plan: changes", output)
        self.assertEqual(self.state(FIRST)["ready_scope"], "cluster-only")
        code, output = self.run_cli("setup", "--apply")
        self.assertEqual(code, 0, output)
        self.assertIn(("provider", "first"), self.events)
        self.assertEqual(self.state(FIRST)["ready_scope"], "full")
        self.assertEqual(self.state(FIRST)["cluster"], first["cluster"])
        code, output = self.run_cli("setup", "--cluster-only", "--apply")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.state(FIRST)["ready_scope"], "full")
        code, output = self.run_cli("setup", "--plan")
        self.assertEqual(code, 0, output)
        self.assertIn("Local setup plan: no-change", output)

    def test_failed_local_gpu_check_does_not_mark_the_first_ready(self):
        self.fail_gpu = True
        code, _ = self.run_cli("setup", "--apply", "--role", "first", "--cluster", "render-lab")
        self.assertNotEqual(code, 0)
        first = self.state(FIRST)
        self.assertFalse(first and first["ready"])
        self.assertNotIn(("state", FIRST, "accept"), self.events)

    def test_failed_promotion_cannot_advertise_a_ready_first_role(self):
        code, output = self.run_cli("setup", "--apply", "--role", "standalone")
        self.assertEqual(code, 0, output)
        self.fail_gpu = True
        code, _ = self.run_cli("setup", "--apply", "--role", "first", "--cluster", "render-lab")
        self.assertNotEqual(code, 0)
        persisted = self.state(FIRST)
        self.assertFalse(persisted["role"] == "first" and persisted["ready"])

    def test_failed_recheck_on_a_ready_first_requires_a_new_local_baseline(self):
        first = self.first()
        self.fail_gpu = True
        code, _ = self.run_cli("setup", "--apply")
        self.assertNotEqual(code, 0)
        self.assertEqual(self.state(FIRST)["cluster"], first["cluster"])
        self.assertFalse(self.state(FIRST)["ready"])
        original = snapshot(self.root)
        code, output = self.run_cli("setup", "--plan")
        self.assertEqual(code, 0, output)
        self.assertIn("local setup plan: changes", output.lower())
        self.assertEqual(snapshot(self.root), original)

    def test_join_finishes_its_local_baseline_when_first_login_is_denied(self):
        first = self.first()
        self.events.clear()
        self.denied.add(FIRST)
        _, output = self.request_join(first["cluster"])
        join = self.state(JOIN)
        self.assertEqual((join["role"], join["cluster"], join["peer"]), ("join", first["cluster"], FIRST))
        self.assertTrue(join["ready"])
        self.assertIsNone(join["proof"])
        self.assertIn("cluster join", output)
        self.assertIn(FIRST, output)
        self.assertIn(("qualify", (LOCAL,)), self.events)
        self.assertFalse(any(event[0] == "qualify" and len(event[1]) == 2 for event in self.events))
        self.assertEqual(self.state(FIRST), first)

    def test_assisted_join_requires_fresh_qualification_before_accepting_both_members(self):
        self.stage_assisted_join()
        self.events.clear()
        original = snapshot(self.root)
        code, output = self.assisted("plan")
        self.assertEqual(code, 0, output)
        self.assertEqual(snapshot(self.root), original)
        self.assertFalse(any(event[0] == "qualify" or event[-1] == "accept" for event in self.events))
        self.fail_collective = True
        code, _ = self.assisted("apply")
        self.assertNotEqual(code, 0)
        for endpoint in (FIRST, JOIN):
            self.assertIsNone(self.state(endpoint)["proof"])
        self.assertFalse(any(event[-1] == "accept" for event in self.events))
        self.fail_collective = False
        self.events.clear()
        code, output = self.assisted("apply")
        self.assertEqual(code, 0, output)
        collective = self.events.index(("qualify", (FIRST, JOIN)))
        for endpoint, partner in ((FIRST, JOIN), (JOIN, FIRST)):
            accepted = self.state(endpoint)
            self.assertEqual(accepted["partner"], self.facts[partner]["gpu_digest"])
            self.assertRegex(accepted["proof"], "^[a-f0-9]{64}$")
            self.assertGreater(self.events.index(("state", endpoint, "accept")), collective)

    def test_interrupted_second_acceptance_is_pending_and_reconciles_on_retry(self):
        self.stage_assisted_join()
        self.fail_accept = JOIN
        code, output = self.assisted("apply")
        self.assertNotEqual(code, 0)
        self.assertIn("incomplete", output.lower())
        self.assertIsNotNone(self.state(FIRST)["proof"])
        self.assertIsNone(self.state(JOIN)["proof"])
        code, output = self.assisted("plan")
        self.assertEqual(code, 0, output)
        self.assertIn("join plan: changes", output.lower())
        self.fail_accept = None
        code, output = self.assisted("apply")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.state(FIRST)["proof"], self.state(JOIN)["proof"])
        original = snapshot(self.root)
        code, output = self.assisted("plan")
        self.assertEqual(code, 0, output)
        self.assertIn("join plan: no-change", output.lower())
        self.assertEqual(snapshot(self.root), original)
        self.local = JOIN
        code, output = self.run_cli("setup", "--plan")
        self.assertEqual(code, 0, output)
        self.assertIn("join plan: no-change", output.lower())
        self.assertEqual(snapshot(self.root), original)

    def test_new_fleet_qualification_after_reboot_does_not_renew_old_role_receipts(self):
        self.stage_assisted_join()
        code, output = self.assisted("apply")
        self.assertEqual(code, 0, output)
        previous = self.state(FIRST)["proof"]
        self.facts[JOIN]["boot_digest"] = "c" * 64
        # Generic fleet onboarding records current pair evidence on the workstation.
        code, output = self.run_cli("onboard", "--apply", FIRST, JOIN)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.state(JOIN)["proof"], previous)
        self.assertEqual(self.state(FIRST)["proof"], previous)
        code, output = self.assisted("plan")
        self.assertEqual(code, 0, output)
        self.assertIn("join plan: changes", output.lower())
        self.assertIn("The saved setup fingerprint differs", output)

    def test_join_plan_identifies_transient_gid_change_from_either_controller(self):
        self.ready_cluster_pair()
        saved = snapshot(self.root)
        gid = self.gids[JOIN]
        self.gids[JOIN] = "a" * 64
        self.assertIn("GIDs differ from the saved receipt on destination 2", self.assert_pair_plan("changes"))
        self.local = JOIN
        code, output = self.run_cli("setup", "--plan", "--cluster-only")
        self.assertEqual(code, 0, output)
        self.assertIn("GIDs differ from the saved receipt on the local Spark", output)
        self.gids[JOIN] = gid
        self.assert_pair_plan("no-change")
        self.assertEqual(saved, snapshot(self.root))

    def test_generic_onboarding_from_a_member_preserves_accepted_pair_on_both_nodes(self):
        self.stage_assisted_join()
        code, output = self.assisted("apply")
        self.assertEqual(code, 0, output)
        accepted = {p: snapshot(self.homes[p] / "state/sparkwerx/fabric") for p in (FIRST, JOIN)}
        states = {p: self.state(p) for p in (FIRST, JOIN)}
        for controller in (JOIN, FIRST):
            with self.subTest(controller=controller):
                self.local = controller
                before = snapshot(self.root)
                code, output = self.run_cli("onboard", "--plan", FIRST, JOIN)
                self.assertEqual(code, 0, output)
                self.assertIn("record for this boot and setup: present", output)
                self.assertEqual(snapshot(self.root), before)
                code, output = self.run_cli("onboard", "--apply", JOIN, FIRST)
                self.assertEqual(code, 0, output)
                code, output = self.run_cli("onboard", "--plan", FIRST, JOIN)
                self.assertEqual(code, 0, output)
                self.assertIn("record for this boot and setup: present", output)
                self.assert_pair_plan("no-change")
                for p in (FIRST, JOIN):
                    self.assertEqual(snapshot(self.homes[p] / "state/sparkwerx/fabric"), accepted[p])
                    self.assertEqual(self.state(p), states[p])

    def test_member_refresh_while_generic_qualification_publishes(self):
        from lib.fabric_profile import evidence_path
        self.stage_assisted_join()
        self.assertEqual(self.assisted("apply")[0], 0)
        old_proof = self.state(FIRST)["proof"]
        self.local = FIRST
        with patch.dict(os.environ, self.env(FIRST)):
            operator = evidence_path([self.facts[FIRST], self.facts[JOIN]], 0)
        replace = os.replace
        published = []

        def finish_member_refresh(source, destination):
            if destination == operator and self.local == FIRST:
                # The controller has already calculated its receipt and chosen
                # its destination when a second controller refreshes both roles.
                code, output = self.assisted("apply")
                self.assertEqual(code, 0, output)
                published.append(self.state(FIRST)["proof"])
                self.local = FIRST
            replace(source, destination)

        with patch("os.replace", side_effect=finish_member_refresh):
            code, output = self.run_cli("onboard", "--apply", JOIN, FIRST)
        self.assertEqual(code, 0, output)
        self.assertEqual(published, [self.state(JOIN)["proof"]])
        self.assertNotEqual(published[0], old_proof)
        self.assert_pair_plan("no-change")

    def test_member_controller_interrupted_before_and_between_role_commits(self):
        self.stage_assisted_join()
        self.assertEqual(self.assisted("apply")[0], 0)
        previous = self.state(FIRST)["proof"]
        for interrupted, expected in ((FIRST, "no-change"), (JOIN, "changes")):
            self.local = FIRST
            self.fail_accept = interrupted
            code, output = self.run_cli("cluster", "join", "--apply", FIRST, JOIN)
            self.assertNotEqual(code, 0, output)
            self.assertEqual(self.state(JOIN)["proof"], previous)
            self.assertEqual(self.state(FIRST)["proof"] == previous, interrupted == FIRST)
            code, output = self.run_cli("onboard", "--apply", FIRST, JOIN)
            self.assertEqual(code, 0, output)
            self.assert_pair_plan(expected)
        self.fail_accept = None
        code, output = self.assisted("apply")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.state(FIRST)["proof"], self.state(JOIN)["proof"])
        self.assert_pair_plan("no-change")

    def test_legacy_operator_plan_and_authoritative_receipts(self):
        from lib.fabric_profile import evidence_path, member_evidence_path
        self.stage_assisted_join()
        self.assertEqual(self.assisted("apply")[0], 0)
        nodes = [self.facts[FIRST], self.facts[JOIN]]
        with patch.dict(os.environ, self.env(FLEET)):
            operator = evidence_path(nodes, 0)
            legacy = member_evidence_path(nodes, 0)
        # Simulate a pre-upgrade workstation with exactly one old-format receipt.
        legacy.parent.mkdir()
        operator.rename(legacy)
        operator.parent.rmdir()
        before = snapshot(self.root)
        code, output = self.run_cli("onboard", "--plan", JOIN, FIRST)
        self.assertEqual(code, 0, output)
        self.assertIn("record for this boot and setup: present", output)
        self.assertEqual(snapshot(self.root), before)
        role_proof = self.state(FIRST)["proof"]
        operator.parent.mkdir()
        for invalid in ("null", "{", json.dumps(dict(json.loads(legacy.read_bytes()), fingerprint="0" * 64))):
            operator.write_text(invalid)
            before = snapshot(self.root)
            code, output = self.run_cli("onboard", "--plan", FIRST, JOIN)
            self.assertEqual(code, 0, output)
            self.assertIn("record for this boot and setup: absent", output)
            self.assertEqual(snapshot(self.root), before)
            self.assert_pair_plan("no-change")
            self.assertEqual(self.state(FIRST)["proof"], role_proof)
        operator.unlink()
        operator.symlink_to("unavailable-receipt")
        code, output = self.run_cli("onboard", "--plan", FIRST, JOIN)
        self.assertEqual(code, 0, output)
        self.assertIn("record for this boot and setup: absent", output)
        self.assertTrue(operator.is_symlink())
        # A current controller receipt cannot authorize a corrupt role receipt.
        self.local = FIRST
        code, output = self.run_cli("onboard", "--apply", FIRST, JOIN)
        self.assertEqual(code, 0, output)
        with patch.dict(os.environ, self.env(FIRST)):
            member_evidence_path(nodes, 0).write_text("{")
        self.assert_pair_plan("changes")
        code, output = self.assisted("apply")
        self.assertEqual(code, 0, output)
        self.assert_pair_plan("no-change")

    def test_recovered_first_rejoins_survivor_at_recorded_scope(self):
        scope = ("--cluster-only", "--runtime-bundle", str(self.package))
        code, output = self.run_cli("setup", "--apply", "--role", "first", *scope)
        self.assertEqual(code, 0, output)
        first = self.state(FIRST)
        handoff = f"{first['cluster']}/{first['gpu']}/{first['port']}"
        self.local = JOIN
        code, output = self.run_cli("setup", "--apply", "--role", "join", "--cluster", handoff, "--peer", FIRST, *scope)
        self.assertEqual(code, 0, output)
        survivor = self.state(JOIN)

        # The recovered GPU has a new boot, empty account and no installed runtime.
        self.local = FIRST
        self.homes[FIRST] = self.root / "recovered-pilot"
        self.homes[FIRST].mkdir()
        self.ready_runtimes.remove(FIRST)
        self.installed_manifests.pop(FIRST)
        self.facts[FIRST]["boot_digest"] = "c" * 64
        code, output = self.run_cli("setup", "--apply", "--role", "first", "--cluster", first["cluster"],
                                    "--port", str(first["port"]), *scope)
        self.assertEqual(code, 0, output)
        self.assertIn(handoff, output)
        self.assertIsNone(self.state(FIRST)["proof"])
        self.assertEqual(self.state(JOIN), survivor)

        self.local = FLEET
        new_login = "operator@recovered-first.example.test"
        self.aliases[new_login] = FIRST
        self.denied.add(FIRST)
        for action, expected in (("plan", "Join plan: changes"), ("apply", "Cluster membership verified"),
                                 ("plan", "Join plan: no-change")):
            code, output = self.run_cli("cluster", "join", "--" + action, "--runtime-bundle", str(self.package),
                                        new_login, JOIN)
            self.assertEqual(code, 0, output)
            self.assertIn(expected, output)
        restored, joined = self.state(FIRST), self.state(JOIN)
        self.assertEqual(joined["peer"], new_login)
        self.assertEqual(restored["ready_scope"], "cluster-only")
        self.assertEqual(joined["ready_scope"], survivor["ready_scope"])
        self.assertEqual(restored["proof"], joined["proof"])
        self.assertNotEqual(joined["proof"], survivor["proof"])

    def test_direct_join_qualifies_the_local_and_first_gpus_before_membership(self):
        for facts in self.facts.values():
            for row in facts["interfaces"]:
                row["qsfp_port"] = 1
                row["pci_bdf"] = row["pci_bdf"][:-1] + "1"
        code, handoff = self.run_cli("setup", "--apply", "--role", "first", "--cluster", "render-lab", "--port", "1")
        self.assertEqual(code, 0, handoff)
        self.assertIn("connect the NVIDIA cluster cable to QSFP port 1 on both Sparks", handoff)
        first = self.state(FIRST)
        selector = f"{first['cluster']}/{first['gpu']}/1"
        self.assertIn(selector, handoff)
        self.assertIn("./sparkwerx management handoff", handoff)
        self.assertIn("Give the verified login to the joining operator", handoff)
        self.assertNotIn(FIRST, handoff)
        code, preview = self.run_cli("setup", "--plan")
        self.assertEqual(code, 0, preview)
        self.assertIn("./sparkwerx management handoff", preview)
        self.assertNotIn(first["cluster"], preview)
        self.assertNotIn(first["gpu"], preview)
        self.assertNotIn(FIRST, preview)
        self.events.clear()
        code, output = self.request_join(selector)
        self.assertEqual(code, 0, output)
        self.assertTrue(any(event[0] == "qualify" and set(event[1]) == {LOCAL, FIRST}
                            for event in self.events))
        join = self.state(JOIN)
        self.assertEqual(join["port"], 1)
        self.assertEqual(join["partner"], first["gpu"])
        self.assertEqual(self.state(FIRST)["partner"], join["gpu"])
        self.assertRegex(join["proof"], "^[0-9a-f]{64}$")
        self.assertEqual(join["proof"], self.state(FIRST)["proof"])

    def test_assisted_join_rejects_different_saved_cluster_selections(self):
        first = self.stage_assisted_join("4cc3754b-2498-4e2c-b668-deeb4139b514")
        self.events.clear()
        code, _ = self.assisted("apply")
        self.assertNotEqual(code, 0)
        self.assertFalse(any(event[0] == "qualify" or event[-1] == "accept" for event in self.events))
        self.assertEqual(self.state(FIRST), first)
        self.assertIsNone(self.state(JOIN)["proof"])

    def test_firmware_hold_precedes_setup_role_change(self):
        code, output = self.run_cli("setup", "--apply", "--role", "standalone")
        self.assertEqual(code, 0, output)
        before = self.state(FIRST)
        with patch("lib.firmware_topology.ensure_role_transition", side_effect=ValueError("firmware access hold")):
            for action in ("--plan", "--apply"):
                code, output = self.run_cli("setup", action, "--role", "first", "--cluster", "render-lab")
                self.assertNotEqual(code, 0, output)
                self.assertIn("firmware access hold", output)
                self.assertEqual(self.state(FIRST), before)

    def test_firmware_observes_only_a_verified_current_local_baseline(self):
        self.assertEqual(self.membership()["mode"], "unknown")
        code, output = self.run_cli("setup", "--apply", "--role", "standalone")
        self.assertEqual(code, 0, output)
        known = self.membership()
        self.assertEqual((known["mode"], known["local_gpu"]), ("standalone", self.facts[FIRST]["gpu_digest"]))
        self.assertIsNone(known["destination"])
        self.runtime_fingerprints[FIRST] = "c" * 64
        self.assertEqual(self.membership()["mode"], "unknown")
        self.runtime_fingerprints[FIRST] = "f" * 64
        self.facts[FIRST]["boot_digest"] = "e" * 64
        self.assertEqual(self.membership()["mode"], "unknown")
        self.fail_gpu = True
        code, _ = self.run_cli("setup", "--apply")
        self.assertNotEqual(code, 0)
        self.assertFalse(self.state(FIRST)["ready"])
        self.assertEqual(self.membership()["mode"], "unknown")

    def test_firmware_verifies_both_member_receipts_using_only_an_independently_supplied_peer(self):
        first = self.stage_assisted_join()
        self.events.clear()
        self.assertEqual(self.membership(FIRST)["mode"], "unknown")
        self.assertFalse(any(event[1] == FIRST for event in self.events))
        self.facts[FIRST]["boot_digest"] = "b" * 64
        self.runtime_fingerprints[FIRST] = "c" * 64
        code, output = self.assisted("apply")
        self.assertEqual(code, 0, output)
        self.local = JOIN
        self.events.clear()
        unavailable = self.membership()
        self.assertEqual(unavailable["mode"], "unknown")
        self.assertTrue(all(value is None for key, value in unavailable.items() if key != "mode"))
        self.assertTrue(all(event[0] in ("inspect", "inspect-runtime") and event[1] == LOCAL
                            for event in self.events))
        original = snapshot(self.root)
        self.assertEqual(self.membership(FIRST),
                         {"role": "join", "mode": "pair", "cluster": first["cluster"],
                          "local_gpu": self.facts[JOIN]["gpu_digest"], "peer_gpu": first["gpu"],
                          "destination": FIRST, "port": first["port"]})
        self.assertEqual(snapshot(self.root), original)
        # Keep the accepted bytes intact while the remote member reboots.
        boot = self.facts[FIRST]["boot_digest"]
        self.facts[FIRST]["boot_digest"] = "d" * 64
        self.assertEqual(self.membership(FIRST)["mode"], "unknown")
        self.facts[FIRST]["boot_digest"] = boot
        # Restore hardware observations and change only the first member's saved receipt.
        receipt, = (self.homes[FIRST] / "state/sparkwerx/fabric").glob("*.json")
        changed = json.loads(receipt.read_text())
        changed["qualified_at"] = "2000-01-01T00:00:00+00:00"
        receipt.write_text(json.dumps(changed))
        self.assertEqual(self.membership(FIRST)["mode"], "unknown")

    def test_new_first_login_is_committed_only_after_qualifying_the_original_pair(self):
        first = self.stage_assisted_join()
        code, output = self.assisted("apply")
        self.assertEqual(code, 0, output)
        previous = self.state(JOIN)
        self.assertEqual(previous["peer"], FIRST)
        self.assertEqual(previous["partner"], first["gpu"])

        self.local = FIRST
        code, output = self.run_cli("setup", "--plan")
        self.assertEqual(code, 0, output)
        self.assertIn("A cluster ID is recorded for this role.", output)
        self.assertNotIn(first["cluster"], output)

        self.local = JOIN
        replacement = "operator@renamed-first.example.test"
        self.denied.add(FIRST)
        self.aliases[replacement] = JOIN
        self.events.clear()
        code, _ = self.run_cli("setup", "--apply", "--peer", replacement)
        self.assertNotEqual(code, 0)
        self.assertIn(("inspect", replacement), self.events)
        self.assertNotIn(("qualify", (LOCAL, replacement)), self.events)
        self.assertEqual(self.state(JOIN)["peer"], FIRST)

        self.aliases[replacement] = FIRST
        self.fail_collective = True
        code, _ = self.run_cli("setup", "--apply", "--peer", replacement)
        self.assertNotEqual(code, 0)
        self.assertIn(("qualify", (LOCAL, replacement)), self.events)
        self.assertEqual(self.state(JOIN)["peer"], FIRST)
        self.assertEqual(self.state(JOIN)["proof"], previous["proof"])

        self.events.clear()
        self.fail_collective = False
        code, output = self.run_cli("setup", "--apply", "--peer", replacement)
        self.assertEqual(code, 0, output)
        self.assertIn(("qualify", (LOCAL, replacement)), self.events)
        moved = self.state(JOIN)
        self.assertEqual((moved["peer"], moved["cluster"], moved["partner"]),
                         (replacement, previous["cluster"], previous["partner"]))
        self.assertEqual(moved["proof"], self.state(FIRST)["proof"])
        self.assertIsNone(self.state(FIRST)["peer"])

        # The fleet command can supply a working login independently of the joining Spark's saved login.
        self.local = FLEET
        self.denied = {replacement}
        self.events.clear()
        code, output = self.assisted("apply")
        self.assertEqual(code, 0, output)
        self.assertIn(("qualify", (FIRST, JOIN)), self.events)
        self.assertNotIn(("inspect", replacement), self.events)
        self.assertEqual(self.state(JOIN)["peer"], FIRST)
        self.assertEqual(self.state(JOIN)["proof"], self.state(FIRST)["proof"])

    def test_join_handoff_rejects_first_gpu_mismatch(self):
        first = self.first()
        self.events.clear()
        code, _ = self.request_join(first["cluster"] + "/" + "a" * 64)
        self.assertNotEqual(code, 0)
        self.assertFalse(any(event[0] == "qualify" and len(event[1]) == 2 for event in self.events))
        self.assertIsNone(self.state(JOIN)["proof"])
        self.assertEqual(self.state(FIRST), first)


if __name__ == "__main__":
    unittest.main()
