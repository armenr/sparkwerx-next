"""Exercise the workstation protocol and the evidence it accepts without contacting hardware."""

from contextlib import redirect_stderr, redirect_stdout
import base64
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import Mock, patch

from lib import qualify, qualify_rank, transport


class QualificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch("lib.tailscale_cli.MANAGED_TAILSCALE", self.root / "uninstalled"))
        self.peers = ["ada@pilot.test.invalid", "sam@sibling.test.invalid"]
        self.endpoints = [[{"roce": f"rdma{rank}_{path}", "ipv4": []} for path in range(2)] for rank in range(2)]
        shim = self.root / "tailscale"
        shim.write_text(f"#!{sys.executable}\n" + textwrap.dedent("""\
            import ast
            import base64
            import json
            import os
            from pathlib import Path
            import sys
            if sys.argv[1] != "ssh" or sys.argv[3:] != ["python3 -u -"]:
                sys.exit(2)
            source = sys.stdin.read()
            compile(source, "<worker>", "exec")
            last = ast.parse(source).body[-1].value
            assert last.func.id == "serve" and last.args[0].func.attr == "loads"
            job = json.loads(last.args[0].args[0].value)
            rank = job["rank"]
            ident = base64.b64encode(bytes(range(128))).decode()
            with open(os.environ["QUAL_CALLS"], "a") as log:
                print(json.dumps([sys.argv[2], rank, job["linklocal"]]), file=log)
            fingerprint = ("e" if sys.argv[2].startswith("ada@") else "f") * 64
            if job.get("probe_roce"):
                survey = {"roce_versions": [1, 2]}
                if "selection" in job:
                    wanted = [1, 7 if sys.argv[2].startswith("ada@") else 9]
                    survey = {"gid_fingerprint": fingerprint if job["selection"] == wanted else None}
                if os.environ.get("QUAL_FAULT") == "malformed-survey":
                    survey = {}
                print(json.dumps({"result": survey}))
                sys.exit(0)
            record = {"rank": rank, "verified_elements": 1048576, "bytes": 4194304,
                      "gpu": ("a" if rank == 0 else "b") * 64, "cuda_runtime": 13000,
                      "cuda_driver": 13000}
            fault = os.environ.get("QUAL_FAULT")
            if job["paths"] is not None:
                if rank == 0:
                    print(json.dumps({"id": ident, "roce_version": 1 if job["linklocal"] else 2}), flush=True)
                else:
                    assert job["id"] == ident and job["roce_versions"] == ([1] if job["linklocal"] else [2])
                record["gid_fingerprint"] = fingerprint if fault != "corrupt-fingerprint" else "fe80::1"
                record.update(roce_version=1 if job["linklocal"] else 2, gid_index=rank if job["linklocal"] else None)
                if fault == "mixed-version" and rank == 1:
                    record["roce_version"] = 2
                if fault == "bad-gid":
                    record["gid_index"] = True
                record.update(iterations=8, seconds=0.02, nccl_version=job["nccl_version"], channels={"send": 1, "receive": 1},
                              transport="NET/IB", roce_tx_rx_bytes={
                                  path["roce"]: [0, 0] if i else [33554432, 33554432] for i, path in enumerate(job["paths"])})
                if fault == "socket":
                    record["transport"] = "Socket"
                if fault == "duplicate":
                    record["gpu"] = "a"*64
                if fault == "counters":
                    for counts in record["roce_tx_rx_bytes"].values():
                        counts[1] = 0
                if fault == "tiny":
                    for counts in record["roce_tx_rx_bytes"].values():
                        counts[:] = [4, 4]
                if fault == "no-send":
                    record["channels"]["send"] = 0
                if fault == "wrong-version":
                    record["nccl_version"] -= 1
                if fault == "wrong-result":
                    record["verified_elements"] -= 1
            print(json.dumps({"result": record}))
            """))
        shim.chmod(0o755)
        factory_python = self.root / "factory-python"
        factory_python.write_text(f"#!{sys.executable}\n" + textwrap.dedent(f"""\
            import os, sys
            assert sys.argv[1:] == ["-u", "-"]
            # The fixture protocol is shared; only the launcher differs.
            os.execv(sys.executable, [sys.executable, {str(shim)!r}, "ssh", "fixture@local", "python3 -u -"])
            """))
        factory_python.chmod(0o755)
        self.enterContext(patch.object(transport, "FACTORY_PYTHON", str(factory_python)))
        self.calls = self.root / "calls"
        env = patch.dict(os.environ, PATH=str(self.root) + os.pathsep + os.defpath,
                         QUAL_CALLS=str(self.calls), QUAL_FAULT="")
        env.start()
        self.addCleanup(env.stop)

    def invoke(self, peers, endpoints=None, callback=None):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = qualify.qualify(peers, endpoints, callback)
        return code, out.getvalue()

    def test_standalone_requires_verified_computation_from_one_rank(self):
        code, report = self.invoke(self.peers[:1])
        self.assertEqual(code, 0, report)
        self.assertIn("cuBLAS vector scaling verified", report)
        self.assertEqual(json.loads(self.calls.read_text()), [self.peers[0], 0, False])

    def test_pair_bootstraps_over_separate_logins_and_only_reports_validated_evidence(self):
        received = []
        code, report = self.invoke(self.peers, self.endpoints, received.extend)
        self.assertEqual(code, 0, report)
        self.assertIn("two-GPU all-reduce verified", report)
        self.assertIn("NET/IB", report)
        self.assertNotIn("a" * 64, report)
        self.assertEqual([json.loads(line) for line in self.calls.read_text().splitlines()],
                         [[self.peers[1], 1, True], [self.peers[0], 0, True], [self.peers[1], 1, True]])
        self.assertEqual([r["rank"] for r in received], [0, 1])

    def test_local_standalone_and_both_mixed_rank_orders_use_the_factory_worker(self):
        local = transport.LOCAL
        code, report = self.invoke([local])
        self.assertEqual(code, 0, report)
        self.assertEqual(json.loads(self.calls.read_text()), ["fixture@local", 0, False])
        for position in (0, 1):
            peers = self.peers.copy()
            peers[position] = local
            with self.subTest(local_rank=position):
                self.calls.unlink()
                code, report = self.invoke(peers, self.endpoints)
                self.assertEqual(code, 0, report)
                observed = [json.loads(line) for line in self.calls.read_text().splitlines()]
                self.assertIn(["fixture@local", position, True], observed)
                self.assertIn([peers[1 - position], 1 - position, True], observed)
                self.assertEqual(len(observed), 3)

    def test_pair_rejects_invalid_transport_counter_identity_or_gpu_result(self):
        for fault in ("socket", "counters", "tiny", "no-send", "wrong-version", "duplicate", "wrong-result", "mixed-version", "bad-gid", "malformed-survey", "corrupt-fingerprint"):
            with self.subTest(fault=fault), patch.dict(os.environ, QUAL_FAULT=fault):
                received = []
                code, report = self.invoke(self.peers, self.endpoints, received.extend)
                self.assertEqual(code, 1, report)
                self.assertNotIn("all-reduce verified", report)
                self.assertEqual(received, [])

    def test_survey_returns_rank_ordered_fingerprints_and_fails_closed(self):
        selections = [(1, 7), (1, 9)]
        observed = qualify.survey_gid_fingerprints(self.peers, self.endpoints, selections)
        self.assertEqual(observed, ["e" * 64, "f" * 64])
        self.assertEqual(qualify.survey_gid_fingerprints(self.peers[::-1], self.endpoints[::-1], selections[::-1]),
                         observed[::-1])
        self.assertEqual(qualify.survey_gid_fingerprints(self.peers, self.endpoints, selections[::-1]), [None, None])
        with patch.dict(os.environ, QUAL_FAULT="malformed-survey"):
            self.assertIsNone(qualify.survey_gid_fingerprints(self.peers, self.endpoints, selections))

    def test_rejected_receipt_cannot_print_success(self):
        def reject(_results):
            raise ValueError("private fixture value")

        code, report = self.invoke(self.peers, self.endpoints, reject)
        self.assertEqual(code, 1)
        self.assertNotIn("private fixture value", report)
        self.assertNotIn("all-reduce verified", report)

    def test_unobserved_addresses_cannot_imply_a_link_local_fabric(self):
        self.endpoints[1][1]["ipv4"] = None
        code, _ = self.invoke(self.peers, self.endpoints)
        self.assertEqual(code, 1)
        self.assertFalse(self.calls.exists())

    def test_numbered_fabric_uses_auto_roce_v2_without_sibling_survey(self):
        for rank, rows in enumerate(self.endpoints):
            for i, row in enumerate(rows):
                row["ipv4"] = [f"10.20.{i}.{rank+1}/24"]
        code, report = self.invoke(self.peers, self.endpoints)
        self.assertEqual(code, 0, report)
        self.assertIn("RoCE v2, automatic GID selection", report)
        self.assertEqual(len(self.calls.read_text().splitlines()), 2)

    def test_factory_gid_selection_checks_exact_netdev_and_assigned_address(self):
        interfaces = [("ethA", "rdmaA"), ("ethB", "rdmaB")]
        for dev, roce in interfaces:
            path = self.root / roce / "ports/1"
            for name in ("gids", "gid_attrs/types", "gid_attrs/ndevs"):
                (path / name).mkdir(parents=True)
            for index, (address, kind, ndev) in enumerate([
                    ("fe80::1", "IB/RoCE v1", dev), ("fe80::2", "RoCE v2", dev),
                    ("fe80::3", "RoCE v2", "other"), ("::ffff:192.0.2.4", "RoCE v2", dev)]):
                (path / "gids" / str(index)).write_text(address)
                (path / "gid_attrs/types" / str(index)).write_text(kind)
                (path / "gid_attrs/ndevs" / str(index)).write_text(ndev)

        addresses = [{"family": "inet6", "local": "fe80::2"}]
        with patch.object(qualify_rank, "Path", return_value=self.root), \
                patch.object(qualify_rank, "current_addresses", return_value=addresses):
            initial = qualify_rank.gid_snapshot(interfaces, True)
            self.assertEqual(set(initial), {(1, 0), (2, 1)})
            self.assertEqual(qualify_rank.gid_snapshot(interfaces[::-1], True), initial)
            addresses.clear()
            v1 = {(1, 0): initial[1, 0]}
            self.assertEqual(qualify_rank.gid_snapshot(interfaces, True), v1)
            self.assertEqual(qualify_rank.gid_snapshot(interfaces, True, (2, 1)), {})
            gid = self.root / "rdmaA/ports/1/gids/0"
            gid.write_text("fe80:0000:0000:0000:0000:0000:0000:0001")
            self.assertEqual(qualify_rank.gid_snapshot(interfaces, True, (1, 0)), v1)
            gid.write_text("fe80::a")
            self.assertNotEqual(qualify_rank.gid_snapshot(interfaces, True, (1, 0)), v1)
            (self.root / "rdmaA/ports/1/gid_attrs/ndevs/0").write_text("another")
            with self.assertRaisesRegex(qualify_rank.QualificationError, "no common usable"):
                qualify_rank.gid_snapshot(interfaces, True)
            addresses.append({"family": "inet", "local": "192.0.2.4"})
            numbered = qualify_rank.gid_snapshot(interfaces, False)
            self.assertEqual(set(numbered), {(2, None)})
            # Numbered NCCL auto-selection permits distinct local indices per HCA.
            port = self.root / "rdmaA/ports/1"
            for directory in ("gids", "gid_attrs/types", "gid_attrs/ndevs"):
                (port / directory / "3").rename(port / directory / "6")
            self.assertNotEqual(qualify_rank.gid_snapshot(interfaces, False, (2, None)), numbered)
            addresses.clear()
            with self.assertRaisesRegex(qualify_rank.QualificationError, "no common usable"):
                qualify_rank.gid_snapshot(interfaces, False)

    def test_numbered_and_unnumbered_ranks_use_the_factory_memlock_profile(self):
        mappings = [("net0", "hca0"), ("net1", "hca1")]
        for linklocal, versions, selected in ((False, [2], (2, None)), (True, [1, 2], (1, 7)), (True, [2], (2, 3))):
            profiles = {(1, 7): "a" * 64, (1, 8): "b" * 64, (2, 3): "c" * 64} if linklocal else {(2, None): "d" * 64}
            with self.subTest(linklocal=linklocal, versions=versions), patch.dict(os.environ, {}, clear=True), \
                    patch.object(qualify_rank, "gid_snapshot", return_value=profiles), \
                    patch.object(qualify_rank, "Path", return_value=self.root), tempfile.TemporaryFile() as debug:
                version, index, fingerprint = qualify_rank.configure_transport(
                    {"linklocal": linklocal, "roce_versions": versions}, mappings, debug)
                self.assertEqual((version, index), selected)
                self.assertEqual(fingerprint, profiles[selected])
                self.assertEqual(os.environ.get("NCCL_IB_GID_INDEX"), str(index) if linklocal else None)
                self.assertEqual(os.environ["NCCL_NET"], "IB")
                self.assertEqual(os.environ["NCCL_BUFFSIZE"], "262144")
                self.assertEqual(os.environ["NCCL_PROTO"], "Simple")
                self.assertEqual(os.environ["NCCL_MIN_CTAS"], "2")
                self.assertEqual(os.environ["NCCL_MAX_CTAS"], "2")
                self.assertEqual(os.environ["NCCL_IB_HCA"], "=hca0:1,hca1:1")
                self.assertEqual(os.environ["NCCL_SOCKET_IFNAME"], "=tailscale0" if linklocal else "=net0")

    def test_a_rank_refuses_evidence_if_its_selected_gid_changes_during_the_collective(self):
        installed = self.root / ".local/share/sparkwerx/current/lib/libnccl.so.2"
        installed.parent.mkdir(parents=True)
        installed.touch()
        mappings = [("net0", "hca0"), ("net1", "hca1")]
        job = {"rank": 1, "id": base64.b64encode(bytes(128)).decode(), "nccl_version": 23207,
               "linklocal": True, "roce_versions": [1]}
        empty = {hca: [0, 0] for _, hca in mappings}
        payload = {hca: [33554432, 33554432] for _, hca in mappings}
        tables = Mock(side_effect=[{(1, 0): "a" * 64}, {(1, 0): "b" * 64}])
        with patch.object(Path, "home", return_value=self.root), patch.dict(os.environ), tempfile.TemporaryFile() as debug, \
                patch.multiple(qualify_rank, library=Mock(), checked=Mock(), cuda_version=Mock(return_value=23207),
                               bootstrap_interface=Mock(return_value=("tailscale0", "AF_INET")),
                               gid_snapshot=tables, counters=Mock(side_effect=[empty, payload])):
            debug.write(b"Channel 0/1: 1[0] -> 0[0] [send] via NET/IB/0\n"
                        b"Channel 0/1: 0[0] -> 1[0] [receive] via NET/IB/1\n")
            with self.assertRaisesRegex(qualify_rank.QualificationError, "selected RoCE GIDs changed"):
                qualify_rank.all_reduce(None, None, None, job, mappings, debug)
        self.assertEqual(tables.call_args.args, (mappings, True, (1, 0)))

    def test_native_failure_reports_only_fixed_actionable_warning_categories(self):
        error = qualify_rank.NativeError("ncclAllReduce", 2)
        cases = [
            ("NCCL WARN Call to ibv_modify_qp failed with 101 Network is unreachable, private-gid", "cable"),
            ("NCCL WARN Call to ibv_reg_mr_iova2 failed with error Cannot allocate memory", "memlock"),
            ("NCCL WARN Call to ibv_reg_dmabuf_mr failed with error Operation not supported", "GPU driver"),
            ("NCCL INFO Call to ibv_reg_mr_iova2 failed with error Cannot allocate memory", None),
            ("NCCL WARN unrelated private-gid", None),
        ]
        for line, expected in cases:
            with self.subTest(line=line), tempfile.TemporaryFile() as debug:
                debug.write(f"private-host[0] {line}\n".encode())
                debug.flush()
                message = str(qualify_rank.native_diagnostic(error, debug))
                self.assertNotIn("private", message)
                if expected:
                    self.assertIn(expected, message)
                else:
                    self.assertEqual(message, str(error))

    def test_data_channel_diagnostics_must_match_ranks_and_transport(self):
        logs = ("NET/IB: Using devices for transfer\n"
                "Channel 00/0 : 0[0] -> 0[0] [receive] via NET/IB/0\n"
                "Channel 01/0 : 0[0] -> 1[0] [send] via NET/Socket/0\n"
                "Channel 00/0 : 1[0] -> 0[0] [receive] via NET/IB/0/GDRDMA/Shared\n")
        self.assertEqual(qualify_rank.peer_channels(logs, 0), {"send": 0, "receive": 1})
        logs += "Channel 00/0 : 0[0] -> 1[0] [send] via NET/IB/1/GDRDMA(PCI)\n"
        self.assertEqual(qualify_rank.peer_channels(logs, 0), {"send": 1, "receive": 1})

    def test_checked_ipv4_distinguishes_link_local_only_from_absent_device(self):
        records = [{"ifname": "fabric0", "addr_info": [{"family": "inet6", "scope": "link",
                                                        "local": "fe80::abcd", "prefixlen": 64}]}]
        def ip_read(command, **kwargs):
            # Match the observed iproute2 behavior of both DGX OS releases.
            data = [] if "-4" in command else records
            return subprocess.CompletedProcess(command, 0, json.dumps(data).encode(), b"")
        with patch.object(qualify_rank.subprocess, "run", side_effect=ip_read):
            self.assertEqual(qualify_rank.current_ipv4("fabric0"), set())
            records[0]["addr_info"].append({"family": "inet", "local": "192.0.2.2", "prefixlen": 24})
            self.assertEqual(qualify_rank.current_ipv4("fabric0"), {"192.0.2.2/24"})
            with self.assertRaises(qualify_rank.QualificationError):
                qualify_rank.current_ipv4("wrong0")
            records.clear()
            with self.assertRaises(qualify_rank.QualificationError):
                qualify_rank.current_ipv4("fabric0")

    def test_counter_reset_invalidates_the_observation(self):
        with self.assertRaisesRegex(qualify_rank.QualificationError, "counter reset"):
            qualify_rank.counter_deltas({"hca": [100, 100]}, {"hca": [50, 200]})


if __name__ == "__main__":
    unittest.main()
