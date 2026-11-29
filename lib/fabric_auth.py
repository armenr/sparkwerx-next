"""Run the shipped fabric operations with the selected Spark user's sudo rights."""

import getpass
import json
import shlex
import subprocess
import sys
import warnings

from .tailscale_cli import require_tailscale


# Send the password only after sudo prompts. The isolated interpreter signals
# when it is ready for the program. A cached ticket can skip the first phase.
_ASKPASS_RUNNER = r"""
import json, os, select, subprocess, sys
request = json.load(sys.stdin)
prompt = b"SPARKWERX_SUDO_PROMPT"
loader = ("import sys; sys.stdout.buffer.write(b'R'); sys.stdout.buffer.flush(); "
          "exec(compile(sys.stdin.buffer.read(), '<sparkwerx>', 'exec'))")
cmd = ["sudo", "-S", "-p", prompt.decode(), "--", "/usr/bin/python3", "-I", "-B", "-c", loader]
with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
    try:
        tail = b""
        sent = False
        while True:
            ready, _, _ = select.select([proc.stdout, proc.stderr], [], [], 30)
            if proc.stdout in ready:
                if os.read(proc.stdout.fileno(), 1) == b"R":
                    break
                sys.exit(1)
            if proc.stderr not in ready:
                sys.exit(1)
            chunk = os.read(proc.stderr.fileno(), 1024)
            if not chunk:
                sys.exit(1)
            tail += chunk
            if prompt in tail:
                if sent:
                    sys.exit(1)
                proc.stdin.write((request.pop("password") + "\n").encode())
                proc.stdin.flush()
                sent = True
                tail = b""
            tail = tail[-(len(prompt)-1):]
        output, _ = proc.communicate(input=request["program"].encode())
        sys.stdout.buffer.write(output)
        sys.exit(proc.returncode)
    finally:
        if proc.poll() is None:
            proc.kill()
"""


def read_passwords(peers):
    """Read from a local non-echoing terminal; refuse an echoed fallback."""
    if not sys.stdin.isatty():
        raise ValueError("--ask-sudo needs a local interactive terminal")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return {peer: getpass.getpass(f"sudo password for {peer}: ") for peer in peers}


def run_root(peer, program, password=None, timeout=40):
    if password is None:
        command = "sudo -n -- /usr/bin/python3 -I -B -"
        payload = program
    else:
        command = shlex.join(["python3", "-I", "-B", "-c", _ASKPASS_RUNNER])
        payload = json.dumps({"password": password, "program": program.decode()}).encode()
    return subprocess.run([require_tailscale(), "ssh", peer, command], input=payload,
                          capture_output=True, timeout=timeout)
