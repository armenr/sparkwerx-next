"""Pair IPv4 planner fixtures. All addresses, destinations and identities are synthetic."""

from copy import deepcopy
import unittest

from lib.fabric_plan import check_host_conflicts, plan_fabric


def node(peer, digest, names=("fabric0", "fabric2"), port=0):
    rows = [{"name": name, "qsfp_port": port, "pci_bdf": f"{domain}:01:00.{port}",
             "roce": f"mlx5_{i}", "mtu": 1500, "ipv4": [], "carrier": True, "speed_mbps": 200000}
            for i, (name, domain) in enumerate(zip(names, ("0000", "0002")))]
    networks = {name: [] for name in names}
    networks["ordinary"] = ["192.0.2.42/24"]
    config = {"routes": [{"dev": "ordinary", "dst": "default"}], "networks": networks,
              "persistent": {name: {"ipv4": [], "mtu": None} for name in names}, "reason": None}
    return {"peer": peer, "gpu_digest": digest * 64, "interfaces": list(reversed(rows)),
            "ordinary_ipv4_default": True, "fabric_config": config}


def set_address(host, path, cidr, *, live=True, saved=True):
    row = next(row for row in host["interfaces"] if row["pci_bdf"].startswith(path))
    config = host["fabric_config"]
    if live:
        row["ipv4"] = [cidr]
        config["networks"][row["name"]] = [cidr]
    if saved:
        config["persistent"][row["name"]]["ipv4"] = [cidr]


