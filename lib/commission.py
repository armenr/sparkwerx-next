"""Shared discovery, configuration planning, application and GPU qualification."""

from concurrent.futures import ThreadPoolExecutor
import getpass
import json
import os
import platform
import pwd
import re
import subprocess
import sys
from pathlib import Path

from . import transport
from .transport import LOCAL
from .fabric_auth import read_passwords, run_root
from .fabric_ports import selected_paths, link_state
from .fabric_profile import plan_evidence_issue, record_qualification
from .inspect_spark import read


PROBE = Path(__file__).with_name("inspect_spark.py")


ACCOUNT = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")


def spark_model(model):
    return re.sub(r"[ _-]", "", model or "").lower() == "nvidiadgxspark"


def on_local_spark():
    if platform.system() != "Linux" or platform.machine() != "aarch64":
        return False
    return spark_model(read("/sys/class/dmi/id/product_name") or read("/proc/device-tree/model"))


def dns_name(value):
    return (isinstance(value, str) and len(value) <= 253 and
            not re.fullmatch(r"[.0-9]+", value) and
            all(LABEL.fullmatch(part) for part in value.split(".")))


def scalar(facts, key, pattern):
    value = facts.get(key)
    if isinstance(value, str) and len(value) <= 120 and re.fullmatch(pattern, value):
        return value
    return None


def observe(peer, facts, error):
    """Validate host identity and retain the probe evidence for all consumers."""
    if error:
        return {"peer": peer, "inspection_error": error, "issues": [error]}

    account = scalar(facts, "account", ACCOUNT)
    hostname = facts.get("hostname")
    hostname = hostname if dns_name(hostname) else None
    architecture = scalar(facts, "architecture", r"[A-Za-z0-9_-]+")
    model = scalar(facts, "model", r"[A-Za-z0-9_ ,.()-]+")
    release = scalar(facts, "dgx_release", r"[0-9]+(?:[.][0-9]+)+(?:[-+][A-Za-z0-9.-]+)?")
    kernel = scalar(facts, "kernel", r"[A-Za-z0-9._+-]+")
    gpu = scalar(facts, "gpu", r"[A-Za-z0-9_ ().-]+")
    issues = []
    expected_account = pwd.getpwuid(os.geteuid()).pw_name if peer == LOCAL else str(peer).split("@", 1)[0]
    if not account or account != expected_account:
        issues.append("requested Unix account could not be confirmed")
    if not hostname:
        issues.append("OS hostname unavailable")
    if architecture != "aarch64" or not spark_model(model):
        issues.append("ARM64 DGX Spark hardware could not be confirmed")
    if not gpu or not re.search(r"\bGB10\b", gpu, re.I):
        issues.append("working GB10 GPU could not be confirmed")
    if not release or not kernel:
        issues.append("DGX OS or running kernel unavailable")
    return {
        "peer": peer, "issues": issues, "account": account, "hostname": hostname,
        "architecture": architecture, "model": model, "dgx_release": release,
        "kernel": kernel, "gpu": gpu, "nix": facts.get("nix"),
        "boot_digest": scalar(facts, "boot_digest", r"[0-9a-f]{64}"),
        "gpu_digest": scalar(facts, "gpu_digest", r"[0-9a-f]{64}"),
        "ordinary_ipv4_default": facts.get("ordinary_ipv4_default"),
        "interfaces": facts.get("interfaces"), "fabric_config": facts.get("fabric_config"),
    }


def report(node):
    print("\nThis Spark (local)" if node["peer"] == LOCAL else f"\nPeer: {str(node['peer']).split('@')[1]}")
    if node.get("inspection_error"):
        print("  Inspection:", node["inspection_error"])
        return
    if node["peer"] != LOCAL:
        print(f"  Unix account: {node['account'] or 'unknown'} | OS hostname: {node['hostname'] or 'unknown'}")
    print(f"  Model: {node['model'] or 'unknown'} | Architecture: {node['architecture'] or 'unknown'}")
    print(f"  DGX OS: {node['dgx_release'] or 'unknown'} | Kernel: {node['kernel'] or 'unknown'}"
          f" | GPU: {node['gpu'] or 'unknown'}")
    nix = node["nix"]
    print("  Nix:", "present" if nix is True else "absent" if nix is False else "unknown")
    route = node["ordinary_ipv4_default"]
    print("  Ordinary physical IPv4 default route:",
          "observed" if route is True else "not observed" if route is False else "unknown")
    success = ("Local Spark and Unix account verified. Workstation SSH has not been tested by this probe."
               if node["peer"] == LOCAL else "Spark and requested SSH login verified")
    print("  Inspection:", ", ".join(node["issues"]) or success)
    if not isinstance(node["interfaces"], list) or not node["interfaces"]:
        print("  ConnectX-7 Ethernet interfaces: none visible or inventory unavailable")
        return
    for row in node["interfaces"]:
        if not isinstance(row, dict):
            continue
        name = scalar(row, "name", r"[A-Za-z0-9_.-]{1,15}") or "unknown"
        bdf = scalar(row, "pci_bdf", r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}[.][0-7]") or "unknown"
        roce = scalar(row, "roce", r"[A-Za-z0-9_.-]+") or "unknown"
        carrier = row.get("carrier")
        speed = row.get("speed_mbps")
        speed_text = f", {speed} Mb/s" if carrier is True and type(speed) is int and speed > 0 else ""
        port = row.get("qsfp_port")
        port_text = str(port) if type(port) is int and port in (0, 1) else "unknown"
        print(f"  ConnectX-7 {name}: carrier "
              f"{'up' if carrier is True else 'down' if carrier is False else 'unknown'}{speed_text}"
              f" | QSFP {port_text} | PCI {bdf} | RoCE {roce}")


