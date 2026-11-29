"""Operate the SparkWerx user baseline or a private Home Manager declaration."""

import argparse
import configparser
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid

NIX = ["nix", "--extra-experimental-features", "nix-command flakes"]
BASELINE_COMMANDS = ("ncdu", "lazydocker", "devbox", "codex", "claude", "chatgpt", "claude-desktop")
APPLICATIONS = ".local/share/applications"
ASSISTANT_DESKTOPS = {"chatgpt.desktop", "com.anthropic.Claude.desktop"}
MIME_SECTION = "MIME Cache"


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


def read_desktop_cache(path):
    cache = configparser.ConfigParser(interpolation=None)
    cache.optionxform = str
    try:
        with path.open() as stream:
            cache.read_file(stream)
    except (configparser.Error, UnicodeError) as exc:
        raise ValueError(f"Cannot read the generated desktop cache at {path}.") from exc
    except FileNotFoundError:
        pass
    return cache


def assistant_associations(cache):
    if not cache.has_section(MIME_SECTION):
        return {}
    entries = {}
    for media, handlers in cache[MIME_SECTION].items():
        selected = [entry for entry in handlers.split(";") if entry in ASSISTANT_DESKTOPS]
        if selected:
            entries[media] = selected
    return entries


def expected_associations(generation):
    if generation:
        path = Path(generation) / "assistant-mimeinfo.cache"
        if os.path.lexists(path):
            if not path.is_file():
                raise ValueError(f"The built generation is missing its source for {path.name}.")
            return assistant_associations(read_desktop_cache(path))
    return None