class FabricPlanTests(unittest.TestCase):
    def setUp(self):
        self.nodes = [node("alice@left", "f"), node("bob@right", "a", ("ethdata0", "ethdata2"))]

    def plan(self, status, port=0):
        actual, lines, plans = plan_fabric(self.nodes, port)
        self.assertEqual(actual, status, lines)
        return lines, list(plans.values())

    def test_fresh_plan_preserves_observations_and_is_stable_in_either_order(self):
        frozen = deepcopy(self.nodes)
        lines, plans = self.plan("changes")
        self.assertEqual(frozen, self.nodes)
        expected = {
            "pci_bdf": "0000:01:00.0", "name": "fabric0", "roce": "mlx5_0",
            "mtu": 1500, "persistent_mtu": None, "ipv4": [], "persistent_ipv4": [],
            "desired_ipv4": "10.20.0.12/24",
        }
        self.assertEqual(plans[0]["interfaces"][0], expected)
        self.assertEqual([row["desired_ipv4"] for row in plans[1]["interfaces"]],
                         ["10.20.0.11/24", "10.20.1.11/24"])
        self.assertEqual(len(lines), 4)
        self.assertIn("alice@left fabric0", lines[0])
        self.assertIn("add live IPv4", lines[0])
        self.assertIn("add Netplan IPv4", lines[0])
        self.assertIn("1500", lines[0])
        self.nodes.reverse()
        self.assertEqual(self.plan("changes")[1], list(reversed(plans)))

    def test_no_change_adopts_matching_custom_addresses_and_keeps_mtu(self):
        for host, suffix in zip(self.nodes, (61, 29)):
            for path, octet in (("0000", 13), ("0002", 24)):
                set_address(host, path, f"172.23.{octet}.{suffix}/24")
            for row in host["interfaces"]:
                config = host["fabric_config"]
                row["mtu"] = config["persistent"][row["name"]]["mtu"] = 9000
                octet = row["ipv4"][0].split(".")[2]
                for dst in (f"172.23.{octet}.0/24", f"172.23.{octet}.{suffix}", f"172.23.{octet}.255"):
                    config["routes"].append({"dev": row["name"], "dst": dst})
        lines, plans = self.plan("no-change")
        self.assertTrue(all("keep live" in line and "keep Netplan IPv4" in line for line in lines))
        self.assertEqual(plans[1]["interfaces"][0]["desired_ipv4"], "172.23.13.29/24")

    def test_partial_adoption_reserves_later_path_before_allocating_first(self):
        set_address(self.nodes[0], "0002", "10.20.0.11/24", live=False)
        set_address(self.nodes[1], "0000", "10.20.15.73/24", saved=False)
        lines, plans = self.plan("changes")
        self.assertIn("keep live IPv4", lines[2])
        self.assertIn("add Netplan IPv4", lines[2])
        self.assertIn("add live IPv4", lines[1])
        self.assertIn("keep Netplan IPv4", lines[1])
        self.assertEqual([row["desired_ipv4"] for row in plans[0]["interfaces"]],
                         ["10.20.15.12/24", "10.20.0.11/24"])
        self.assertEqual(plans[1]["interfaces"][1]["desired_ipv4"], "10.20.0.12/24")
        # Reserve persistent-only intent even when the earlier path has no addresses.
        self.nodes[1] = node("bob@right", "a")
        self.assertEqual(self.plan("changes")[1][0]["interfaces"][0]["desired_ipv4"], "10.20.1.12/24")

    def test_addresses_and_overlapping_routes_on_either_host_exclude_subnets(self):
        self.nodes[1]["fabric_config"]["networks"]["other"] = ["10.20.0.5/23"]
        self.nodes[0]["fabric_config"]["routes"].extend([
            {"dev": "*", "dst": "10.20.2.128/28"}, {"dev": "ordinary", "dst": "10.20.3.11"}])
        _, plans = self.plan("changes")
        self.assertEqual([row["desired_ipv4"] for row in plans[0]["interfaces"]],
                         ["10.20.4.12/24", "10.20.5.12/24"])

    def test_pool_exhaustion_or_one_remaining_subnet_is_insufficient(self):
        self.nodes[0]["fabric_config"]["routes"].append({"dev": "other", "dst": "10.20.0.0/16"})
        self.assertEqual(self.plan("insufficient")[1], [])
        self.nodes[0]["fabric_config"]["routes"][1:] = [
            {"dev": "other", "dst": f"10.20.{octet}.1/32"} for octet in range(1, 256)]
        self.assertEqual(self.plan("insufficient")[1], [])

    def test_existing_settings_conflicting_on_other_devices_or_other_paths_hold(self):
        set_address(self.nodes[1], "0000", "10.20.7.29/24")
        for dev, dst in (("other", "10.20.0.0/20"), ("ethdata0", "10.20.7.12/32")):
            with self.subTest(dev=dev):
                self.nodes[1]["fabric_config"]["routes"].append({"dev": dev, "dst": dst})
                self.plan("insufficient")
                self.nodes[1]["fabric_config"]["routes"].pop()
        set_address(self.nodes[0], "0002", "10.20.7.35/27", live=False)
        self.plan("insufficient")

    def test_conflicting_persistent_ip_or_mtu_is_preserved(self):
        a = self.nodes[0]
        set_address(a, "0000", "10.20.1.11/24")
        set_address(a, "0000", "10.20.2.11/24", live=False)
        fields = deepcopy(a)
        self.plan("insufficient")
        self.assertEqual(a, fields)
        set_address(a, "0000", "10.20.1.11/24")
        a["fabric_config"]["persistent"]["fabric2"]["mtu"] = 9000
        self.plan("insufficient")
        a["fabric_config"]["persistent"]["fabric2"]["mtu"] = None
        a["interfaces"][0]["mtu"] = 9000
        self.plan("insufficient")

    def test_bad_subnet_pair_or_duplicate_address_is_insufficient(self):
        set_address(self.nodes[0], "0000", "10.20.1.11/24")
        for cidr in ("10.20.1.11/24", "10.20.7.12/24", "10.20.1.12/25", "10.20.1.255/24"):
            with self.subTest(cidr=cidr):
                set_address(self.nodes[1], "0000", cidr)
                self.plan("insufficient")

    def test_protected_output_on_invalid_identity_or_inventory(self):
        secret = "SENSITIVE\nFIELD"
        changes = [
            lambda host: host.update(peer=secret),
            lambda host: host.update(gpu_digest=secret),
            lambda host: host["fabric_config"].update(reason=secret),
            lambda host: host["fabric_config"]["routes"].append({"dev": "private", "dst": secret}),
            lambda host: host["fabric_config"]["networks"].update(unrelated=[secret]),
            lambda host: host["interfaces"][0].update(roce=secret),
            lambda host: host["interfaces"][0].update(name=secret),
            lambda host: host["interfaces"][0].update(ipv4=[secret]),
        ]
        for change in changes:
            with self.subTest(change=change):
                inputs = deepcopy(self.nodes)
                change(inputs[0])
                status, lines, plans = plan_fabric(inputs, 0)
                self.assertEqual((status, plans), ("insufficient", {}))
                self.assertNotIn("SENSITIVE", " ".join(lines))
                self.assertNotIn("f" * 64, " ".join(lines))

    def test_endpoint_and_management_evidence_is_required(self):
        changes = [
            lambda h: h.update(ordinary_ipv4_default=False),
            lambda h: h.update(gpu_digest="a"*64),
            lambda h: h["interfaces"][0].update(carrier=False),
            lambda h: h["interfaces"][0].update(speed_mbps=None),
            lambda h: h["interfaces"][0].update(mtu=True),
            lambda h: h["interfaces"][0].update(roce="mlx5_0"),
            lambda h: h["interfaces"].pop(),
            lambda h: h["fabric_config"]["persistent"].pop("fabric0"),
            lambda h: h["fabric_config"]["networks"].pop("fabric0"),
            lambda h: h["fabric_config"]["networks"].update(fabric0=["10.20.0.6/24"]),
            lambda h: h["fabric_config"]["routes"].append({"dev": "fabric0", "dst": "0.0.0.0/0"}),
        ]
        for change in changes:
            with self.subTest(change=change):
                inputs = deepcopy(self.nodes)
                change(inputs[0])
                self.assertEqual(plan_fabric(inputs, 0)[0], "insufficient")

    def test_runtime_conflict_check_uses_current_inventory_and_allows_partial_completion(self):
        _, plans = self.plan("changes")
        host, plan = self.nodes[0], plans[0]
        desired = plan["interfaces"][0]["desired_ipv4"]
        set_address(host, "0000", desired)
        cfg = host["fabric_config"]
        cfg["routes"].append({"dev": "fabric0", "dst": "10.20.0.0/24"})
        check_host_conflicts(plan, cfg)
        cfg["routes"].append({"dev": "other", "dst": "10.20.1.11/32"})
        with self.assertRaisesRegex(ValueError, "overlaps"):
            check_host_conflicts(plan, cfg)
        cfg["routes"].pop()
        set_address(host, "0000", "10.20.7.11/24")
        with self.assertRaisesRegex(ValueError, "unexpected live"):
            check_host_conflicts(plan, cfg)

    def test_second_socket_with_custom_names(self):
        self.nodes = [node("alice@left", "f", port=1), node("bob@right", "a", port=1)]
        _, plans = self.plan("changes", port=1)
        self.assertEqual(plans[0]["interfaces"][0]["pci_bdf"], "0000:01:00.1")
        self.plan("insufficient", port=0)


if __name__ == "__main__":
    unittest.main()
