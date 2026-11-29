"""Local operations and explicit SSH transports share one worker protocol."""

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from lib import fabric_auth, qualify, qualify_rank, tailscale_cli, transport


class TransportTests(unittest.TestCase):
    def test_local_probe_runs_without_ssh_or_tailscale(self):
        source = b"import json,sys; print(json.dumps({'args':sys.argv[1:]}))"
        with patch.object(transport, "FACTORY_PYTHON", sys.executable), patch.dict(os.environ, PATH=""):
            facts, error = transport.inspect(transport.LOCAL, source, 1, existing=True)
        self.assertIsNone(error)
        self.assertEqual(facts["args"], ["--fabric-port", "1", "--runtime-only"])

    def test_remote_modes_are_explicit_and_arguments_survive_the_ssh_shell(self):
        script = "print(" + repr("a quote ' inside") + ")"
        args = ["-I", "-c", script, "a b"]
        peer = "ada@pilot.lan"
        expected = ["python3", *args]
        with patch.object(transport, "require_tailscale", return_value="tailscale"):
            ts = transport.python_command(peer, *args)
        ssh = transport.python_command(transport.ssh_peer(peer), *args)
        self.assertEqual(ts[:3], ["tailscale", "ssh", peer])
        self.assertEqual(ssh[:2], ["ssh", "-T"])
        self.assertIn("StrictHostKeyChecking=yes", ssh)
        self.assertEqual(shlex.split(ts[-1]), expected)
        self.assertEqual(shlex.split(ssh[-1]), expected)
        for invalid in ("-oProxyCommand=bad", "alice@x;bad", "alice@x/command"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                transport.python_command(invalid, "-")
            with self.assertRaises(ValueError):
                transport.ssh_peer(invalid)

    def test_managed_client_outside_path_serves_probe_and_privileged_fleet_commands(self):
        with tempfile.TemporaryDirectory() as root:
            managed = Path(root) / "opt/sparkwerx-tailscale/tailscale"
            managed.parent.mkdir(parents=True)
            managed.write_text("#!" + sys.executable + "\nimport json,sys\n"
                               "assert sys.argv[1:3] == ['ssh', 'ada@pilot.lan']\n"
                               "print(json.dumps({'command': sys.argv[3]}))\n")
            managed.chmod(0o755)
            with patch.object(tailscale_cli, "MANAGED_TAILSCALE", managed), \
                    patch.dict(os.environ, PATH=str(Path(root) / "bin")):
                facts, error = transport.inspect("ada@pilot.lan", b"pass", None)
                self.assertIsNone(error)
                self.assertEqual(facts, {"command": "python3 -"})
                result = fabric_auth.run_root("ada@pilot.lan", b"pass")
                self.assertEqual(result.returncode, 0)
                self.assertIn("sudo -n", json.loads(result.stdout)["command"])
                other = Path(root) / "bin/tailscale"
                other.parent.mkdir()
                other.write_text("#!/bin/sh\nexit 1\n")
                other.chmod(0o755)
                self.assertEqual(tailscale_cli.tailscale_cli(), str(managed))
                managed.chmod(0o644)
                self.assertEqual(tailscale_cli.tailscale_cli(), str(other))
                other.unlink()
                self.assertIsNone(tailscale_cli.tailscale_cli())

    def test_ssh_denial_does_not_retry_another_transport(self):
        denied = subprocess.CompletedProcess([], 255, b"", b"private")
        with patch.object(transport.subprocess, "run", return_value=denied) as invoke:
            facts, reason = transport.inspect(transport.ssh_peer("ada@pilot.lan"), b"pass", None)
            self.assertIsNone(facts)
            self.assertIn("SSH inspection failed", reason)
            self.assertNotIn("private", reason)
            self.assertEqual(invoke.call_count, 1)

    def test_rank_addresses_follow_the_established_connection_in_both_orders(self):
        peer = transport.ssh_peer("ada@pilot.lan")
        client, server = "192.0.2.1", "192.0.2.2"
        for peers in ([transport.LOCAL, peer], [peer, transport.LOCAL]):
            with self.subTest(peers=peers), patch.object(qualify, "inspect_rank", return_value={
                    "management": [client, server]}) as observed:
                result = qualify.management_pair(peers, "source")
                remote = peers.index(peer)
                self.assertEqual(result[remote], [server, client])
                self.assertEqual(result[1-remote], [client, server])
                self.assertEqual(observed.call_args.args[0], peer)
        with patch.dict(os.environ, SSH_CONNECTION=f"{client} 12345 {server} 22"):
            self.assertEqual(qualify_rank.ssh_addresses(), [client, server])
        for malformed in ([client, None], [client, client], ["127.0.0.1", server], [client, "fd00::1"]):
            with self.subTest(addresses=malformed), self.assertRaises(qualify_rank.QualificationError):
                qualify_rank.management_addresses(malformed)

    def test_route_must_use_an_interface_with_the_ssh_connection_address(self):
        for addresses in (["192.0.2.1", "192.0.2.2"], ["fd01::1", "fd01::2"]):
            v6 = ":" in addresses[0]
            route = subprocess.CompletedProcess([], 0, b'[{"dev":"mgmt0"}]', b"")
            with self.subTest(addresses=addresses), patch.object(qualify_rank.subprocess, "run", return_value=route), \
                    patch.object(qualify_rank, "current_addresses", return_value=[
                        {"family": "inet6" if v6 else "inet", "local": addresses[0]}]):
                self.assertEqual(qualify_rank.bootstrap_interface(addresses),
                                 ("mgmt0", "AF_INET6" if v6 else "AF_INET"))
                with self.assertRaisesRegex(qualify_rank.QualificationError, "direct management route"):
                    qualify_rank.bootstrap_interface(addresses[::-1])

    def test_custom_tailnet_interface_requires_the_client_address_on_exactly_one_netdev(self):
        client = subprocess.CompletedProcess([], 0, "100.64.0.2\n", "")
        row = {"ifname": "tun-mgmt", "addr_info": [{"family": "inet", "local": "100.64.0.2"}]}
        for rows in ([row], [row, dict(row, ifname="other")]):
            output = subprocess.CompletedProcess([], 0, json.dumps(rows).encode(), b"")
            with self.subTest(rows=rows), patch.object(Path, "exists", return_value=False), \
                    patch.object(qualify_rank, "require_tailscale", return_value="tailscale"), \
                    patch.object(qualify_rank.subprocess, "run", side_effect=[client, output]):
                if len(rows) == 1:
                    self.assertEqual(qualify_rank.bootstrap_interface(None), ("tun-mgmt", "AF_INET"))
                else:
                    with self.assertRaisesRegex(qualify_rank.QualificationError, "Tailscale network"):
                        qualify_rank.bootstrap_interface(None)


if __name__ == "__main__":
    unittest.main()
