"""Reduced fixtures for the fwupd 1.9.31 / 2.0.20 JSON and D-Bus interfaces."""

import copy
import json
from subprocess import CompletedProcess
import unittest

from firmware import discovery as fw

NOW = 1_800_000_000
DEVICE = "a" * 40
COMPONENT = "com.nvidia.dgx.spark.ec.firmware"
DIGEST = "b" * 64
URI = "https://cdn.fwupd.org/downloads/firmware.xml.gz"


def release(version="0x3000d07", flags=("trusted-metadata", "is-upgrade")):
    return dict(AppstreamId=COMPONENT, RemoteId="lvfs", Vendor="NVIDIA", Version=version,
                Flags=list(flags), Checksum=["c" * 40, DIGEST],
                Locations=["https://fwupd.org/downloads/" + DIGEST + "-ec_fused.cab"])


class Factory:
    def __init__(self):
        self.files = {
            fw.DMI + "/sys_vendor": "NVIDIA\n",
            fw.DMI + "/product_name": "NVIDIA_DGX_Spark\n",
            fw.DMI + "/product_family": "DGX Spark\n",
            fw.IDENTITY: json.dumps({"company": "NVIDIA", "deviceType": "DGX Spark"}),
        }
        self.remote = dict(Id="lvfs", Kind="download", Enabled=True, MetadataUri=URI,
                           MetadataUriSig=URI + ".jcat", KeyringKind="jcat",
                           Mtime=NOW - 60, RefreshInterval=86400)
        self.device = dict(DeviceId=DEVICE, Guid=[fw.VENDOR_COMPONENTS[COMPONENT]],
                           Name="Private fixture label", Version="0x3000508",
                           Flags=["internal", "updatable", "supported", "signed-payload",
                                  "require-ac", "needs-reboot"])
        self.installed = release(self.device["Version"], ["trusted-metadata"])
        self.new = release()
        self.device["Releases"] = [self.new, self.installed]
        self.update = {**self.device, "Releases": [self.new]}
        self.results = {
            "get-remotes": (0, {"Remotes": [self.remote]}),
            "get-devices": (0, {"Devices": [self.device]}),
            "get-updates": (0, {"Devices": [self.update]}),
            "get-history": (2, {"Error": {"Domain": "FwupdError", "Code": 9,
                                          "Message": "No history"}}),
            "OnlyTrusted": (0, "b true\n"),
            "GetReportMetadata": (0, {"type": "a{ss}", "data": [
                {"PowerState": "ac", "HostProduct": "Private fixture field"}]}),
            "fwupd.service": (0, "loaded\n"),
        }
        self.calls = []

    def read(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        value = self.files[path]
        if isinstance(value, Exception):
            raise value
        return value

    def run(self, *argv):
        self.calls.append(argv)
        if argv[0] == fw.FWUPDMGR:
            self.assert_fwupd_query(argv)
            key = argv[-1]
        else:
            key = argv[-1]
        code, data = self.results[key]
        return CompletedProcess(argv, code, data if isinstance(data, str) else json.dumps(data), "")

    @staticmethod
    def assert_fwupd_query(argv):
        if tuple(argv[1:-1]) != fw.QUERY_FLAGS or argv[-1] not in {
            "get-remotes", "get-devices", "get-updates", "get-history",
        }:
            raise AssertionError(argv)

    def report(self):
        return fw.discover(self, now=NOW)

    def power_supplies(self):
        return sorted({path.rsplit("/", 1)[0] for path in self.files if path.startswith("/sys/class/power_supply/")})

    def no_upgrade(self):
        self.device["Releases"] = [self.installed]
        self.results["get-updates"] = (0, {"Devices": []})


class DiscoveryTests(unittest.TestCase):
    def test_positive_system_input_can_establish_power_when_daemon_does_not_report_it(self):
        host = Factory()
        host.results["GetReportMetadata"] = (0, {"type": "a{ss}", "data": [{}]})
        ac = "/sys/class/power_supply/pd"
        host.files.update({ac + "/type": "USB_PD", ac + "/online": "1", ac + "/scope": "Device"})
        self.assertEqual(host.report()["power"], "unknown")
        host.files[ac + "/scope"] = "System"
        self.assertEqual(host.report()["power"], "ac")
        host.files.update({"/sys/class/power_supply/bat/type": "Battery",
                           "/sys/class/power_supply/bat/status": "Discharging"})
        self.assertEqual(host.report()["power"], "battery")

    def test_native_nothing_to_do_and_dbus_failure_have_different_outcomes(self):
        host = Factory()
        host.no_upgrade()
        host.results["get-updates"] = (2, {"Error": {"Domain": "FwupdError", "Code": 9}})
        self.assertEqual(host.report()["state"], "current")
        host.results["get-updates"] = (2, {"Error": {"Domain": "g-io-error-quark", "Code": 9}})
        self.assertEqual(host.report()["state"], "unknown")

    def test_signed_catalog_candidate_has_native_identity_and_reboot_guidance(self):
        host = Factory()
        report = host.report()
        self.assertEqual(("founders-edition", "ready", "ac", "available"),
                         tuple(report[k] for k in ("platform", "provider", "power", "state")))
        self.assertEqual([], report["reasons"])
        self.assertEqual((COMPONENT, DEVICE, "lvfs", [DIGEST], "0x3000508", "0x3000d07",
                          True, True, "reboot"),
                         tuple(report["devices"][0][k] for k in (
                             "component_id", "id", "remote_id", "checksums", "installed",
                             "target", "eligible", "automatic", "activation")))
        self.assertTrue(host.calls)

    def test_older_remote_string_false_and_modern_disabled_service(self):
        for enabled in (False, "false"):
            host = Factory()
            host.remote["Enabled"] = enabled
            report = host.report()
            self.assertEqual(("disabled", "unknown"),
                             (report["provider"], report["state"]))
            self.assertFalse(report["devices"][0]["eligible"])
        host = Factory()
        host.remote["Enabled"] = "true"
        self.assertTrue(host.report()["devices"][0]["eligible"])
        for service, provider in (("masked", "disabled"), ("not-found", "missing")):
            host.results["fwupd.service"] = (0, service)
            host.calls.clear()
            self.assertEqual(provider, host.report()["provider"])
            self.assertEqual(1, len(host.calls))

    def test_missing_daemon_and_query_errors_never_count_as_current(self):
        for code, payload, provider in ((127, "", "missing"), (1, "", "unknown"),
                                         (0, [], "unknown"), (0, {"Remotes": []}, "missing")):
            host = Factory()
            host.results["get-remotes"] = (code, payload)
            report = host.report()
            self.assertEqual((provider, "unknown"), (report["provider"], report["state"]))
        for cmd in ("get-devices", "get-updates", "get-history"):
            host = Factory()
            host.no_upgrade()
            host.results[cmd] = (2, {"Error": {"Domain": "FwupdError", "Code": 6}})
            self.assertEqual("unknown", host.report()["state"], cmd)

    def test_only_stable_recent_factory_metadata_is_ready(self):
        for change in ({"MetadataUri": URI.replace("firmware.xml", "firmware-testing.xml")},
                       {"FirmwareBaseUri": "https://local.invalid"}, {"Kind": "local"},
                       {"MetadataUriSig": URI + ".asc"}):
            host = Factory()
            host.remote.update(change)
            self.assertEqual("unknown", host.report()["provider"])
        for mtime in (NOW + 1, NOW - fw.MAX_METADATA_AGE, 0, None):
            host = Factory()
            host.remote["Mtime"] = mtime
            self.assertEqual("stale", host.report()["provider"])

    def test_dmi_oem_conflict_and_no_dashboard_probe_on_unsupported_hardware(self):
        host = Factory()
        host.files[fw.DMI + "/sys_vendor"] = "Lenovo"
        report = host.report()
        self.assertEqual(("oem", "unsupported"), (report["platform"], report["state"]))
        self.assertEqual([], host.calls)
        host = Factory()
        host.files[fw.IDENTITY] = "broken"
        self.assertEqual("unknown", host.report()["platform"])
        del host.files[fw.IDENTITY]
        self.assertEqual("nvidia-system-manufacturer-and-product", host.report()["platform_evidence"])
        host.files[fw.DMI + "/product_name"] = "NVIDIA Other"
        self.assertEqual("unknown", host.report()["platform"])

    def test_observed_policy_and_power_must_authorize_installation(self):
        for policy, status in (('{"update":{"enabled":false}}', "disabled"),
                               ("", "unknown"), ("[]", "unknown"),
                               ('{"update":{"enabled":1}}', "unknown"),
                               (PermissionError(), "unknown")):
            host = Factory()
            host.files[fw.SETTINGS] = policy
            report = host.report()
            self.assertEqual(status, report["dashboard"])
            self.assertFalse(report["devices"][0]["eligible"])
        for power, expected in (("battery-discharging", "battery"), ("unknown", "unknown"),
                                ("not-connected", "unknown"), ("ac-fully-charged", "ac")):
            host = Factory()
            host.results["GetReportMetadata"][1]["data"][0]["PowerState"] = power
            report = host.report()
            self.assertEqual(expected, report["power"])
            self.assertEqual(expected == "ac", report["devices"][0]["automatic"])
        for observation in ((0, "b false"), (1, "b true")):
            host = Factory()
            host.results["OnlyTrusted"] = observation
            self.assertFalse(host.report()["devices"][0]["eligible"])

    def test_matching_installed_version_required_before_marking_current(self):
        host = Factory()
        host.no_upgrade()
        self.assertEqual("current", host.report()["state"])
        host.installed["RemoteId"] = "lvfs-testing"
        self.assertEqual("unknown", host.report()["state"])
        host.installed["RemoteId"] = "lvfs"
        host.installed["Version"] = "different"
        self.assertEqual("unknown", host.report()["state"])
        host.device["Releases"] = [host.installed, host.new]
        self.assertIn("newer-release-withheld-by-fwupd", host.report()["devices"][0]["reasons"])

    def test_release_gates_and_no_older_fallback(self):
        for change in ({"RemoteId": "local"}, {"Flags": ["trusted-metadata"]},
                       {"Flags": ["is-upgrade"]}, {"Vendor": "Other"},
                       {"AppstreamId": "com.unrelated.firmware"},
                       {"Checksum": ["c" * 40]}, {"Branch": "testing"},
                       {"Version": "--nope"}, {"Flags": ["trusted-metadata", "is-upgrade",
                                                        "blocked-approval"]}):
            with self.subTest(change=change):
                host = Factory()
                old = copy.deepcopy(host.new)
                old["Version"] = "0x3000701"
                host.update["Releases"].append(old)
                host.new.update(change)
                item = host.report()["devices"][0]
                self.assertEqual("available", item["state"])
                self.assertFalse(item["eligible"])
                self.assertNotEqual(old["Version"], item["target"])

    def test_unrelated_devices_untrusted_and_interactive_components_are_ineligible(self):
        for removed in ("internal", "signed-payload", "updatable"):
            host = Factory()
            host.device["Flags"].remove(removed)
            self.assertFalse(host.report()["devices"][0]["eligible"])
        for extra in ("affects-fde", "wildcard-install", "locked", "unsigned-payload"):
            host = Factory()
            host.device["Flags"].append(extra)
            self.assertFalse(host.report()["devices"][0]["eligible"])
        host = Factory()
        host.device["Flags"].append("only-explicit-updates")
        item = host.report()["devices"][0]
        self.assertTrue(item["eligible"])
        self.assertFalse(item["automatic"])
        host.device["Guid"] = host.update["Guid"] = ["other-capsule"]
        item = host.report()["devices"][0]
        self.assertEqual("available", item["state"])
        self.assertFalse(item["automatic"])

    def test_other_uefi_offer_remains_visible_with_target_and_requirements(self):
        host = Factory()
        host.device.update(Guid=["unmanaged"], Name="UEFI Device Firmware",
                           Protocols=["org.uefi.capsule"])
        host.update["Guid"] = host.device["Guid"]
        host.new["AppstreamId"] = "org.example.uefi.firmware"
        item = host.report()["devices"][0]
        self.assertEqual(("UEFI Device Firmware", "0x3000d07", True, "reboot", False, False),
                         tuple(item[k] for k in ("name", "target", "requires_ac", "activation",
                                                  "eligible", "automatic")))
        self.assertIn("outside-spark-component-catalog", item["reasons"])

    def test_history_pending_takes_precedence_and_version_is_reobserved_after_boot(self):
        host = Factory()
        host.no_upgrade()
        pending = dict(DeviceId=DEVICE, Modified=2, UpdateState=4,
                       Flags=["needs-shutdown"], Releases=[host.new])
        host.results["get-history"] = (0, {"Devices": [pending]})
        item = host.report()["devices"][0]
        self.assertEqual(("staged", "power-cycle", "0x3000d07", False),
                         tuple(item[k] for k in ("state", "activation", "target", "eligible")))
        host.device["Version"] = host.new["Version"]
        host.device["Releases"] = [release(host.new["Version"], ["trusted-metadata"])]
        host.results["get-history"][1]["Devices"].append(dict(DeviceId=DEVICE, Modified=3,
                                                             UpdateState=2))
        self.assertEqual("current", host.report()["state"])

    def test_pending_disappeared_device_blocks_other_installations(self):
        host = Factory()
        host.results["get-history"] = (0, {"Devices": [{"DeviceId": "f" * 40, "UpdateState": 1}]})
        report = host.report()
        self.assertEqual("staged", report["state"])
        self.assertFalse(report["devices"][0]["eligible"])

    def test_device_problems_and_failed_history_remain_visible(self):
        host = Factory()
        host.device["Problems"] = host.update["Problems"] = ["require-ac-power"]
        self.assertFalse(host.report()["devices"][0]["eligible"])
        host.device["Problems"] = host.update["Problems"] = ["update-pending"]
        self.assertEqual("staged", host.report()["state"])
        host.device["Problems"] = host.update["Problems"] = []
        host.results["get-history"] = (0, {"Devices": [{"DeviceId": DEVICE, "UpdateState": 3}]})
        self.assertEqual("unknown", host.report()["state"])

    def test_duplicate_or_disappearing_id_prevents_selection(self):
        host = Factory()
        host.results["get-devices"][1]["Devices"].append(copy.deepcopy(host.device))
        self.assertIn("ambiguous-fwupd-inventory", host.report()["reasons"])
        host = Factory()
        host.update["DeviceId"] = "f" * 40
        self.assertIn("device-inventory-changed", host.report()["reasons"])

    def test_guidance_contains_bounded_actions_and_optional_release_urgency(self):
        host = Factory()
        host.new.update(Urgency=3, UpdateMessage="<b>update</b> and contact private@example.invalid")
        host.device["Flags"].append("affects-fde")
        item = host.report()["devices"][0]
        self.assertEqual("high", item["urgency"])
        self.assertIn("disk recovery key", item["guidance"])
        self.assertIn("manufacturer's device-specific instructions", item["guidance"])
        self.assertIn("schedule a reboot", item["guidance"])
        self.assertNotIn("example.invalid", json.dumps(item))
        self.assertFalse(item["eligible"])
        del host.new["Urgency"]
        self.assertEqual("unknown", host.report()["devices"][0]["urgency"])

    def test_factory_shape_keeps_all_three_offers_in_a_mixed_inventory(self):
        host = Factory()
        devices = host.results["get-devices"][1]["Devices"]
        updates = host.results["get-updates"][1]["Devices"]
        for i in range(1, 14):
            flags = ["internal"]
            if i < 10:
                flags.append("updatable")
            row = dict(DeviceId=f"{i:040x}", Name="UEFI Device Firmware", Version="1",
                       Guid=[f"synthetic-{i}"], Flags=flags)
            if i < 3:
                flags.extend(["supported", "needs-reboot", "require-ac", "signed-payload"])
                offer = dict(release("2"), AppstreamId="org.example.test.firmware")
                row["Releases"] = [offer]
                updates.append(copy.deepcopy(row))
            devices.append(row)
        report = host.report()
        self.assertEqual(14, len(report["devices"]))
        offers = [x for x in report["devices"] if x["state"] == "available"]
        self.assertEqual(3, len(offers))
        self.assertEqual(1, sum(x["eligible"] for x in offers))
        self.assertTrue(all(x["activation"] == "reboot" and x["requires_ac"] for x in offers))

    def test_changing_live_device_constraints_blocks_this_scan(self):
        host = Factory()
        host.update["Flags"] = ["signed-payload"]
        self.assertIn("device-inventory-changed", host.report()["reasons"])

    def test_raw_private_inventory_is_excluded(self):
        host = Factory()
        host.remote.update(Password="PRIVATE", Username="PRIVATE")
        host.device.update(Serial="PRIVATE", InstanceIds=["PRIVATE"], Description="PRIVATE")
        host.new.update(Description="PRIVATE", Reports=[{"PRIVATE": "PRIVATE"}])
        self.assertNotIn("private", json.dumps(host.report()).lower())


if __name__ == "__main__":
    unittest.main()
