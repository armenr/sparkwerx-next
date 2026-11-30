"""Check the capture binding against the local Tailscale daemon and the live kernel link."""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from streaming import main, seat


IP = "100.100.10.2"
REPORT = {
    "BackendState": "Running", "HaveNodeKey": True, "TUN": True, "AuthURL": "",
    "CurrentTailnet": {"Name": "example.test"},
    "TailscaleIPs": [IP, "fd7a:115c:a1e0::1"],
    "Self": {"ID": "nExample", "Online": False, "InNetworkMap": True, "TailscaleIPs": [IP, "fd7a:115c:a1e0::1"]},
}
LINK = {"ifname": "tailscale0", "flags": ["UP", "POINTOPOINT"], "operstate": "UNKNOWN",
        "addr_info": [{"family": "inet", "scope": "global", "local": IP, "prefixlen": 32}]}


class NetworkTests(unittest.TestCase):
    def address(self, report, link):
        with patch.object(seat, "require_tailscale", return_value="/fixture/tailscale"), \
                patch.object(seat, "run", side_effect=[json.dumps(report), json.dumps([link])]):
            return seat.tailscale_address()

    def test_running_enrollment_with_or_without_a_control_poll(self):
        for online in (True, False):
            for expiry in ({}, {"KeyExpiry": "2099-01-01T00:00:00Z"}):
                report = deepcopy(REPORT)
                report["Self"].update(Online=online, **expiry)
                self.assertEqual(self.address(report, LINK), IP)

    def test_revocation_expiry_pending_enrollment_and_stopped_network_hold(self):
        failures = ({"BackendState": "NeedsLogin"}, {"BackendState": "NeedsMachineAuth"},
                    {"BackendState": "Stopped"}, {"BackendState": "Starting"}, {"AuthURL": "pending"},
                    {"HaveNodeKey": False}, {"TUN": False}, {"CurrentTailnet": None},
                    {"CurrentTailnet": {"Name": ""}}, {"Self": None}, {"TailscaleIPs": []})
        for change in failures:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.address({**REPORT, **change}, LINK)
        for change in ({"Expired": True}, {"KeyExpiry": "2001-01-01T00:00:00Z"}, {"KeyExpiry": "tomorrow"},
                       {"KeyExpiry": "2099-01-01"}, {"ID": ""}, {"InNetworkMap": False},
                       {"TailscaleIPs": ["100.100.10.3"]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.address({**REPORT, "Self": {**REPORT["Self"], **change}}, LINK)

    def test_requires_matching_up_private_tailscale_interface(self):
        for change in ({"ifname": "eth0"}, {"flags": ["POINTOPOINT"]}, {"addr_info": []},
                       {"addr_info": [{"family": "inet", "scope": "global", "local": "100.100.10.3"}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.address(REPORT, {**LINK, **change})
        wrong = "192.0.2.1"
        report = {**REPORT, "Self": {**REPORT["Self"], "TailscaleIPs": [wrong]}, "TailscaleIPs": [wrong]}
        with self.assertRaises(ValueError):
            self.address(report, {**LINK, "addr_info": [{"family": "inet", "scope": "global", "local": wrong}]})

    def test_poll_loss_preserves_worker_and_observed_revocation_stops_it(self):
        active = seat.Seat("c1", 127, "gdm", "wayland")
        previous = (active, IP)
        with patch.object(main, "active_seat", return_value=active), \
                patch.object(seat, "require_tailscale", return_value="/fixture/tailscale"), \
                patch.object(seat, "run", side_effect=[json.dumps(REPORT), json.dumps([LINK]),
                                                       json.dumps({**REPORT, "BackendState": "NeedsMachineAuth"})]), \
                patch.object(main, "capture_info", return_value={"ActiveState": "active", "MainPID": "33"}), \
                patch.object(main, "listeners", return_value="verified"), patch.object(main, "stop_capture") as stop:
            self.assertEqual(main.reconcile(previous, {}, {}, "x11"), (previous, None))
            stop.assert_not_called()
            self.assertIsNone(main.reconcile(previous, {}, {}, "x11")[0])
            stop.assert_called_once_with()