def identity_issue(nodes):
    first, second = nodes
    if first["issues"] or second["issues"]:
        return "Resolve the reported node inspection issues."
    comparable = [k for k in ("gpu_digest", "boot_digest") if first.get(k) and second.get(k)]
    if any(first[k] == second[k] for k in comparable):
        return "Both destinations reported the same GPU or boot identity. Select two distinct Sparks."
    if not comparable:
        return "Could not distinguish the two machines. Check access to GPU UUIDs or boot IDs."
    return None


def read_root_fabric(peers, nodes, port, probe, passwords):
    program = (b"__name__ = 'sparkwerx_probe'\n" + probe +
               f"\nprint(json.dumps(collect_fabric({port})))\n".encode())
    for peer, node in zip(peers, nodes):
        try:
            result = run_root(peer, program, passwords[peer])
            if result.returncode:
                print(f"{peer}: sudo declined the fabric inspection or the worker could not run.")
                return False
            evidence = json.loads(result.stdout)
            for key in ("interfaces", "ordinary_ipv4_default", "fabric_config"):
                node[key] = evidence[key]
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
            print(f"{peer}: privileged fabric evidence unavailable. Check connectivity and sudo access.")
            return False
    return True


def configure_nodes(peers, action, bundle=None):
    from lib.standalone import configure
    for peer in peers:
        print(f"Node environment: {peer}", flush=True)
        status = configure(peer, action, bundle(peer) if callable(bundle) else bundle)
        if status:
            return status
    return 0


def inspect_environments(nodes, bundle=None):
    from lib.standalone import inspect_environment
    for node in nodes:
        print(f"Node environment: {node['peer']}", flush=True)
        peer = node["peer"]
        status, fingerprint = inspect_environment(peer, bundle(peer) if callable(bundle) else bundle)
        if status == "no-change" and not re.fullmatch(r"[a-f0-9]{64}", fingerprint or ""):
            status = "insufficient"
        node["environment_status"] = status
        node["release_fingerprint"] = fingerprint
    return all(node["environment_status"] == "no-change" for node in nodes)


def show_plan(nodes, fabric, action, outcome=None):
    print(f"Fabric plan: {fabric}")
    if action == "plan":
        states = [n.get("environment_status", "insufficient") for n in nodes] + [fabric]
        overall = "insufficient" if "insufficient" in states else "changes" if "changes" in states else "no-change"
        print(f"Configuration plan: {overall}")
        if outcome is not None:
            outcome["configuration"] = overall


def existing_endpoints(nodes, port):
    endpoints = [selected_paths(node["interfaces"], port) for node in nodes]
    if not all(node.get("gpu_digest") and node.get("boot_digest") for node in nodes):
        return None
    for paths in endpoints:
        if len(paths) != 2:
            return None
        if not all(scalar(row, "roce", r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}")
                   and type(row.get("mtu")) is int and row["mtu"] > 0
                   and isinstance(row.get("ipv4"), list) for row in paths):
            return None
        if paths[0]["roce"] == paths[1]["roce"]:
            return None
    return endpoints


