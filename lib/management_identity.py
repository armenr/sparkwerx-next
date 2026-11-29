"""Read the ordinary login and enrolled identity on a Tailscale SSH endpoint."""

import json
import os
import pwd
import re
import subprocess

if __package__:
    from .tailscale_cli import tailscale_cli


def enrollment_identity(node):
    if not isinstance(node, dict) or not isinstance(node.get("DNSName"), str):
        raise ValueError("The daemon did not provide an assigned DNS name.")
    dns = node["DNSName"].removesuffix(".").lower()
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    ident = node.get("ID")
    if (len(dns) > 253 or "." not in dns or re.fullmatch(r"[.0-9]+", dns)
            or not all(re.fullmatch(label, part) for part in dns.split("."))
            or not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", ident)):
        raise ValueError("Expected an assigned Tailscale DNS name and stable node ID.")
    return dns, ident


def ordinary_login(name):
    if not isinstance(name, str) or name == "root" or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", name):
        raise ValueError("Use the ordinary Unix account created on the Spark.")
    return name


def current_identity(managed, system_path):
    if os.geteuid() == 0 or os.getuid() != os.geteuid():
        raise ValueError("Run the handoff as the ordinary Unix account on the Spark without sudo.")
    account = ordinary_login(pwd.getpwuid(os.geteuid()).pw_name)
    cli = tailscale_cli(managed, system_path)
    if not cli:
        raise ValueError("The Spark's Tailscale client is unavailable. Check its management provider.")
    result = subprocess.run([cli, "status", "--json", "--peers=false"], capture_output=True, timeout=10)
    if result.returncode:
        raise ValueError("The local Tailscale daemon did not confirm its enrollment.")
    try:
        state = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise ValueError("The local Tailscale identity report was unreadable.") from None
    if not isinstance(state, dict) or state.get("BackendState") != "Running":
        raise ValueError("Complete Tailscale enrollment on the Spark and repeat the handoff.")
    dns, node = enrollment_identity(state.get("Self"))
    return account, dns, node


def report_endpoint(managed, system_path):
    # A structured refusal distinguishes an authenticated shell from a denied SSH session.
    try:
        reply = {"identity": current_identity(managed, system_path)}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        reply = {"error": "identity-unavailable"}
    print(json.dumps(reply))
