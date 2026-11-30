"""Guide a Spark through local setup and verify a declared two-node membership."""

import argparse
from contextlib import ExitStack
from functools import cache, partial
from pathlib import Path
import uuid

from . import commission, setup_artifacts, setup_state, setup_sudo
from .fabric_profile import current_evidence
from .transport import LOCAL


ROLES = ("standalone", "first", "join")


def add_parser(commands, destination):
    setup = commands.add_parser("setup", help="set up this Spark after NVIDIA first boot", allow_abbrev=False)
    actions = setup.add_mutually_exclusive_group()
    for mode in ("plan", "apply"):
        actions.add_argument("--" + mode, dest="action", action="store_const", const=mode)
    setup.add_argument("--role", choices=ROLES)
    setup.add_argument("--cluster-only", action="store_true",
                       help="stage management, GPU runtime and role membership on existing Sparks")
    setup.add_argument("--passwordless-sudo", action=argparse.BooleanOptionalAction, default=None,
                       help="set and remember passwordless sudo for the local sparkle admin (full setup default: on)")
    setup.add_argument("--cluster", help="new cluster name or the existing cluster's handoff")
    setup.add_argument("--peer", type=destination, help="permitted USER@DNS of the first Spark for joining")
    setup.add_argument("--port", type=int, choices=(0, 1), help="QSFP socket on both Sparks (default 0)")
    setup.add_argument("--runtime-bundle", type=Path, metavar="DIR",
                       help="use this trusted ARM64 NCCL bundle in place of the release’s #nccl-portable output")


def add_assisted(commands, destination):
    join = commands.add_parser("join", help="complete a declared join from an authorized fleet workstation")
    actions = join.add_mutually_exclusive_group(required=True)
    for mode in ("plan", "apply"):
        actions.add_argument("--" + mode, dest="action", action="store_const", const=mode)
    join.add_argument("peers", type=destination, nargs=2, metavar="USER@PEER", help="first Spark, then joining Spark")
    join.add_argument("--runtime-bundle", type=Path, metavar="DIR")
    join.set_defaults(assisted=True)


def role_selection(args, saved):
    if args.role:
        return args.role
    if saved and args.action:
        return saved["role"]
    print("What are you setting this Spark up to do?")
    print("  1. Standalone Spark\n  2. First member of a new cluster\n  3. Join an existing cluster")
    if saved:
        print(f"Press Enter to resume this Spark's {saved['role']} setup.")
    choice = input("Choose standalone, first or join: ").strip().lower()
    if not choice and saved:
        return saved["role"]
    choices = {**dict(zip(("1", "2", "3"), ROLES)), **{role: role for role in ROLES}}
    if choice not in choices:
        raise ValueError("Choose standalone, first or join. For scripting, pass --role and --plan or --apply.")
    return choices[choice]


def intent_fields(args, role, saved):
    previous = saved if saved and saved["role"] == role else {}
    cluster = previous.get("cluster")
    name = previous.get("name")
    peer = previous.get("peer")
    first_gpu = previous.get("expected_first")
    port = args.port if args.port is not None else previous.get("port")
    selection = args.cluster
    if role == "standalone" and (selection or args.peer or port is not None):
        raise ValueError("Cluster, peer and port options require a cluster role")
    if role != "join" and args.peer:
        raise ValueError("A first member can be set up before its sibling. --peer is for joining.")
    if role == "first":
        if not selection and not previous and args.action is None:
            selection = input("New cluster name (Enter to generate an ID): ").strip()
        if selection:
            try:
                cluster = str(uuid.UUID(selection))
            except ValueError:
                name = selection
    if role == "join":
        if not selection and not cluster:
            selection = input("Paste the first Spark's cluster handoff: ").strip()
        if selection:
            parts = selection.split("/")
            if len(parts) > 3:
                raise ValueError("Use the cluster ID or UUID/GPU/PORT handoff from the first Spark")
            cluster = str(uuid.UUID(parts[0]))
            if len(parts) >= 2:
                first_gpu = parts[1]
            if len(parts) == 3:
                selected_port = int(parts[2])
                if port is not None and selected_port != port:
                    raise ValueError("Selected port differs from the first Spark's handoff")
                port = selected_port
        peer = args.peer or peer or input("First Spark's permitted USER@DNS: ").strip()
        account, _, host = peer.partition("@")
        if not commission.ACCOUNT.fullmatch(account) or not commission.dns_name(host):
            raise ValueError("Expected the permitted Unix account and the first Spark's assigned Tailscale DNS name")
    return dict(role=role, cluster=cluster, name=name, peer=peer, port=port, expected_first=first_gpu)


