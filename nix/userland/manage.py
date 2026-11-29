"""Operate a trusted private Home Manager flake on the current Linux account."""

import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

NIX = ["nix", "--extra-experimental-features", "nix-command flakes"]


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def link(path):
    if path.is_symlink():
        return os.readlink(path)
    if path.exists():
        raise ValueError(f"An existing file or directory occupies {path}.")
    return None


def replace_link(path, target):
    if link(path) == target:
        return
    if target is None:
        path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        temp = Path(tmp) / "link"
        temp.symlink_to(target)
        os.replace(temp, path)


def write_receipt(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(value, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def leaves(generation):
    if generation is None:
        return {}
    root = (Path(generation) / "home-files").resolve(strict=True)
    result = {}
    for directory, dirs, files in os.walk(root):
        children = list(files)
        for name in list(dirs):
            if (Path(directory) / name).is_symlink():
                children.append(name)
                dirs.remove(name)
        for name in children:
            leaf = Path(directory) / name
            result[str(leaf.relative_to(root))] = str(leaf)
    return result


class Account:
    def __init__(self):
        account = pwd.getpwuid(os.getuid())
        self.home = Path(account.pw_dir)
        if Path.home() != self.home:
            raise ValueError("Run as the target account with its normal HOME.")
        state = Path(os.environ.get("XDG_STATE_HOME") or self.home / ".local/state")
        if not state.is_absolute():
            raise ValueError("XDG_STATE_HOME must be an absolute path.")
        self.state = state / "sparkwerx/userland"
        self.current = state / "home-manager/gcroots/current-home"
        xdg_profiles = state / "nix/profiles"
        old_profiles = Path(os.environ.get("NIX_STATE_DIR", "/nix/var/nix")) / "profiles/per-user" / account.pw_name
        self.profiles = xdg_profiles if xdg_profiles.is_dir() or not old_profiles.is_dir() else old_profiles
        self.selector = self.profiles / "home-manager"
        self.default = self.profiles / "profile"
        self.pending = self.state / "pending.json"
        self.retained = self.state / "last.json"

    @contextlib.contextmanager
    def lock(self):
        if os.getuid() == 0:
            raise ValueError("Run user profile changes from the target's unprivileged account.")
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.state / "lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def managed_file(self, name):
        path = self.home / name
        if Path(name).is_absolute() or ".." in Path(name).parts or path.parent.resolve() != path.parent:
            raise ValueError(f"Unsupported managed path or symlinked parent: {name}")
        return path

    def snapshot(self, candidate):
        previous = link(self.current)
        if self.selector.exists() and str(self.selector.resolve()) != previous:
            raise ValueError("The Home Manager selection differs from the running generation.")
        if previous and not self.selector.exists():
            raise ValueError("The active Home Manager generation is missing its selection.")
        before_files = leaves(previous)
        new_files = leaves(candidate)
        owned = {}
        for name in sorted(before_files.keys() | new_files.keys()):
            observed = link(self.managed_file(name))
            if observed is not None and observed != before_files.get(name):
                raise ValueError(f"Home Manager would replace an independently owned path: {name}")
            owned[name] = {"before": observed, "candidate": new_files.get(name)}
        return {
            "previous": previous, "candidate": candidate, "files": owned,
            "selector": link(self.selector), "default": link(self.default),
            "previousDefault": str(self.default.resolve()) if self.default.exists() else None,
        }

    def verify(self, receipt):
        generation = receipt["candidate"]
        if link(self.current) != generation or str(self.selector.resolve()) != generation:
            raise ValueError("Home Manager's active generation differs from the built candidate.")
        for name, expected in receipt["files"].items():
            if link(self.managed_file(name)) != expected["candidate"]:
                raise ValueError(f"Home Manager file verification failed: {name}")
        path = (Path(generation) / "home-path").resolve()
        if str(path) not in package_paths(self.default):
            raise ValueError("Home Manager's package environment is absent from the user profile.")

    def restore(self, receipt):
        candidate = receipt["candidate"]
        previous = receipt["previous"]
        for name, spec in receipt["files"].items():
            if link(self.managed_file(name)) not in (spec["before"], spec["candidate"]):
                raise ValueError(f"User edits at {name} need review before rollback.")
        if link(self.current) not in (previous, candidate):
            raise ValueError("Another Home Manager generation is active.")
        if link(self.selector) != receipt["selector"] and (
            not self.selector.exists() or str(self.selector.resolve()) != candidate
        ):
            raise ValueError("Another Home Manager generation was selected.")
        if link(self.default) != receipt["default"]:
            prior = package_paths(Path(receipt["previousDefault"])) if receipt["previousDefault"] else set()
            previous_path = str((Path(previous) / "home-path").resolve()) if previous else None
            foreign = prior - {previous_path}
            live = package_paths(self.default)
            new_path = str((Path(candidate) / "home-path").resolve())
            if live not in (prior, foreign, foreign | {new_path}):
                raise ValueError("Other Nix packages changed. Review the user profile before rollback.")
        # Validate the entire transition before restoring any path. Candidate and
        # previous generation links retained by Nix remain normal rollback roots.
        for name, spec in receipt["files"].items():
            replace_link(self.managed_file(name), spec["before"])
        replace_link(self.default, receipt["default"])
        replace_link(self.selector, receipt["selector"])
        replace_link(self.current, previous)
        if previous:
            subprocess.run([str(Path(previous) / "activate")], check=True)
        print("Restored the previous user environment.")

    def arm_recovery(self, transaction):
        if not Path("/run/systemd/system").is_dir() or not shutil.which("systemd-run"):
            print("User timer unavailable. An interrupted change can be restored with userland rollback.")
            return None
        recovery = self.state / "recovery.py"
        with tempfile.NamedTemporaryFile(dir=self.state, delete=False) as f:
            f.write(Path(__file__).read_bytes())
        os.replace(f.name, recovery)
        unit = f"sparkwerx-userland-rollback-{transaction}"
        python = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable
        environment = ["--setenv=PATH=" + os.environ.get("PATH", os.defpath)]
        for key in ("XDG_STATE_HOME", "NIX_STATE_DIR", "NIX_REMOTE"):
            if os.environ.get(key):
                environment.append(f"--setenv={key}={os.environ[key]}")
        command = ["systemd-run", "--user", "--quiet", "--collect", "--on-active=10m",
                   *environment, "--unit", unit, python, "-IB", str(recovery), "_recover", transaction]
        subprocess.run(command, check=True)
        return unit

    def activate(self, receipt):
        transaction = uuid.uuid4().hex
        receipt["transaction"] = transaction
        unit = self.arm_recovery(transaction)
        if self.retained.exists():
            last = json.loads(self.retained.read_text())
            if last["candidate"] == receipt["previous"]:
                archived = self.state / f"activation-{uuid.uuid4().hex}.json"
                write_receipt(archived, last)
                receipt["previousReceipt"] = archived.name
        write_receipt(self.pending, receipt)
        try:
            subprocess.run([str(Path(receipt["candidate"]) / "activate")], check=True)
            self.verify(receipt)
        except (ValueError, OSError, subprocess.SubprocessError):
            self.restore(receipt)
            self.pending.unlink()
            raise
        os.replace(self.pending, self.retained)
        if unit:
            subprocess.run(["systemctl", "--user", "stop", unit + ".timer"], check=False)

    def rollback(self):
        path = self.pending if self.pending.exists() else self.retained
        if not path.exists():
            raise ValueError("No SparkWerx user activation is recorded.")
        receipt = json.loads(path.read_text())
        self.restore(receipt)
        path.unlink()
        if archived := receipt.get("previousReceipt"):
            if not re.fullmatch(r"activation-[0-9a-f]{32}\.json", archived):
                raise ValueError("Invalid prior activation receipt.")
            os.replace(self.state / archived, self.retained)


def package_paths(profile):
    if not profile.exists():
        return set()
    if (profile / "manifest.json").is_file():
        manifest = json.loads((profile / "manifest.json").read_text())
        return {path for element in manifest["elements"].values() for path in element["storePaths"]}
    lines = output("nix-env", "--profile", str(profile), "--query", "--out-path").splitlines()
    return {line.split()[-1] for line in lines}


def config_ref(ref):
    flake, sep, name = ref.rpartition("#")
    if not sep or not flake or not re.fullmatch(r"[a-zA-Z0-9_@.-]+", name):
        raise ValueError("Use a private configuration reference such as ./my-profile#spark.")
    return f'{flake}#homeConfigurations."{name}"'


def run_profile(args):
    account = Account()
    if args.action == "status":
        print(f"Active generation: {link(account.current) or 'none'}")
        print(f"Pending activation: {'yes' if account.pending.exists() else 'no'}")
        return
    if args.action == "generations":
        for path in sorted(account.profiles.glob("home-manager-*-link")):
            print(path.name, path.resolve())
        return
    if args.action == "rollback":
        with account.lock():
            account.rollback()
        return
    ref = config_ref(args.configuration)
    with tempfile.TemporaryDirectory() as tmp:
        # Keep the exact built generation alive throughout inspection/activation.
        root = Path(tmp) / "generation"
        subprocess.run([*NIX, "build", "--no-update-lock-file", "--out-link", str(root),
                        ref + ".activationPackage"], check=True)
        candidate = str(root.resolve(strict=True))
        if args.action == "build":
            print(candidate)
            return
        if os.getuid() == 0:
            raise ValueError("Inspect or apply a user profile as its target account.")
        username = output(*NIX, "eval", "--no-update-lock-file", "--raw", ref + ".config.home.username")
        home = output(*NIX, "eval", "--no-update-lock-file", "--raw", ref + ".config.home.homeDirectory")
        if username != pwd.getpwuid(os.getuid()).pw_name or Path(home) != account.home:
            raise ValueError("The selected configuration belongs to a different account.")
        lock = account.lock() if args.action == "apply" else contextlib.nullcontext()
        with lock:
            if account.pending.exists():
                raise ValueError("An interrupted user activation is recorded. Run userland rollback.")
            receipt = account.snapshot(candidate)
            if candidate == receipt["previous"]:
                account.verify(receipt)
                print("No changes.")
                return
            old = receipt["previous"] or "none"
            print(f"Current generation: {old}\nSelected generation: {candidate}")
            for name, spec in receipt["files"].items():
                if spec["before"] != spec["candidate"]:
                    print(f"{'link' if spec['candidate'] else 'unlink'} {name}")
            if args.action == "apply":
                account.activate(receipt)
                print("Activated and verified the selected user environment.")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sparkwerx userland")
    args_list = list(sys.argv[1:] if argv is None else argv)
    if len(args_list) == 2 and args_list[0] == "_recover":
        account = Account()
        with account.lock():
            if account.pending.exists() and json.loads(account.pending.read_text()).get("transaction") == args_list[1]:
                account.rollback()
        return 0
    if args_list[:1] == ["bootstrap"]:
        worker = Path(__file__).parent / "bootstrap/nix_bootstrap.py"
        return subprocess.call([sys.executable, "-IB", str(worker), *args_list[1:]])
    sub = parser.add_subparsers(dest="action", required=True)
    for command in ("plan", "build", "apply"):
        action = sub.add_parser(command)
        action.add_argument("configuration", metavar="PRIVATE_FLAKE#PROFILE")
    for command in ("status", "generations", "rollback"):
        sub.add_parser(command)
    sub.add_parser("bootstrap", help="Manage the optional Nix installation on the node")
    args = parser.parse_args(args_list)
    try:
        run_profile(args)
        return 0
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
