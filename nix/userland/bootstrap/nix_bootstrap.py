#!/usr/bin/env python3
"""Audit and operate the local Nix bootstrap on ARM64 Linux with systemd."""

import argparse
from contextlib import contextmanager
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import platform
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile


RELEASE = Path(__file__).with_name("release.json")
STATE = Path("/var/lib/sparkwerx-nix-bootstrap")
LOCK = Path("/run/sparkwerx-nix-bootstrap.lock")
PROFILE = Path("/nix/var/nix/profiles/default")
LEGACY_PROFILE = PROFILE.parent / "per-user/root/profile"
NIX = PROFILE / "bin/nix"
RECEIPT = Path("/nix/receipt.json")
INSTALLER = Path("/nix/nix-installer")
CACHE = "https://cache.nixos.org"
CACHE_KEY = "cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY="
DAEMON = ("nix-daemon.socket", "nix-daemon.service")
PROTECTED_UNITS = (
    "tailscaled.service", "ssh.service", "sshd.service", "gdm.service",
    "docker.service", "dgx-dashboard.service", "dgx-dashboard-admin.service",
    "nvidia-persistenced.service",
)
SHELL_PATHS = (
    "/etc/bashrc", "/etc/bash.bashrc", "/etc/zshrc", "/etc/zsh/zshrc",
    "/etc/profile.d/nix.sh", "/etc/fish/conf.d/nix.fish",
    "/usr/local/etc/fish/conf.d/nix.fish", "/opt/homebrew/etc/fish/conf.d/nix.fish",
    "/opt/local/etc/fish/conf.d/nix.fish", "/usr/share/fish/vendor_conf.d/nix.fish",
    "/usr/local/share/fish/vendor_conf.d/nix.fish",
)
UNIT_PATHS = (
    "/etc/tmpfiles.d/nix-daemon.conf",
    "/etc/systemd/system/nix-daemon.socket",
    "/etc/systemd/system/nix-daemon.service",
    "/etc/systemd/system/nix-daemon.socket.d",
    "/etc/systemd/system/nix-daemon.service.d",
    "/etc/systemd/system/sockets.target.wants/nix-daemon.socket",
    "/etc/systemd/system/multi-user.target.wants/nix-daemon.service",
)
ROOT_RESIDUALS = (
    "/root/.nix-profile", "/root/.nix-defexpr", "/root/.nix-channels",
    "/root/.local/state/nix", "/root/.cache/nix",
)
CLEAN_PATHS = ("/nix", "/etc/nix", "/etc/profile.d/nix.sh", *UNIT_PATHS, *ROOT_RESIDUALS)
GUARDED_PATHS = (
    "/etc/nix", "/etc/passwd", "/etc/group", "/etc/shadow", "/etc/gshadow",
    "/etc/subuid", "/etc/subgid", *SHELL_PATHS, *UNIT_PATHS, *ROOT_RESIDUALS,
    str(RECEIPT), str(INSTALLER), "/nix/var/nix/profiles", "/nix/var/nix/gcroots",
)
SETTINGS = {
    "modify_profile": True, "nix_build_group_name": "nixbld",
    "nix_build_group_id": 30000, "nix_build_user_prefix": "nixbld",
    "nix_build_user_count": 32, "nix_build_user_id_base": 30000,
    "ssl_cert_file": None, "extra_conf": [], "force": False,
    "skip_nix_conf": False, "add_channel": False, "enable_flakes": True,
}
ACTIONS = {
    "add_user_to_group", "configure_init_service", "configure_nix",
    "configure_shell_profile", "create_directory", "create_group",
    "create_nix_tree", "create_or_insert_into_file", "create_or_merge_nix_config",
    "create_upstream_init_service", "create_user", "create_users_and_group",
    "fetch_and_unpack_nix", "mount_unpacked_nix", "place_nix_configuration",
    "provision_nix", "remove_directory", "setup_default_profile",
}


class BootstrapError(Exception):
    pass


def check(condition, message):
    if not condition:
        raise BootstrapError(message)