def local_ready(node, state):
    return (state and state.get("ready") and state.get("boot") == node["boot_digest"]
            and node.get("environment_status") == "no-change"
            and state.get("environment") == node.get("release_fingerprint"))


def check_node(node):
    if node["issues"] or not node.get("gpu_digest") or not node.get("boot_digest"):
        raise ValueError("Setup requires a verified DGX Spark, its local account, GPU identity and boot identity")


def handoff(state):
    print("On this Spark, run ./sparkwerx management handoff to show the private Unix account, "
          "assigned DNS name and device ID. Give the verified login to the joining operator.")
    if state.get("partner"):
        print("A sibling is recorded. A live pair check requires both members.")
        return
    print("First member ready. Prepare the second Spark and choose Join an existing cluster.")
    socket = state["port"]
    position = " (nearest the ordinary Ethernet jack)" if socket == 0 else ""
    print(f"Before joining, connect the NVIDIA cluster cable to QSFP port {socket}{position} on both Sparks.")
    print("Keep the ordinary management network connected during the join.")
    if state.get("name"):
        print("Cluster name:", state["name"])
    print("Cluster handoff:", f"{state['cluster']}/{state['gpu']}/{state['port']}")


def validate_members(first, joining, first_gpu, join_gpu):
    if not first or first["role"] != "first" or first["gpu"] != first_gpu or not first["ready"]:
        raise ValueError("The selected first Spark has no matching first-member setup with verified local GPU readiness")
    if not joining or joining["role"] != "join" or joining["gpu"] != join_gpu:
        raise ValueError("The additional Spark must first select Join an existing cluster in its local wizard")
    if first["cluster"] != joining["cluster"] or first_gpu == join_gpu:
        raise ValueError("The selected first member or cluster differs from the joining Spark's handoff")
    if joining.get("expected_first") not in (None, first_gpu):
        raise ValueError("The first Spark's physical GPU differs from the supplied cluster handoff")
    if first.get("partner") not in (None, join_gpu) or joining.get("partner") not in (None, first_gpu):
        raise ValueError("An existing membership names a different physical Spark. Reassignment needs separate review.")
    if first["port"] != joining["port"]:
        raise ValueError("Members selected different QSFP sockets. Check the first Spark's handoff and cable.")


def assisted_hint(first, port):
    print(f"Direct join could not reach {first}. Keep both Sparks on their normal management network.")
    print(f"Connect matching QSFP socket {port} on both Sparks. From a workstation authorized to reach both, run")
    print(f"  ./sparkwerx cluster join --plan {first} USER@JOINING-SPARK")
    print("Review that plan, then repeat with --apply. Each node's existing login policy remains in effect.")


def member_receipt(peers, states):
    first, joining = states
    proof = first.get("proof")
    if (not proof or proof != joining.get("proof") or first.get("partner") != joining["gpu"]
            or joining.get("partner") != first["gpu"]):
        return None
    for peer, state in zip(peers, states):
        record = setup_state.request(peer, "receipt", gpu=state["gpu"], cluster=state["cluster"],
                                     partner=state["partner"], port=state["port"])
        if not record or setup_state.receipt_digest(record) != proof:
            return None
    return record


