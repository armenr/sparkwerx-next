"""Authorize use of a live wizard membership by the local firmware service."""

from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile
import uuid


DIRECTORY = Path("/var/lib/sparkwerx-firmware")
DIGEST = re.compile(r"[0-9a-f]{64}")
ERRORS = (OSError, KeyError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError)


def digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def required(condition, message):
    if not condition:
        raise ValueError(message)


def fingerprint(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def ordinary_account(name):
    from .transport import ACCOUNT

    required(isinstance(name, str) and ACCOUNT.fullmatch(name), "Specify the ordinary local setup account.")
    try:
        account = pwd.getpwnam(name)
    except KeyError:
        raise ValueError("The local setup account is unavailable.") from None
    required(account.pw_uid > 0 and account.pw_name == name, "Specify the ordinary local setup account.")
    return account


def peer_login(value):
    from .transport import valid_login

    required(valid_login(value) and not value.startswith("root@") and "." in value.split("@")[1]
             and value == value.lower(), "Supply the ordinary peer login and its full assigned Tailscale DNS name.")
    return value


def protected_package():
    # The privileged entry point is the isolated, packaged firmware launcher. Its
    # observer is the very same pinned operator closure, even under sudo or systemd.
    path = Path(__file__).absolute()
    base = path.parents[1]
    package = base.parents[1]
    required(package.parent == Path("/nix/store") and base == package / "share/sparkwerx"
             and re.fullmatch(r"[0-9abcdfghijklmnpqrsvwxyz]{32}-sparkwerx", package.name),
             "Use the installed immutable SparkWerx firmware package.")
    for part in (*reversed(path.parents), path):
        data = part.lstat()
        kind = stat.S_ISREG if part == path else stat.S_ISDIR
        sticky_store = part == Path("/nix/store") and bool(data.st_mode & stat.S_ISVTX)
        required(kind(data.st_mode) and data.st_uid == 0 and (sticky_store or not data.st_mode & 0o022),
                 "The packaged observer path is not protected.")
    return base


def tailnet_identity(peer):
    from bootstrap.management import enrollment_identity
    from .management_local import query, tailscale_cli
    from .inspect_spark import gpu_identity

    cli = tailscale_cli()
    required(cli, "The local management client is unavailable.")
    state = query(cli, "status", "--json", *([] if peer else ["--peers=false"]))
    required(state.get("BackendState") == "Running", "The local management daemon is not enrolled.")
    dns, node_id = enrollment_identity(state["Self"])
    _, gpu = gpu_identity()
    required(fingerprint(gpu), "The local physical GPU identity is unavailable.")
    result = {"local_dns": dns, "local_node": digest(node_id), "local_gpu": gpu}
    if peer:
        name = peer_login(peer).split("@")[1]
        matches = [item for item in state["Peer"].values() if isinstance(item, dict)
                   and str(item.get("DNSName", "")).rstrip(".").lower() == name]
        required(len(matches) == 1, "The authorized peer is absent or ambiguous in the local tailnet.")
        other_dns, other_id = enrollment_identity(matches[0])
        required(other_dns == name and other_id != node_id, "The authorized peer identity is ambiguous.")
        result["peer_node"] = digest(other_id)
    return result


def observer(operation, peer):
    # This runs with the operator's ordinary UID and a fixed environment. Suppress
    # CLI progress so only the versioned JSON result crosses the privilege boundary.
    required(os.geteuid() != 0, "Run the observer as the ordinary local operator.")
    with redirect_stdout(io.StringIO()):
        if operation == "network":
            result = tailnet_identity(peer)
        elif operation == "peer-gpu":
            from . import commission
            peer_login(peer)
            node = commission.inspect_nodes([peer], commission.PROBE.read_bytes(), display=False)[0]
            required(not node["issues"] and fingerprint(node.get("gpu_digest")), "Previous sibling is unavailable.")
            result = {"gpu": node["gpu_digest"]}
        elif operation == "membership":
            from .setup import membership_observation
            result = membership_observation(peer)
        else:
            raise ValueError("Unknown observation.")
    print(json.dumps(result))


def observe(host, owner, peer, operation):
    from .transport import FACTORY_PYTHON

    base = protected_package()
    source = ("import sys;sys.path.insert(0,sys.argv[1]);"
              "from lib.firmware_topology import observer;observer(sys.argv[2],sys.argv[3] or None)")
    command = [FACTORY_PYTHON, "-I", "-B", "-c", source, str(base), operation, peer or ""]
    process = host.user_command(command, owner, {"network": 25, "peer-gpu": 55, "membership": 240}[operation])
    required(process.returncode == 0 and len(process.stdout) < 8192, "Unable to verify the local operator evidence.")
    value = json.loads(process.stdout)
    required(isinstance(value, dict), "Unable to verify the local operator evidence.")
    return value


def network(host, owner, peer, expected=None):
    from bootstrap.management import enrollment_identity

    owner_info = ordinary_account(owner)
    if peer:
        peer_login(peer)
    result = observe(host, owner, peer, "network")
    # enrollment_identity validates the full DNS name separately from the stable node ID.
    dns, _ = enrollment_identity({"DNSName": result["local_dns"], "ID": result["local_node"]})
    identity = {"owner": owner, "uid": owner_info.pw_uid, "local_gpu": result["local_gpu"],
                "local_destination": f"{owner}@{dns}",
                "local_node": result["local_node"], "peer_destination": peer, "peer_node": result.get("peer_node")}
    required(fingerprint(identity["local_gpu"]) and fingerprint(identity["local_node"]) and (fingerprint(identity["peer_node"]) if peer
             else identity["peer_node"] is None), "Unable to verify the management device identity.")
    if expected is not None:
        required(identity == expected, "The authorized account or management device has changed.")
    return identity


def candidate(host, owner, peer, expected=None):
    net = network(host, owner, peer, expected)
    facts = observe(host, owner, peer, "membership")
    mode, member = facts["mode"], facts["local_gpu"]
    required(member == net["local_gpu"], "Complete local setup and verify its current physical membership.")
    local = [member, net["local_node"], net["local_destination"]]
    scope = {"verified": True, "mode": mode, "member_id": member, "local_account": owner}
    if mode == "standalone" and facts["role"] == "standalone" and peer is None:
        generation = digest(["sparkwerx-firmware/1", "standalone", local])
    else:
        other, role, port = facts["peer_gpu"], facts["role"], facts.get("port")
        required(mode == "pair" and role in ("first", "join") and facts["destination"] == peer and peer
                 and fingerprint(other) and other != member and type(port) is int and port in (0, 1),
                 "Finish mutual commissioning and authorize the verified sibling from this Spark.")
        cluster = str(uuid.UUID(facts["cluster"]))
        coordinator = member if role == "first" else other
        members = sorted([local, [other, net["peer_node"], peer]])
        generation = digest(["sparkwerx-firmware/1", "pair", cluster, coordinator, port, members])
        scope.update(peer_id=other, coordinator_id=coordinator, port=port,
                     local_destination=net["local_destination"], peer_destination=peer)
    if peer:
        network(host, owner, peer, net)
    scope["generation"] = generation
    return net, scope


def marker(report):
    value = report.get("permission")
    if value is not None:
        required(isinstance(value, dict) and fingerprint(value.get("binding")) and fingerprint(value.get("member_id"))
                 and type(value.get("held")) is bool, "Unrecognized firmware access marker.")
    return value


def idle(report):
    required(isinstance(report, dict) and report.get("schema") == 1, "The firmware report is unavailable.")
    receipt = report.get("receipt")
    required(report.get("grant") is None and (receipt is None or isinstance(receipt, dict)
             and receipt.get("phase") in ("verified", "declined")),
             "Reconcile the outstanding firmware grant or update on its original members first.")


def ensure_role_transition():
    """An active allowance or unresolved flash must keep its original role recoverable."""
    try:
        DIRECTORY.lstat()
    except FileNotFoundError:
        return
    try:
        from firmware.report import read_state
    except ImportError as error:
        raise ValueError("The installed firmware report reader is required to verify a role change.") from error
    report = read_state(DIRECTORY)
    idle(report)
    current_marker = marker(report)
    required(current_marker is not None or not policies_present(),
             "Recover the missing firmware journal marker before changing this Spark’s setup role.")
    required(current_marker is None or current_marker["held"],
             "Run firmware access hold locally before changing this Spark’s setup role.")


def policies_present():
    try:
        return any(p.name.startswith("access-") and p.suffix == ".json" for p in DIRECTORY.iterdir())
    except FileNotFoundError:
        return False


def policy_file(generation):
    required(fingerprint(generation), "Invalid firmware permission fingerprint.")
    return DIRECTORY / ("access-" + generation + ".json")


def load_policy(generation):
    path = policy_file(generation)
    info = path.lstat()
    required(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
             and stat.S_IMODE(info.st_mode) == 0o600 and info.st_size < 8192, "Unsafe firmware access policy.")
    record = json.loads(path.read_bytes())
    required(record["generation"] == generation and type(record["recovery_ready"]) is bool,
             "Firmware access record does not match its published permission.")
    return record


def save_policy(record):
    path = policy_file(record["generation"])
    # Host.lock has already checked the root-owned directory. Publish the private
    # policy first. Only its matching public marker can make it active.
    if path.exists() and load_policy(record["generation"]) == record:
        return
    with tempfile.NamedTemporaryFile(dir=DIRECTORY, delete=False) as output:
        tmp = Path(output.name)
        try:
            os.fchmod(output.fileno(), 0o600)
            output.write((json.dumps(record, sort_keys=True) + "\n").encode())
            output.flush()
            os.fsync(output.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    directory_fd = os.open(DIRECTORY, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def current(host):
    active = marker(host.load())
    if active is None or active["held"]:
        return None
    policy = load_policy(active["binding"])
    net = policy["network"]
    _, scope = candidate(host, net["owner"], net["peer_destination"], net)
    if scope["generation"] != active["binding"] or scope["member_id"] != active["member_id"]:
        return None
    return dict(scope, recovery_ready=policy["recovery_ready"])


def read_topology():
    from firmware.host import Host

    try:
        if os.geteuid() == 0 and not sys.flags.isolated:
            return None
        return current(Host())
    except ERRORS:
        return None


def read_peer(host, net):
    # Resolve the pinned node identity again immediately before sending the fixed
    # ordinary-account firmware report request, including during an old-cohort hold.
    network(host, net["owner"], net["peer_destination"], net)
    report = host.remote(net["peer_destination"], net["owner"])
    network(host, net["owner"], net["peer_destination"], net)
    idle(report)
    return marker(report)


def old_peer(host, policy, active, *, changing):
    net = policy["network"]
    if not net["peer_destination"]:
        return
    network(host, net["owner"], net["peer_destination"], net)
    identified = observe(host, net["owner"], net["peer_destination"], "peer-gpu")
    required(identified.get("gpu") == policy["peer_id"], "Previous sibling’s physical identity changed.")
    other = read_peer(host, net)
    if other is None:
        required(not changing and policy["coordinator"], "Previous sibling has no verifiable permission record.")
        return
    required(other["member_id"] == policy["peer_id"], "Previous sibling identity changed.")
    if other["binding"] == active["binding"]:
        if changing or not policy["coordinator"]:
            required(other["held"], "Place firmware access on hold at the original coordinator first, then its sibling.")
    else:
        # Only a previously acknowledged hold can release this side to the next topology.
        required(active["held"] and other.get("retired") == active["binding"],
                 "The previous sibling has not confirmed retirement of this permission.")


def invalidate_report(report):
    report.update(scope=None, recovery_ready=False, auto_ready=False, gpu_idle=False, work_idle=False)


def configure(args, host, apply):
    account, peer = args.owner, args.peer
    report = host.load()
    idle(report)
    active = marker(report)
    required(active is not None or not policies_present(),
             "The firmware journal lost its allowance marker. Reconcile its protected state before reauthorizing.")
    net, scope = candidate(host, account, peer)
    binding, member = scope["generation"], scope["member_id"]
    if active and (active["binding"] != binding or active["member_id"] != member):
        required(active["held"], "Place the old firmware allowance on hold before changing membership.")
        if apply:
            old_peer(host, load_policy(active["binding"]), active, changing=True)
    if peer:
        other = read_peer(host, net)
        required(other is None or other["held"] or
                 (other["binding"] == binding and other["member_id"] == scope["peer_id"]),
                 "The sibling has an active allowance for another membership.")
    if not apply:
        print(f"Verified {scope['mode']} membership. Recovery route assurance is "
              + ("requested." if args.recovery_ready else "off."))
        return
    record = {"generation": binding, "network": net, "recovery_ready": args.recovery_ready,
              "peer_id": scope.get("peer_id"), "coordinator": scope.get("coordinator_id", member) == member}
    updated = {"binding": binding, "member_id": member, "held": False}
    if active and active["binding"] != binding:
        updated["retired"] = active["binding"]
    elif active and active.get("retired"):
        updated["retired"] = active["retired"]
    previous = load_policy(binding) if updated == active else None
    if previous and previous["network"] != net:
        raise ValueError("Place the old firmware allowance on hold before changing its management account.")
    if updated != active or previous != record:
        if active is None:
            # Reserve the first binding as held before creating any private sidecar.
            # A crash can resume this generation; a lost journal can never masquerade as first setup.
            invalidate_report(report)
            report["permission"] = dict(updated, held=True)
            host.save(report)
        save_policy(record)
        invalidate_report(report)
        report["permission"] = updated
        host.save(report)
    print("Firmware access allowance recorded. Recovery route assurance is "
          + ("on." if args.recovery_ready else "off."))


def dispatch(args, host):
    protected_package()
    action = args.access_action
    if action == "plan":
        configure(args, host, False)
        return 0
    required(os.geteuid() != 0 or sys.flags.isolated, "Use the isolated installed firmware launcher for root operations.")
    with host.lock():
        if action == "allow":
            configure(args, host, True)
        elif action == "hold":
            report = host.load()
            idle(report)
            active = marker(report)
            if active and not active["held"]:
                old_peer(host, load_policy(active["binding"]), active, changing=False)
                invalidate_report(report)
                report["permission"] = dict(active, held=True)
                host.save(report)
            print("Firmware updates are on hold on this Spark.")
        else:
            raise ValueError("Unknown firmware access action.")
    return 0


def add_arguments(commands):
    access = commands.add_parser("access", help="authorize firmware use of the current verified setup membership")
    actions = access.add_subparsers(dest="access_action", required=True)
    for action in ("plan", "allow"):
        cmd = actions.add_parser(action)
        cmd.add_argument("--owner", required=True, help="ordinary Unix account that completed setup on this Spark")
        cmd.add_argument("--peer", help="independently authorized sibling USER@TAILNET-FQDN for a verified pair")
        cmd.add_argument("--recovery-ready", action="store_true", help="confirm access to a working physical recovery route")
    actions.add_parser("hold", help="hold updates before a member change; hold the coordinator first")