def run(*args, output=True, allowed=(0,), timeout=60, lock=None, local_daemon=False):
    # Use the persistent system Nix configuration for planning and activation.
    environment = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                   "HOME": pwd.getpwuid(os.geteuid()).pw_dir,
                   "LANG": "C.UTF-8", "NIX_USER_CONF_FILES": ""}
    if local_daemon:
        environment["NIX_REMOTE"] = "daemon"
    result = subprocess.run(
        args, env=environment, text=True, check=False, timeout=timeout,
        stdout=subprocess.PIPE if output else None,
        pass_fds=() if lock is None else (lock,),
    )
    check(result.returncode in allowed, f"{Path(args[0]).name} exited with {result.returncode}")
    return result.stdout.strip() if output else None


def secure_file(path):
    metadata = path.lstat()
    check(stat.S_ISREG(metadata.st_mode) and metadata.st_uid == 0 and
          not metadata.st_mode & 0o022, f"unexpected ownership or file type at {path}")
    return metadata


def sha256(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def matches_pin(path, pin):
    return secure_file(path).st_size == pin["size"] and sha256(path) == pin["sha256"]


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def plan_base(document, version):
    check(isinstance(document, dict) and document.get("version") == version,
          "installer receipt or plan version differs from the expected pin")
    planner = document.get("planner", {})
    settings = planner.get("settings", {})
    check(planner.get("planner") == "linux" and
          planner.get("init") == {"init": "Systemd", "start_daemon": True} and
          all(type(settings.get(key)) is type(value) and settings.get(key) == value
              for key, value in SETTINGS.items()),
          "installer receipt or plan differs from the reviewed Linux planner settings")


def validate_actions(document):
    names = set()
    paths = set()

    def visit(value):
        if isinstance(value, dict):
            if "action_name" in value:
                names.add(value["action_name"])
            for key, item in value.items():
                if key in {"path", "dest", "service_dest", "unpacked_path", "Path"}:
                    if isinstance(item, str) and item.startswith("/"):
                        paths.add(item)
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(document.get("actions"))
    check(names == ACTIONS, "installer action types differ from the reviewed plan")
    allowed = {*SHELL_PATHS, *UNIT_PATHS, "/etc/zsh", "/etc/tmpfiles.d",
               *(str(Path(path).parent) for path in SHELL_PATHS[5:])}
    check(paths and all((path == "/nix" or path.startswith("/nix/") or
                         path == "/etc/nix" or path.startswith("/etc/nix/") or
                         path in allowed) and ".." not in Path(path).parts
                        for path in paths),
          "installer action paths differ from the reviewed plan")


def action_intent(value):
    # Upstream changes action status when persisting the install receipt.
    if isinstance(value, dict):
        return {key: action_intent(item) for key, item in value.items() if key != "state"}
    if isinstance(value, list):
        return [action_intent(item) for item in value]
    return value


def stat_tree(path):
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return None
    mode = metadata.st_mode
    owner = [mode, metadata.st_uid, metadata.st_gid]
    if stat.S_ISLNK(mode):
        return [*owner, os.readlink(path)]
    if stat.S_ISREG(mode):
        return [*owner, sha256(path)]
    if stat.S_ISDIR(mode):
        return [*owner, {item.name: stat_tree(item) for item in sorted(path.iterdir())}]
    raise BootstrapError(f"unexpected special file at {path}")


def snapshot():
    content = {path: digest(stat_tree(Path(path))) for path in GUARDED_PATHS}
    for prefix in (Path("/nix"), Path("/nix/store"), Path("/nix/var/nix")):
        try:
            metadata = prefix.lstat()
        except FileNotFoundError:
            entry = None
        else:
            check(stat.S_ISDIR(metadata.st_mode), f"unexpected directory type at {prefix}")
            entry = [metadata.st_mode, metadata.st_uid, metadata.st_gid,
                     sorted(item.name for item in prefix.iterdir())]
        content[str(prefix)] = digest(entry)
    return content


def equal_snapshot(observed, previous, action):
    differences = sorted(path for path, value in previous.items() if observed.get(path) != value)
    check(not differences, f"{action} refused because the Nix surface changed: {', '.join(differences)}")


def protected_services():
    return {
        unit: run("systemctl", "show", unit, "--property=LoadState,ActiveState,FragmentPath,"
                  "MainPID,ActiveEnterTimestampMonotonic", allowed=(0, 1))
        for unit in PROTECTED_UNITS
    }


def accounts_exist():
    for lookup, keys in (
        (grp.getgrnam, ("nixbld",)), (grp.getgrgid, (30000,)),
        (pwd.getpwnam, (f"nixbld{index}" for index in range(1, 33))),
        (pwd.getpwuid, range(30001, 30033)),
    ):
        for key in keys:
            try:
                lookup(key)
            except KeyError:
                continue
            return True
    return False


def clean_surface():
    return (not any(os.path.lexists(path) for path in CLEAN_PATHS) and
            not shutil.which("nix") and not accounts_exist() and
            all(run("systemctl", "show", unit, "--property=LoadState", "--value",
                    allowed=(0, 1)) == "not-found" for unit in DAEMON))


def mounted_in_nix(mountinfo):
    for line in mountinfo.splitlines():
        fields = line.split()
        if len(fields) > 4 and (fields[4] == "/nix" or fields[4].startswith("/nix/")):
            return True
    return False


def profile_link():
    target = Path(os.readlink(PROFILE))
    if PROFILE.parent / target == LEGACY_PROFILE:
        return LEGACY_PROFILE
    return PROFILE


def generation(profile):
    target = Path(os.readlink(profile))
    check(target.parent in {Path("."), profile.parent} and
          re.fullmatch(rf"{profile.name}-\d+-link", target.name),
          "default profile generation link is unfamiliar")
    return target.name


def runtime_version(release):
    desired = release["runtime"]
    paths = {**release["legacyRuntimePaths"], desired["version"]: desired["storePath"]}
    real_binary = NIX.resolve(strict=True)
    version = next((version for version, path in paths.items()
                    if real_binary == Path(path) / "bin/nix"), None)
    check(version, "Nix runtime store path is outside the reviewed releases")
    check(run(NIX, "--version") == f"nix (Nix) {version}",
          "Nix runtime executable reports a different version")
    return version


def observe(release):
    if clean_surface():
        return "install", None
    check(NIX.is_file() and RECEIPT.is_file() and INSTALLER.is_file() and
          stat.S_ISDIR(Path("/nix").lstat().st_mode),
          "existing Nix surface is incomplete or foreign")
    pins = [release["installer"], release["legacyInstaller"]]
    official = next((pin for pin in pins if matches_pin(INSTALLER, pin)), None)
    check(official, "installed Nix provisioning binary differs from known pins")
    secure_file(RECEIPT)
    plan_base(load_json(RECEIPT), official["version"])
    generation(profile_link())
    observed = runtime_version(release)
    verify_features()
    check(run("systemctl", "is-active", *DAEMON, allowed=(0, 3, 4)).split().count("active") > 0,
          "Nix daemon and socket are unavailable")
    if observed == release["runtime"]["version"]:
        return "current", observed
    return "upgrade", observed


def verify_features():
    features = run(NIX, "config", "show", "experimental-features").split()
    check({"nix-command", "flakes"}.issubset(features), "persistent Nix flakes are unavailable")


def verify_runtime(release, expected):
    check(runtime_version(release) == expected, "unexpected runtime after activation")
    verify_features()
    # Check the local daemon even if the default store preference changed.
    # NIX_REMOTE selects it without overriding a restricted daemon setting.
    daemon = json.loads(run(NIX, "store", "info", "--json", local_daemon=True))
    check(daemon.get("url") == "daemon", "the selected Nix store is not the local daemon")
    check(daemon.get("version") == expected, "the running Nix daemon reports a different version")


def journal():
    if not os.path.lexists(STATE):
        return None
    st = STATE.lstat()
    check(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and stat.S_IMODE(st.st_mode) == 0o700,
          "bootstrap state directory is not private and root-owned")
    path = STATE / "journal.json"
    if not os.path.lexists(path):
        return None
    secure_file(path)
    state = load_json(path)
    check(state.get("schemaVersion") == 1, "unrecognized bootstrap journal schema")
    return state


def save(state):
    STATE.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=STATE, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump({**state, "schemaVersion": 1}, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
            temporary.replace(STATE / "journal.json")
            descriptor = os.open(STATE, os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def exclusive():
    fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def stage_installer(pin, local):
    STATE.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=STATE) as stage:
        path = Path(stage) / "nix-installer"
        if local:
            fd = os.open(local, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as source, path.open("wb") as destination:
                metadata = os.fstat(source.fileno())
                check(stat.S_ISREG(metadata.st_mode) and metadata.st_size == pin["size"],
                      "installer input must be a regular file of the exact pinned size")
                destination.write(source.read(pin["size"] + 1))
        else:
            run("curl", "--fail", "--silent", "--show-error", "--location", "--proto", "=https",
                "--tlsv1.2", "--retry", "2", "--max-time", "120", "--max-filesize",
                str(pin["size"]), "--output", path, pin["url"], timeout=370)
        path.chmod(0o700)
        check(matches_pin(path, pin), "installer size or SHA-256 differs from the exact pin")
        path.replace(STATE / "nix-installer")
    return STATE / "nix-installer"


def fresh_install(release, local, lock):
    pin = release["installer"]
    before = snapshot()
    protected = protected_services()
    installer = stage_installer(pin, local)
    check(run(installer, "--version") ==
          f'nix-installer {pin["version"]} (Nix {release["runtime"]["version"]})',
          "pinned installer reported unexpected versions")
    plan_path = STATE / "install-plan.json"
    run(installer, "plan", "--out-file", plan_path, "linux", "--init", "systemd", "--enable-flakes")
    plan_path.chmod(0o600)
    plan = load_json(plan_path)
    plan_base(plan, pin["version"])
    validate_actions(plan)
    check(clean_surface(), "Nix surface appeared while staging the installation")
    equal_snapshot(snapshot(), before, "installation")
    state = {"phase": "installing", "before": before, "installer": pin,
             "intent_sha256": digest(action_intent(plan))}
    save(state)
    run(installer, "install", "--no-confirm", plan_path, output=False, timeout=1200, lock=lock)
    check(matches_pin(INSTALLER, pin), "installed provisioning binary differs from the exact pin")
    secure_file(RECEIPT)
    receipt = load_json(RECEIPT)
    plan_base(receipt, pin["version"])
    validate_actions(receipt)
    check(digest(action_intent(receipt)) == state["intent_sha256"],
          "installed receipt differs from the audited installation plan")
    retained = STATE / "installed-receipt.json"
    shutil.copyfile(RECEIPT, retained)
    retained.chmod(0o600)
    state = {**state, "phase": "installed", "after": snapshot()}
    save(state)
    verify_runtime(release, release["runtime"]["version"])
    check(protected_services() == protected, "a protected service changed across installation")
    print(f'Installed and verified Nix {release["runtime"]["version"]}.')


def profile_target(profile, path):
    return str((profile.parent / path).resolve(strict=True))


def activate_runtime():
    run("systemctl", "daemon-reload")
    run("systemctl", "restart", "nix-daemon.service")


def upgrade_runtime(release, current, lock):
    desired = release["runtime"]
    protected = protected_services()
    verify_runtime(release, current)
    profile = profile_link()
    state = {"phase": "upgrading", "profile": str(profile), "previous_gen": generation(profile),
             "previous_version": current, "next_store_path": desired["storePath"]}
    state["previous_target"] = profile_target(profile, state["previous_gen"])
    package = desired["storePath"]
    trust = ("--option", "trusted-public-keys", CACHE_KEY, "--option", "require-sigs", "true")
    run(NIX, "--store", "local", *trust, "copy", "--from", CACHE, package,
        output=False, timeout=900, lock=lock)
    installed = json.loads(run(NIX, "--store", "local", "path-info", "--json", "--json-format", "1", package))
    check(installed.get(package, {}).get("narHash") == desired["narHash"],
          "downloaded Nix package does not match the pinned NAR hash")
    check(profile_link() == profile and generation(profile) == state["previous_gen"] and
          profile_target(profile, state["previous_gen"]) == state["previous_target"],
          "the default Nix profile changed while staging the upgrade")
    save(state)
    with tempfile.TemporaryDirectory(dir=STATE) as stage:
        pointer = Path(stage) / "store-paths.nix"
        pointer.write_text(f'{{ aarch64-linux = "{package}"; }}\n', encoding="utf-8")
        run(NIX, *trust, "--option", "substituters", CACHE, "upgrade-nix", "--profile", profile,
            "--nix-store-paths-url", pointer.as_uri(), output=False, timeout=900, lock=lock)
    check(runtime_version(release) == desired["version"], "upgrade selected an unexpected release")
    state = {**state, "phase": "upgraded", "next_gen": generation(profile)}
    state["next_target"] = profile_target(profile, state["next_gen"])
    save(state)
    activate_runtime()
    verify_runtime(release, desired["version"])
    check(protected_services() == protected, "a protected service changed across Nix upgrade")
    print(f'Upgraded Nix from {current} to {desired["version"]}.')


def rollback_install(state, lock=None):
    if state["phase"] == "installing":
        check(clean_surface(), "an interrupted installation has an unverified surface; journal retained")
        equal_snapshot(snapshot(), state["before"], "rollback")
        save({"phase": "rolled-back"})
        return
    installer = STATE / "nix-installer"
    pin = state["installer"]
    protected = None
    if os.path.lexists("/nix") or state["phase"] != "uninstalling":
        equal_snapshot(snapshot(), state["after"], "uninstall")
        check(matches_pin(installer, pin) and matches_pin(INSTALLER, pin),
              "retained or installed provisioning binary changed")
        receipt = load_json(RECEIPT)
        plan_base(receipt, pin["version"])
        validate_actions(receipt)
        check(digest(action_intent(receipt)) == state["intent_sha256"],
              "installed receipt differs from the audited installation plan")
        check(not mounted_in_nix(Path("/proc/self/mountinfo").read_text(encoding="utf-8")),
              "uninstall refused while a filesystem is mounted in /nix")
        protected = protected_services()
        active = [unit for unit in DAEMON
                  if run("systemctl", "is-active", unit, allowed=(0, 3, 4)) == "active"]
        try:
            run("systemctl", "stop", *DAEMON)
            equal_snapshot(snapshot(), state["after"], "uninstall")
            save({**state, "phase": "uninstalling"})
        except (BootstrapError, OSError, subprocess.TimeoutExpired):
            if active:
                run("systemctl", "start", *active)
            raise
        run(installer, "uninstall", "--no-confirm", RECEIPT, output=False, timeout=900, lock=lock)
    check(not os.path.lexists("/nix"),
          "official uninstall has not removed the store; bootstrap journal retained")
    residuals = [Path(name) for name in ROOT_RESIDUALS if os.path.lexists(name)]
    if residuals:
        residual_dir = Path(tempfile.mkdtemp(prefix="installer-residuals-", dir=STATE))
        for path in residuals:
            check(digest(stat_tree(path)) == state["after"][str(path)],
                  f"uninstall left a changed root compatibility path at {path}")
            name = str(path.relative_to("/root")).replace("/", "_")
            shutil.move(path, residual_dir / name)
    check(clean_surface(), "official uninstall left a Nix surface; bootstrap journal retained")
    equal_snapshot(snapshot(), state["before"], "rollback completion")
    if protected is not None:
        check(protected_services() == protected, "a protected service changed across Nix uninstall")
    save({"phase": "rolled-back"})
    print("Removed the SparkWerx-owned Nix installation using its verified upstream receipt.")


def rollback_upgrade(release, state):
    profile = profile_link()
    check(str(profile) == state["profile"], "the default Nix profile link changed since the upgrade")
    current = generation(profile)
    previous = state["previous_gen"]
    check(profile_target(profile, previous) == state["previous_target"], "prior Nix generation changed")
    if state["phase"] == "upgrading":
        check(current == previous, "upgrade stopped after an unverified profile change; journal retained")
    elif current != previous:
        check(current == state["next_gen"] and profile_target(profile, current) == state["next_target"] and
              NIX.resolve(strict=True) == Path(state["next_store_path"]) / "bin/nix",
              "the active Nix generation has changed since the upgrade")
        run(PROFILE / "bin/nix-env", "--profile", profile,
            "--switch-generation", re.fullmatch(rf"{profile.name}-(\d+)-link", previous).group(1))
        check(generation(profile) == previous, "prior Nix generation did not activate")
    protected = protected_services()
    activate_runtime()
    verify_runtime(release, state["previous_version"])
    check(protected_services() == protected, "a protected service changed across Nix rollback")
    save({"phase": "rolled-back"})
    print(f'Restored Nix {state["previous_version"]} in the prior default profile generation.')


def require_platform():
    check(platform.system() == "Linux" and platform.machine() in {"aarch64", "arm64"},
          "Nix bootstrap targets ARM64 Linux")
    # Factory boot jobs can remain queued after the local system manager and
    # graphical login are available. Query the manager over its system bus.
    state = run("systemctl", "--system", "show", "--property=SystemState", "--value")
    check(state in {"starting", "running", "degraded"},
          f"systemd cannot provision Nix in system state {state or 'unknown'}")


def operate(args, release):
    require_platform()
    if args.command == "plan":
        if os.geteuid() == 0:
            current_state = journal() or {"phase": "none"}
            check(current_state["phase"] not in {"installing", "uninstalling", "upgrading"},
                  "a bootstrap operation is pending; inspect its journal and run rollback")
        action, current = observe(release)
        target = release["runtime"]["version"]
        print({"install": f"Install pinned Nix {target} with its systemd daemon. "
                          "Create the /nix store, Nix build accounts and /etc/nix configuration, "
                          "and add the upstream shell initialization.",
               "upgrade": f"Upgrade the healthy Nix default profile from {current} to {target}.",
               "current": f"No change. The pinned Nix {target} runtime and daemon are present."}[action])
        return
    check(os.geteuid() == 0, f"{args.command} requires local root via sudo")
    with exclusive() as lock:
        state = journal() or {"phase": "none"}
        phase = state["phase"]
        if args.command == "rollback":
            if phase in {"installed", "installing", "uninstalling"}:
                rollback_install(state, lock)
            elif phase in {"upgraded", "upgrading"}:
                rollback_upgrade(release, state)
            elif phase in {"none", "rolled-back"}:
                print("No SparkWerx bootstrap operation to roll back.")
            else:
                raise BootstrapError("unrecognized bootstrap journal phase")
            return
        check(phase in {"none", "rolled-back", "installed", "upgraded"},
              "a bootstrap operation is pending; inspect its journal and run rollback")
        action, value = observe(release)
        if action == "current":
            verify_runtime(release, value)
            print(f"No change. Pinned Nix {value} and the daemon are healthy.")
        elif phase in {"installed", "upgraded"}:
            raise BootstrapError("the previously managed Nix installation has drifted")
        elif action == "install":
            fresh_install(release, args.installer, lock)
        else:
            upgrade_runtime(release, value, lock)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "apply", "rollback"))
    parser.add_argument("--installer", type=Path, help="use these local bytes for a fresh installation")
    args = parser.parse_args(argv)
    if args.installer and args.command != "apply":
        parser.error("--installer is available with apply")
    try:
        operate(args, load_json(RELEASE))
    except KeyboardInterrupt:
        print("Nix bootstrap interrupted. Inspect the local journal before retrying.", file=sys.stderr)
        return 130
    except (BootstrapError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"Nix bootstrap: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