def join_pair(first_peer, join_peer, action, program, bundle=None, proposed=None, *, runtime=None):
    # Direct setup executes rank zero on this Spark. Fleet-assisted setup preserves the explicit argument order.
    direct = join_peer == LOCAL
    peers = [join_peer, first_peer] if direct else [first_peer, join_peer]
    order = [1, 0] if direct else [0, 1]
    if first_peer == join_peer:
        raise ValueError("Choose two distinct Sparks")
    if not proposed:
        # The authenticated first member's declaration supplies the socket for an assisted run.
        inventory = commission.inspect_nodes([first_peer], program)
        check_node(inventory[0])
        first_state = setup_state.request(first_peer, "read", gpu=inventory[0]["gpu_digest"])
        if not first_state or first_state["role"] != "first":
            raise ValueError("The first destination has no first-member declaration")
        port = first_state["port"]
    else:
        port = proposed["port"]
    nodes = commission.inspect_nodes(peers, program, port, True)
    if direct and nodes[order[0]].get("inspection_error"):
        assisted_hint(first_peer, port)
        return 1
    for node in nodes:
        check_node(node)
    first_node, joining_node = (nodes[i] for i in order)
    try:
        first = setup_state.request(first_peer, "read", gpu=first_node["gpu_digest"])
    except RuntimeError:
        if direct:
            assisted_hint(first_peer, port)
            return 1
        raise
    joining = proposed if proposed is not None else setup_state.request(join_peer, "read", gpu=joining_node["gpu_digest"])
    validate_members(first, joining, first_node["gpu_digest"], joining_node["gpu_digest"])
    print("Verified local setup scopes:", f"first {first['ready_scope']}, joining {joining['ready_scope'] or 'pending'}")
    if not direct and not joining.get("expected_first") and not joining.get("partner") and first_peer != joining["peer"]:
        raise ValueError("Use the first login recorded by the joining Spark, or supply its full physical handoff locally")
    changed_login = first_peer != joining["peer"]
    if changed_login:
        print("The first member's login changed. Its saved address can be updated after both GPUs verify.")
    reciprocal = (first.get("partner") == joining["gpu"] and joining.get("partner") == first["gpu"]
                  and first.get("proof") and first["proof"] == joining.get("proof"))
    print("Membership:", "previous mutual proof recorded" if reciprocal else "pending mutual proof")
    if action == "apply" and not joining["ready"]:
        raise ValueError("Complete the joining Spark's local management and GPU checks before recording a pair")
    outcome = {}
    receipt = member_receipt([first_peer, join_peer], [first, joining]) if action == "plan" else None
    if runtime is not None:
        # Apply selects the runtime only after commissioning accepts the live fabric.
        bundle = cache(partial(runtime.for_peer, apply=action == "apply"))
    rc = commission.handle_pair(peers, nodes, port, action, program, False, True, bundle, outcome, receipt or {})
    if action == "plan":
        config = outcome.get("configuration", "insufficient")
        current_members = local_ready(first_node, first) and local_ready(joining_node, joining)
        settled = current_members and receipt and outcome.get("current_proof")
        if config == "no-change" and (changed_login or not settled):
            config = "changes"
        print("Join plan:", config)
        return rc or int(config == "insufficient")
    if rc:
        return rc
    receipt = outcome.get("receipt")
    if not receipt:
        raise ValueError("The collective did not produce a verified receipt")
    proof = setup_state.receipt_digest(receipt)
    try:
        for peer, own, other, live in ((first_peer, first, joining, first_node),
                                       (join_peer, joining, first, joining_node)):
            locator = {"first_login": first_peer} if own["role"] == "join" and changed_login else {}
            setup_state.request(peer, "accept", gpu=own["gpu"], role=own["role"], cluster=own["cluster"],
                                partner=other["gpu"], port=port, proof=proof, receipt=receipt,
                                expected_proof=own.get("proof"), boot=live["boot_digest"],
                                environment=live["release_fingerprint"], **locator)
        for peer, own, other in ((first_peer, first, joining), (join_peer, joining, first)):
            accepted = setup_state.request(peer, "read", gpu=own["gpu"])
            if not accepted or accepted.get("proof") != proof or accepted.get("partner") != other["gpu"]:
                raise ValueError("Membership receipt changed during verification")
            if own["role"] == "join" and changed_login and accepted.get("peer") != first_peer:
                raise ValueError("The joining member did not confirm the verified first login")
    except (OSError, RuntimeError, ValueError) as error:
        print("Collective verified. Membership reconciliation is incomplete. Repeat the same apply to repair both records.")
        raise ValueError(str(error)) from error
    print("Cluster membership verified and recorded on both Sparks.")
    print("For managed firmware updates, preview firmware access on each Spark with its own setup account and the sibling’s full Tailscale login.")
    return 0