def handle_pair(peers, nodes, port, action, probe, ask_sudo, existing, bundle=None, outcome=None,
                member_receipt=None):
    issue = identity_issue(nodes)
    state = "unknown" if issue else link_state(nodes, port)
    print(f"\nLink: {state}")
    print("Peer-to-peer reachability, RDMA and NCCL are unverified by link inspection.")
    if issue:
        show_plan(nodes, "insufficient", action, outcome)
        print("Next:", issue)
        return 1
    passwords = {}
    if ask_sudo and (action in ("rollback", "resume") or state == "connected-unverified"):
        try:
            passwords = read_passwords(peers)
        except (ValueError, EOFError, KeyboardInterrupt, getpass.GetPassWarning) as error:
            print(f"Unable to obtain local sudo approval: {error}", file=sys.stderr)
            return 1
    if action in ("rollback", "resume"):
        from lib.fabric_transaction import execute
        return execute(peers, None, action, port, passwords=passwords)

    if action in ("plan", "qualify"):
        environments_ready = inspect_environments(nodes, bundle)
        if action == "qualify" and not environments_ready:
            print("Qualification requires the verified pinned runtime on both nodes. Run onboarding first.")
            return 1
    if state != "connected-unverified":
        show_plan(nodes, "insufficient", action, outcome)
        if state == "disconnected":
            print(f"Next: Check the supported cable between port {port} on each Spark and rerun.")
        else:
            print(f"Next: Incomplete or asymmetric evidence for QSFP port {port}. "
                  "Check both cable endpoints and the Ethernet-to-RoCE mappings on both hosts.")
        return 0 if action == "plan" else 1

    endpoints = existing_endpoints(nodes, port)
    if existing:
        if not endpoints:
            show_plan(nodes, "insufficient", action, outcome)
            print("Next: Confirm both GPU and boot identities, RoCE names, MTUs and live addresses.")
            return 0 if action == "plan" else 1
        show_plan(nodes, "no-change", action, outcome)
        print("Existing-fabric profile: zero managed network changes. Qualification checks the data path.")
        if action == "plan":
            issue = (plan_evidence_issue(nodes, endpoints, port, member_receipt) if environments_ready
                     else "The pinned GPU runtime must be verified on both Sparks before checking the receipt.")
            if outcome is not None:
                outcome["current_proof"] = issue is None
            print("Qualification record for this boot and setup:", "present" if issue is None else "absent")
            if issue:
                print(" ", issue)
            return 0
        from lib.qualify import qualify
        if action == "apply":
            rc = configure_nodes(peers, "apply", bundle)
            if rc:
                return rc
            if not inspect_environments(nodes, bundle):
                print("The installed environment on one or both nodes did not verify.")
                return 1
            def save_results(results):
                receipt = record_qualification(nodes, endpoints, port, results)
                if outcome is not None:
                    outcome["receipt"] = receipt

            return qualify(peers, endpoints, on_success=save_results)
        return qualify(peers, endpoints)

    if ask_sudo:
        if not read_root_fabric(peers, nodes, port, probe, passwords):
            show_plan(nodes, "insufficient", action, outcome)
            return 1
        if link_state(nodes, port) != "connected-unverified":
            show_plan(nodes, "insufficient", action, outcome)
            print("Next: physical port evidence changed during inspection. Reinspect the pair.")
            return 1
    from lib.fabric_plan import plan_fabric
    status, lines, plans = plan_fabric(nodes, port)
    show_plan(nodes, status, action, outcome)
    for line in lines:
        print(" ", line)
    if action == "plan":
        return 0
    if status == "insufficient":
        return 1
    if action == "qualify":
        if status != "no-change":
            print("Apply the proposed fabric changes before qualifying the pair.")
            return 1
        from lib.qualify import qualify
        return qualify(peers, [selected_paths(node["interfaces"], port) for node in nodes])
    rc = configure_nodes(peers, "apply", bundle)
    if rc:
        return rc
    if not inspect_environments(nodes, bundle):
        print("The installed environment on one or both nodes did not verify.")
        return 1
    from lib.fabric_transaction import execute
    return execute(peers, plans, "apply", port, passwords=passwords)


def handle_standalone(node, action, bundle=None):
    if node["issues"]:
        print("\nStandalone: unknown")
        print("Next: Resolve the reported inspection issues, then retry.")
        return 1
    peer = node["peer"]
    print("\nStandalone: inspected")
    if action == "plan":
        inspect_environments([node], bundle)
        print("Configuration plan:", node["environment_status"])
        return int(node["environment_status"] == "insufficient")
    if action == "qualify":
        from lib.qualify import qualify
        return qualify([peer], None)
    from lib.standalone import configure
    return configure(peer, action, bundle)


def inspect_nodes(peers, program, port=None, existing=False, display=True):
    with ThreadPoolExecutor(max_workers=len(peers)) as pool:
        probes = [pool.submit(transport.inspect, peer, program, port, existing) for peer in peers]
        nodes = [observe(peer, *probe.result()) for peer, probe in zip(peers, probes)]
    if display:
        for node in nodes:
            report(node)
    return nodes