class Account:
    def __init__(self):
        account = pwd.getpwuid(os.getuid())
        self.username = account.pw_name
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
        self.other_selectors = [old_profiles / "home-manager", xdg_profiles / "home-manager",
                                state / "home-manager/profiles/home-manager",
                                Path(os.environ.get("NIX_STATE_DIR", "/nix/var/nix")) /
                                "gcroots/per-user" / account.pw_name / "current-home"]
        self.profiles = xdg_profiles if xdg_profiles.is_dir() or not old_profiles.is_dir() else old_profiles
        self.selector = self.profiles / "home-manager"
        self.default = self.profiles / "profile"
        self.pending = self.state / "pending.json"
        self.retained = self.state / "last.json"

    def ownership(self):
        if self.pending.exists():
            return "pending"
        active = link(self.current)
        if not active:
            if any(os.path.lexists(path) for path in self.other_selectors):
                return "external"
            return "unconfigured"
        if any(path != self.selector and os.path.lexists(path) for path in self.other_selectors):
            return "external"
        if self.retained.exists():
            record = json.loads(self.retained.read_text())
            if record.get("candidate") == active and self.selector.exists() and str(self.selector.resolve()) == active:
                # Receipts predating the shared baseline were explicit private profiles.
                return "baseline" if record.get("selection") == "baseline" else "private"
        return "external"

    def require_baseline_scope(self):
        ownership = self.ownership()
        if ownership == "pending":
            raise ValueError("An interrupted user activation is recorded. Run userland rollback.")
        if ownership in ("private", "external"):
            raise ValueError(
                "An existing Home Manager profile is active. Use its explicit private flake reference "
                "or run the shared baseline on a fresh account."
            )
        return ownership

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

    def desktop_cache(self):
        path = self.managed_file(f"{APPLICATIONS}/mimeinfo.cache")
        if os.path.lexists(path) and not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"An existing non-regular file occupies {path}.")
        return path

    def update_associations(self, expected, *, remove_empty=False):
        path = self.desktop_cache()
        cache = read_desktop_cache(path)
        current = assistant_associations(cache)
        if current == expected:
            return
        if not cache.has_section(MIME_SECTION):
            cache.add_section(MIME_SECTION)
        section = cache[MIME_SECTION]
        # Reconcile only the IDs provided by the account generation. Other
        # launchers and mimeapps.list choices belong to the desktop user.
        for media in sorted(current.keys() | expected.keys()):
            others = [entry for entry in section.get(media, "").split(";")
                      if entry and entry not in ASSISTANT_DESKTOPS]
            handlers = others + expected.get(media, [])
            if handlers:
                section[media] = ";".join(handlers) + ";"
            else:
                del section[media]
        if remove_empty and not section and cache.sections() == [MIME_SECTION]:
            path.unlink()
        else:
            with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
                staged = Path(tmp) / path.name
                with staged.open("w") as stream:
                    cache.write(stream, space_around_delimiters=False)
                os.replace(staged, path)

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

    def differences(self, receipt, *, offline=False):
        differences = []
        generation = receipt["candidate"]
        if link(self.current) != generation or str(self.selector.resolve()) != generation:
            raise ValueError("Home Manager's active generation differs from the built candidate.")
        for name, expected in receipt["files"].items():
            if expected["candidate"] is not None and not Path(expected["candidate"]).exists():
                raise ValueError(f"The built generation is missing its source for {name}.")
            if link(self.managed_file(name)) != expected["candidate"]:
                differences.append(f"restore managed file {name}")
        associations = expected_associations(generation)
        if associations is not None and assistant_associations(read_desktop_cache(self.desktop_cache())) != associations:
            differences.append("refresh assistant desktop associations")
        path = (Path(generation) / "home-path").resolve(strict=True)
        if offline:
            if not self.default.exists():
                return differences + ["restore the Home Manager package environment"]
            if receipt.get("verifiedDefault") != str(self.default.resolve(strict=True)):
                differences.append("verify the current Nix package selection")
        elif str(path) not in package_paths(self.default):
            return differences + ["restore the Home Manager package environment"]
        if receipt.get("selection") == "baseline":
            for name in BASELINE_COMMANDS:
                intended = path / "bin" / name
                actual = self.default / "bin" / name
                if not intended.is_file() or not os.access(intended, os.X_OK):
                    raise ValueError(f"The built user environment is missing its executable {name}.")
                if not actual.exists():
                    differences.append(f"restore the user command {name}")
                elif not actual.samefile(intended):
                    raise ValueError(f"The active Nix profile has an unexpected executable for {name}.")
        return differences

    def verify(self, receipt):
        differences = self.differences(receipt)
        if differences:
            raise ValueError("User profile verification failed: " + ", ".join(differences))

    def restore(self, receipt):
        candidate = receipt["candidate"]
        previous = receipt["previous"]
        if "desktopCacheBefore" in receipt:
            read_desktop_cache(self.desktop_cache())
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
        if previous and previous != candidate:
            subprocess.run([str(Path(previous) / "activate")], check=True)
        if "desktopCacheBefore" in receipt:
            before = receipt["desktopCacheBefore"]
            self.update_associations(before or {}, remove_empty=before is None)
        print("Restored the previous user environment.")

    def arm_recovery(self, transaction):
        manager = False
        if Path("/run/systemd/system").is_dir() and shutil.which("systemd-run"):
            runtime = Path("/run/user") / str(os.getuid())
            if not os.environ.get("XDG_RUNTIME_DIR") and runtime.is_dir() and runtime.stat().st_uid == os.getuid():
                os.environ["XDG_RUNTIME_DIR"] = str(runtime)
            manager = subprocess.run(["systemctl", "--user", "show-environment"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        if not manager:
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
        associations = expected_associations(receipt["candidate"])
        if associations is not None or expected_associations(receipt["previous"]) is not None:
            cache = self.desktop_cache()
            receipt["desktopCacheBefore"] = assistant_associations(read_desktop_cache(cache)) if cache.exists() else None
        transaction = uuid.uuid4().hex
        receipt["transaction"] = transaction
        unit = self.arm_recovery(transaction)
        last = json.loads(self.retained.read_text()) if self.retained.exists() else None
        repair = last is not None and receipt["previous"] == last["candidate"] == receipt["candidate"]
        if last is not None and not repair and last["candidate"] == receipt["previous"]:
            archived = self.state / f"activation-{uuid.uuid4().hex}.json"
            write_receipt(archived, last)
            receipt["previousReceipt"] = archived.name
        write_receipt(self.pending, receipt)
        try:
            subprocess.run([str(Path(receipt["candidate"]) / "activate")], check=True)
            if "desktopCacheBefore" in receipt:
                self.update_associations(associations or {})
            self.verify(receipt)
        except (ValueError, OSError, subprocess.SubprocessError):
            self.restore(receipt)
            self.pending.unlink()
            raise
        receipt["verifiedDefault"] = str(self.default.resolve(strict=True))
        if repair:
            # Preserve the prior switch as the user's rollback point after repair.
            last["selection"] = receipt["selection"]
            last["verifiedDefault"] = receipt["verifiedDefault"]
            if "releaseFingerprint" in receipt:
                last["releaseFingerprint"] = receipt["releaseFingerprint"]
            write_receipt(self.retained, last)
            self.pending.unlink()
        else:
            write_receipt(self.pending, receipt)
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
    # The wizard may inspect a profile before shell initialization and must
    # not modify the invoking process's PATH to do so.
    installed = Path("/nix/var/nix/profiles/default/bin/nix-env")
    nix_env = str(installed) if installed.is_file() else "nix-env"
    lines = output(nix_env, "--profile", str(profile), "--query", "--out-path").splitlines()
    return {line.split()[-1] for line in lines}


def config_ref(ref):
    flake, sep, name = ref.rpartition("#")
    if not sep or not flake or not re.fullmatch(r"[a-zA-Z0-9_@.-]+", name):
        raise ValueError("Use a private configuration reference such as ./my-profile#spark.")
    return f'{flake}#homeConfigurations."{name}"'


def nix_available():
    return shutil.which("nix") is not None or Path("/nix/var/nix/profiles/default/bin/nix").is_file()


def prepare_nix(account):
    # A daemon installation is usable before a new login sources nix-daemon.sh.
    tool_dir = Path("/nix/var/nix/profiles/default/bin")
    if (tool_dir / "nix").is_file():
        os.environ["PATH"] = os.pathsep.join((str(tool_dir), os.environ.get("PATH", os.defpath)))
    if not shutil.which("nix"):
        raise ValueError("Nix is unavailable. Run sparkwerx userland bootstrap plan on this node.")
    os.environ["USER"] = account.username


def release_source():
    root = Path(__file__).resolve().parents[2]
    packaged = root / "release-source"
    if packaged.is_symlink():
        source = packaged.resolve(strict=True)
        if source.parent != Path("/nix/store"):
            raise ValueError("The packaged SparkWerx flake source must be a Nix store output.")
    else:
        source = root
    if not all((source / name).is_file() for name in ("flake.nix", "flake.lock")):
        raise ValueError("The SparkWerx release needs its matching flake.nix and flake.lock.")
    return source


def release_ref(source):
    if (source / ".git").exists():
        return "git+" + source.as_uri()
    return "path:" + str(source)


def release_fingerprint(account):
    """Identify the local release used by the default builder without invoking Nix."""
    source = release_source()
    digest = hashlib.sha256()
    digest.update(json.dumps([account.username, str(account.home)]).encode())
    if source.parent == Path("/nix/store"):
        digest.update(b"store:" + os.fsencode(source.name))
        return digest.hexdigest()

    if (source / ".git").exists():
        # git+file flakes see tracked working-tree content and the revision.
        # Reading the index avoids walking an operator's untracked/private files.
        git = ["git", "-c", "core.fsmonitor=false", "-C", str(source)]
        digest.update(subprocess.check_output([*git, "rev-parse", "HEAD"]))
        entries = subprocess.check_output([*git, "ls-files", "-z"]).split(b"\0")
        names = sorted({os.fsdecode(entry) for entry in entries if entry})
    else:
        names = []
        for directory, dirs, files in os.walk(source):
            for name in list(dirs):
                path = Path(directory, name)
                if name in (".git", "__pycache__"):
                    dirs.remove(name)
                elif path.is_symlink():
                    dirs.remove(name)
                    files.append(name)
            names.extend(str(Path(directory, name).relative_to(source)) for name in files
                         if not name.endswith(".pyc"))
        names.sort()

    for name in names:
        path = source / name
        if path.is_symlink():
            metadata = b"link:" + os.fsencode(os.readlink(path))
        elif path.is_file():
            with path.open("rb") as stream:
                metadata = hashlib.file_digest(stream, "sha256").digest()
            metadata += b"x" if path.stat().st_mode & 0o111 else b"-"
        elif path.is_dir() or not os.path.lexists(path):
            # Gitlinks have no content in a normal flake checkout.
            continue
        else:
            raise ValueError(f"Unexpected file type in the release: {name}")
        digest.update(os.fsencode(name) + b"\0" + hashlib.sha256(metadata).digest())
    return digest.hexdigest()


def build_generation(account, configuration, root):
    cmd = [*NIX, "build", "--no-update-lock-file", "--out-link", str(root)]
    if configuration is None:
        source = release_source()
        cmd += ["--file", str(source / "nix/userland/local-profile.nix"),
                "--argstr", "releaseRef", release_ref(source), "--argstr", "username", account.username,
                "--argstr", "homeDirectory", str(account.home)]
    else:
        cmd.append(config_ref(configuration) + ".activationPackage")
    subprocess.run(cmd, check=True)
    return str(root.resolve(strict=True))


def run_profile(args):
    account = Account()
    if args.action == "status":
        facts = {"nixAvailable": nix_available(), "profile": account.ownership(),
                 "activeGeneration": link(account.current), "pending": account.pending.exists()}
        if args.json:
            print(json.dumps(facts))
        else:
            print(f"Active generation: {facts['activeGeneration'] or 'none'}")
            print(f"Profile: {facts['profile']}")
        return
    if args.action == "generations":
        for path in sorted(account.profiles.glob("home-manager-*-link")):
            print(path.name, path.resolve())
        return
    prepare_nix(account)
    if args.action == "rollback":
        with account.lock():
            account.rollback()
        return
    if args.action != "build" and os.getuid() == 0:
        raise ValueError("Inspect or apply a user profile as its target account.")
    if args.configuration is None and args.action != "build":
        account.require_baseline_scope()
    with tempfile.TemporaryDirectory() as tmp:
        # Hold a GC root while building, inspecting and activating the same output.
        stamp = release_fingerprint(account) if args.action == "apply" and args.configuration is None else None
        candidate = build_generation(account, args.configuration, Path(tmp) / "generation")
        if args.action == "build":
            print(candidate)
            return
        if args.configuration is not None:
            ref = config_ref(args.configuration)
            username = output(*NIX, "eval", "--no-update-lock-file", "--raw", ref + ".config.home.username")
            home = output(*NIX, "eval", "--no-update-lock-file", "--raw", ref + ".config.home.homeDirectory")
            if username != account.username or Path(home) != account.home:
                raise ValueError("The selected configuration belongs to a different account.")
        # The first Nix invocation can initialize the user's XDG profile directories.
        account = Account()
        lock = account.lock() if args.action == "apply" else contextlib.nullcontext()
        with lock:
            if args.configuration is None:
                account.require_baseline_scope()
            if account.pending.exists():
                raise ValueError("An interrupted user activation is recorded. Run userland rollback.")
            receipt = account.snapshot(candidate)
            receipt["selection"] = "baseline" if args.configuration is None else "private"
            if stamp:
                if release_fingerprint(account) != stamp:
                    raise ValueError("The local release changed during the build. Retry with the desired checkout.")
                receipt["releaseFingerprint"] = stamp
            if candidate == receipt["previous"]:
                differences = account.differences(receipt)
                if differences:
                    print("User environment needs repair: " + ", ".join(differences))
                    if args.action == "apply":
                        account.activate(receipt)
                    return
                if args.action == "apply" and account.retained.exists():
                    last = json.loads(account.retained.read_text())
                    verified_default = str(account.default.resolve(strict=True))
                    if last["candidate"] == candidate and (
                        last.get("selection") != receipt["selection"]
                        or last.get("verifiedDefault") != verified_default
                        or stamp and last.get("releaseFingerprint") != stamp
                    ):
                        last["selection"] = receipt["selection"]
                        last["verifiedDefault"] = verified_default
                        if stamp:
                            last["releaseFingerprint"] = stamp
                        write_receipt(account.retained, last)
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
        action.add_argument("configuration", nargs="?", metavar="PRIVATE_FLAKE#PROFILE",
                            help="use an explicit private declaration; defaults to the shared factory GNOME baseline")
    status = sub.add_parser("status", help="inspect the account without invoking Nix")
    status.add_argument("--json", action="store_true")
    for command in ("generations", "rollback"):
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