def membership_observation(authorized_peer=None):
    """User-owned evidence for maintenance. Only an independently supplied destination may be contacted."""
    unknown = {"mode": "unknown", "role": None, "cluster": None, "local_gpu": None,
               "peer_gpu": None, "destination": None}
    try:
        state = setup_state.read()
        if not state or not state["ready"]:
            return unknown
        program = commission.PROBE.read_bytes()
        node = commission.inspect_nodes([LOCAL], program, display=False)[0]
        check_node(node)
        if node["gpu_digest"] != state["gpu"]:
            return unknown
        commission.inspect_environments([node])
        if not local_ready(node, state):
            return unknown
        result = {**unknown, "role": state["role"], "cluster": state["cluster"], "local_gpu": state["gpu"]}
        if state["role"] in ("standalone", "first") and not state.get("partner"):
            return {**result, "mode": state["role"]}
        if not state.get("partner") or not state.get("proof") or not authorized_peer:
            return unknown
        account, _, host = authorized_peer.partition("@")
        if not commission.ACCOUNT.fullmatch(account) or not commission.dns_name(host):
            return unknown
        peers = [LOCAL, authorized_peer]
        nodes = commission.inspect_nodes(peers, program, state["port"], True, display=False)
        if commission.identity_issue(nodes) or commission.link_state(nodes, state["port"]) != "connected-unverified":
            return unknown
        if [n["gpu_digest"] for n in nodes] != [state["gpu"], state["partner"]]:
            return unknown
        other = setup_state.request(authorized_peer, "read", gpu=state["partner"])
        if not other or not other["ready"]:
            return unknown
        if state["role"] == "first":
            validate_members(state, other, state["gpu"], other["gpu"])
        else:
            validate_members(other, state, other["gpu"], state["gpu"])
        if not commission.inspect_environments(nodes) or not local_ready(nodes[1], other):
            return unknown
        record = member_receipt(peers, [state, other])
        paths = commission.existing_endpoints(nodes, state["port"])
        if not paths or not record or not current_evidence(record, nodes, paths, state["port"]):
            return unknown
        return {**result, "mode": "pair", "peer_gpu": other["gpu"], "destination": authorized_peer,
                "port": state["port"]}
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return unknown


def run(args):
    program = commission.PROBE.read_bytes()
    bundle = None
    if args.runtime_bundle:
        from .standalone_bundle import read_bundle
        bundle = read_bundle(args.runtime_bundle)
    if getattr(args, "assisted", False):
        return join_pair(*args.peers, args.action, program, bundle)
    from .setup_runtime import SetupRuntime
    with ExitStack() as stack:
        runtime = SetupRuntime(stack, bundle, args.cluster_only)
        return run_local(args, program, runtime)


