"""Coordinate recoverable endpoint operations over authenticated Tailscale SSH."""

import ipaddress
import json
from pathlib import Path
import re
import subprocess
import uuid

from lib.fabric_auth import run_root

LIB = Path(__file__).resolve().parent


class OperationError(ValueError):
    pass


def remote(peer, req, password=None):
    # Install modules only in the interpreter's memory. Privileged execution uses
    # the system Python in isolated mode, with no agent-installed command or grant.
    pieces = ["import sys, types, json",
              "package = types.ModuleType('lib')",
              "package.__path__ = []",
              "sys.modules['lib'] = package"]
    for name in ("fabric_ports", "inspect_spark", "fabric_plan", "apply_fabric"):
        source = (LIB / f"{name}.py").read_text(encoding="utf-8")
        pieces.extend([f"module = types.ModuleType('lib.{name}')",
                       "module.__package__ = 'lib'",
                       "sys.modules[module.__name__] = module",
                       f"package.{name} = module",
                       f"exec(compile({source!r}, {name!r}, 'exec'), module.__dict__)"])
    pieces.append(f"module.respond(json.loads({json.dumps(req)!r}))")
    try:
        result = run_root(peer, "\n".join(pieces).encode(), password=password, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        raise OperationError(f"{peer}: management connection failed or timed out") from None
    if result.returncode:
        raise OperationError(f"{peer}: check Tailscale SSH and existing noninteractive sudo access")
    try:
        reply = json.loads(result.stdout)
        if "error" in reply:
            raise OperationError(f"{peer}: {reply['error']}")
        return reply["ok"]
    except (TypeError, KeyError, json.JSONDecodeError):
        raise OperationError(f"{peer}: endpoint returned an unreadable operation result") from None


def target(host):
    return [(row["pci_bdf"], row["name"], row["roce"], row["desired_ipv4"], row["mtu"])
            for row in host["interfaces"]]


def new_spec(peers, plans, port, observed):
    hosts = {}
    for peer in peers:
        host = plans[peer]
        if host["gpu_digest"] != observed[peer]["gpu_digest"]:
            raise OperationError("GPU identity changed since the preview")
        hosts[host["gpu_digest"]] = host
    spec = {"id": uuid.uuid4().hex, "port": port, "hosts": hosts}
    validate_spec(spec, port, observed)
    return spec


def validate_spec(spec, port, observed):
    digests = {status["gpu_digest"] for status in observed.values()}
    if (len(digests) != 2 or any(not re.fullmatch(r"[a-f0-9]{64}", digest) for digest in digests)
            or set(spec["hosts"]) != digests or spec["port"] != port or not re.fullmatch(r"[a-f0-9]{32}", spec["id"])):
        raise OperationError("the pair or socket differs from the transaction")
    endpoint_addresses = []
    for digest, host in spec["hosts"].items():
        addresses = []
        rows = host["interfaces"]
        if digest != host["gpu_digest"] or len(rows) != 2:
            raise OperationError("invalid recorded GPU or path count")
        for domain, row in zip(("0000", "0002"), rows):
            address = ipaddress.IPv4Interface(row["desired_ipv4"])
            if (row["pci_bdf"] != f"{domain}:01:00.{port}"
                    or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,14}", row["name"])
                    or row["ipv4"] not in ([], [str(address)])
                    or row["persistent_ipv4"] not in ([], [str(address)])):
                raise OperationError("invalid recorded endpoint address or identity")
            addresses.append(address)
        if addresses[0].network.overlaps(addresses[1].network):
            raise OperationError("the two fabric path subnets overlap")
        endpoint_addresses.append(addresses)
    for first, second in zip(*endpoint_addresses):
        if first.ip == second.ip or first.network != second.network:
            raise OperationError("opposite endpoint addresses must be distinct and share the path subnet")


def coordinate(peers, plans, action, port, send):
    if action not in ("apply", "resume", "rollback") or len(set(peers)) != 2 or port not in (0, 1):
        raise OperationError("select a pair and a valid fabric operation and socket")
    status = {peer: send(peer, {"action": "status", "port": port}) for peer in peers}
    # Competing controllers must reserve the same first host even when operators
    # spell the pair in opposite orders. Remote prepare also checks the old ID.
    ordered = sorted(peers, key=lambda peer: status[peer]["gpu_digest"])
    identities = {status[peer]["gpu_digest"] for peer in peers}
    records = [value["record"] for value in status.values() if value["record"]]
    foreign = {peer for peer, value in status.items() if value["record"] and
               value["record"]["phase"] != "rolled-back" and set(value["record"]["spec"]["hosts"]) != identities}
    if foreign and action != "rollback":
        raise OperationError("another pair owns the selected fabric port")
    if action == "rollback":
        records = [record for record in records if set(record["spec"]["hosts"]) == identities]
    active = [record for record in records if record["phase"] != "rolled-back"]
    existing = active or (records if action != "apply" else [])
    if existing:
        spec = existing[0]["spec"]
        validate_spec(spec, port, status)
        if any(record["spec"] != spec for record in active):
            raise OperationError("the endpoints have different active transactions")
        if action == "apply" and any(target(plans[peer]) != target(spec["hosts"][value["gpu_digest"]])
                                     or plans[peer]["gpu_digest"] != value["gpu_digest"]
                                     for peer, value in status.items()):
            raise OperationError("the reviewed endpoints differ from the recorded transaction")
    elif action == "apply":
        spec = new_spec(peers, plans, port, status)
    else:
        raise OperationError("no recorded fabric transaction for this pair or socket")

    def run(peer, step):
        record = status[peer]["record"]
        return send(peer, {"action": step, "spec": spec, "port": port,
                           "expected": record["spec"]["id"] if record else None})

    if action == "apply" and not active and all(
            row["ipv4"] == row["persistent_ipv4"] == [row["desired_ipv4"]]
            for host in spec["hosts"].values() for row in host["interfaces"]):
        for peer in ordered:
            run(peer, "verify-existing")
            print(f"{peer}: direct route and interface-bound ping passed on both existing paths", flush=True)
        for peer in ordered:
            if send(peer, {"action": "status", "port": port}) != status[peer]:
                raise OperationError("the transaction changed during existing-fabric verification")
        return "verified-existing"

    if action == "rollback":
        errors = []
        for peer in reversed(ordered):
            if peer in foreign:
                print(f"{peer}: retained the other pair's independent transaction")
                continue
            try:
                run(peer, "rollback")
                print(f"{peer}: fabric rollback verified")
            except OperationError as error:
                errors.append(str(error))
        if errors:
            raise OperationError("\n".join(errors))
        return
    for step in ("prepare", "apply", "verify", "commit"):
        for peer in ordered:
            run(peer, step)
            if step == "apply":
                print(f"{peer}: live and persistent fabric addresses verified", flush=True)
            if step == "verify":
                print(f"{peer}: direct route and interface-bound ping passed on both paths", flush=True)


def execute(peers, plans, action, port, passwords=None):
    def send(peer, request):
        return remote(peer, request, (passwords or {}).get(peer))

    try:
        result = coordinate(peers, plans, action, port, send)
    except (OSError, TypeError, KeyError, ValueError) as error:
        print(str(error) if isinstance(error, OperationError) else "Invalid or unavailable fabric plan or journal.")
        print("Use --managed-ipv4 with --resume or --rollback, the same two endpoints and socket to recover any recorded progress.")
        return 1
    if result == "verified-existing":
        print("The existing managed IPv4 configuration passed verification on both endpoints.")
    elif action != "rollback":
        print("Both endpoints recorded the verified fabric configuration.")
    return 0