def run_local(args, program, runtime):
    from . import setup_providers
    if args.cluster_only and args.passwordless_sudo is not None:
        raise ValueError("Choose full setup to change the passwordless sudo preference.")
    saved = setup_state.read()
    role = role_selection(args, saved)
    fields = intent_fields(args, role, saved)
    contact = fields["peer"]
    if saved and saved["role"] == role == "join" and contact != saved["peer"]:
        if not (saved.get("partner") or fields["expected_first"]):
            raise ValueError("Supply the first Spark's UUID/GPU/port handoff to verify its changed login")
        # Retain the old locator across failures. Pair acceptance publishes the new one with the proof.
        fields["peer"] = saved["peer"]
    node = commission.inspect_nodes([LOCAL], program)[0]
    check_node(node)
    proposed = setup_state.propose_intent(saved, node["gpu_digest"], **fields)
    print("Selected role:", role)
    if saved and saved.get("cluster"):
        print("A cluster ID is recorded for this role.")
        print("Recorded QSFP socket:", saved["port"])
    if proposed.get("partner"):
        print("A previous pair membership exists. Current health requires live verification of both members.")
    cluster_only = args.cluster_only
    print("Requested setup scope:", "cluster-only" if cluster_only else "full factory baseline")
    if saved and saved.get("ready_scope"):
        print("Previously verified setup scope:", saved["ready_scope"])
    if not saved or saved["role"] != role:
        from .firmware_topology import ensure_role_transition
        ensure_role_transition()
    preference = None if cluster_only else setup_sudo.select(node["account"], args.passwordless_sudo)
    stage = setup_providers.plan(role, cluster_only=cluster_only, sudo_preference=preference)
    if stage not in ("no-change", "changes", "insufficient", setup_artifacts.NEEDS_ADMIN):
        raise ValueError("The local baseline provider returned an unknown plan")
    commission.handle_standalone(node, "plan", runtime.for_peer(LOCAL, apply=False))
    scope_ready = local_ready(node, saved) and (cluster_only or saved["ready_scope"] == "full")
    states = [stage, node["environment_status"], "no-change" if saved == proposed and scope_ready else "changes"]
    if preference and preference.changed:
        states.append("changes")
    overall = setup_providers.summary(states)
    print("Local setup plan:", overall)
    if args.action == "plan":
        if role == "join":
            pair = join_pair(contact, LOCAL, "plan", program, proposed=proposed, runtime=runtime)
            return pair or int(overall == "insufficient")
        if role == "first" and overall == "no-change":
            print("For the private first-member login, run ./sparkwerx management handoff on this Spark.")
            if not saved.get("partner"):
                print("Repeat setup with --apply to verify the first member and show its cluster handoff.")
        return int(overall == "insufficient")
    if args.action is None:
        if overall == "insufficient":
            print("Resolve the reported refusal and repeat setup to review a new plan.")
            return 1
        if role == "join":
            join_pair(contact, LOCAL, "plan", program, proposed=proposed, runtime=runtime)
        if input("Apply the local setup plan? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Setup stopped after preview.")
            return 0
    if overall == "insufficient":
        # A refused preview cannot authorize a different configuration. Refresh
        # the existing role's cluster evidence without enrolling a proposed role.
        if saved and saved["ready"]:
            with setup_state.local_apply_lock():
                current = setup_state.read()
                if current and current["ready"]:
                    begin = begin_local_check(node, current)
                    setup_providers.observe_management(begin)
        print("Resolve the reported refusal and repeat setup to review a new plan.")
        return 1
    with setup_state.local_apply_lock():
        if preference:
            preference.check_current()
        return apply_local(node, fields, proposed, contact, program, runtime, cluster_only=cluster_only,
                           sudo_preference=preference)


def begin_local_check(node, previous):
    begin = partial(setup_state.begin_apply, node["gpu_digest"], previous["cluster"])
    installed_environment = None
    if previous["ready"] and previous.get("boot") == node["boot_digest"]:
        # The requested full bundle can differ from the already-qualified venv.
        # Check the installed runtime independently before retaining its evidence.
        from .standalone import ADOPT_VERIFIED
        if commission.inspect_environments([node], ADOPT_VERIFIED):
            installed_environment = node["release_fingerprint"]
    begin(verified_boot=node["boot_digest"], verified_environment=installed_environment)
    return begin


def apply_local(node, fields, proposed, contact, program, runtime, *, cluster_only=False, sudo_preference=None):
    from . import setup_providers
    role = proposed["role"]
    fields["cluster"] = proposed["cluster"]
    previous = setup_state.save_intent(node["gpu_digest"], **fields)
    begin = begin_local_check(node, previous)
    if setup_providers.apply(role, cluster_only=cluster_only, invalidate_readiness=begin,
                             sudo_preference=sudo_preference):
        print("Local setup incomplete. Rerun setup after completing the reported provider step.")
        return 1
    begin()  # The next stage can replace NCCL and must prove local GPU readiness again.
    bundle = runtime.for_peer(LOCAL, apply=True)
    if commission.handle_standalone(node, "apply", bundle):
        return 1
    if not commission.inspect_environments([node], bundle):
        raise ValueError("The local runtime did not verify after apply")
    if commission.handle_standalone(node, "qualify", bundle):
        return 1
    scope = "cluster-only" if cluster_only else "full"
    if cluster_only and local_ready(node, previous) and previous["ready_scope"] == "full":
        scope = "full"  # An earlier full check still covers this boot and runtime.
    ready = setup_state.mark_ready(node["gpu_digest"], proposed["cluster"], scope=scope,
                                   boot=node["boot_digest"], environment=node["release_fingerprint"])
    if cluster_only:
        print("Local cluster readiness verified. Run ./sparkwerx setup --plan to review the full factory baseline.")
    if role == "first":
        handoff(ready)
    elif role == "join":
        return join_pair(contact, LOCAL, "apply", program, proposed=ready, runtime=runtime)
    else:
        print("Standalone Spark ready.")
    return 0
