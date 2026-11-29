"""Register the optional SparkWerx Wayland sessions with Ubuntu GDM."""

import argparse
import configparser
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

STORE = Path("/nix/store")
GC_ROOTS = Path("/nix/var/nix/gcroots/sparkwerx-session-registration")
STATE = Path("/var/lib/sparkwerx-session-registration")
CURRENT = STATE / "current"
RECORD = STATE / "registration.json"
RECEIPT = STATE / "status.json"
MENU = Path("/usr/share/wayland-sessions")
BUNDLE = re.compile(
    r"/nix/store/[0-9a-df-np-sv-z]{32}-sparkwerx-local-sessions(?:-[A-Za-z0-9.+_-]+)?"
)
ENTRIES = {"hyprland": "Hyprland (SparkWerx)", "noctalia": "Noctalia (Umbriel)"}
PORTAL_MODELS = ("hyprland", "umbriel", "luciole")
PORTAL_METADATA = tuple(
    Path(f"xdg-desktop-portal/portals/sparkwerx-{name}.portal")
    for name in PORTAL_MODELS
)
PORTAL_PREFERENCES = tuple(
    Path(f"xdg-desktop-portal/{name}-portals.conf") for name in ("hyprland", "umbriel")
)
PORTAL_SERVICES = tuple(
    Path(f"dbus-1/services/org.freedesktop.impl.portal.desktop.{name}.service")
    for name in PORTAL_MODELS
)
PORTAL_ASSETS = (*PORTAL_METADATA, *PORTAL_PREFERENCES, *PORTAL_SERVICES)
SYSTEM_SHARE = Path("/usr/share")
OTHER_MENUS = (
    Path("/usr/local/share/wayland-sessions"),
    Path("/usr/share/xsessions"),
    Path("/usr/local/share/xsessions"),
    Path("/etc/X11/sessions"),
    Path("/etc/dm/Sessions"),
    Path("/usr/share/gdm/BuiltInSessions"),
)
FACTORY_ENTRIES = (
    "ubuntu.desktop",
    "ubuntu-wayland.desktop",
    "ubuntu-xorg.desktop",
    "gnome.desktop",
    "gnome-wayland.desktop",
    "gnome-xorg.desktop",
)
NIX_STORE = Path("/nix/var/nix/profiles/default/bin/nix-store")
UBUNTU_NIX_STORE = Path("/usr/bin/nix-store")
MAX_TEXT = 256 * 1024
UNREADABLE = object()


class RegistrationError(ValueError):
    """A registration diagnostic safe to show without file contents."""


def require(condition, message):
    if not condition:
        raise RegistrationError(message)


def menu_name(session):
    return f"sparkwerx-{session}.desktop"


DESKTOP_ASSETS = tuple(
    Path("wayland-sessions") / menu_name(session) for session in ENTRIES
)
ASSETS = (*DESKTOP_ASSETS, *PORTAL_ASSETS)
ASSET_DIRECTORIES = sorted({parent for asset in ASSETS for parent in asset.parents})


def asset_target(asset):
    return str(CURRENT / "share" / asset)


def publication_paths():
    return {
        "entries": [str(SYSTEM_SHARE / path) for path in DESKTOP_ASSETS],
        "portalAssets": [str(SYSTEM_SHARE / path) for path in PORTAL_ASSETS],
    }


def finding(code, path, message):
    return {"code": code, "path": str(path), "message": message}


def observe(findings, code, path, query):
    try:
        return query()
    except (OSError, ValueError, configparser.Error, subprocess.SubprocessError) as exc:
        detail = str(exc) if isinstance(exc, RegistrationError) else type(exc).__name__
        findings.append(finding(code, path, detail))
        return UNREADABLE


def read_ini(text):
    options = configparser.ConfigParser(
        interpolation=None, delimiters=("=",), strict=True
    )
    options.optionxform = str
    options.read_string(text)
    return options


def session_route(gdm):
    """Choose the next check or optional trial from observed local facts."""
    activity = gdm["activeState"]
    custom = gdm.get("customConfig", {})
    runtime = [gdm.get(key, {}) for key in ("gdmRuntimeConfig", "gdm3RuntimeConfig")]
    overrides = {config.get("waylandEnable") for config in runtime} - {
        None,
        "unspecified",
    }
    # GDM reads its runtime setting before custom.conf. Two disagreeing
    # runtime paths and unreadable overrides need a local check.
    if {"true", "false"} <= overrides:
        policy = "conflict"
    elif "unknown" in overrides:
        policy = "unknown"
    else:
        policy = next(iter(overrides), custom.get("waylandEnable"))
    preferences = {
        config.get("preferredDisplayServer") for config in (custom, *runtime)
    }
    reasons = list(gdm.get("observedWaylandBlockers", ()))
    if overrides == {"true"} and custom.get("waylandEnable") == "false":
        reasons = [
            reason
            for reason in reasons
            if reason != "gdm-custom-config-disables-wayland"
        ]
        reasons.append("gdm-runtime-enables-wayland")
    if gdm.get("nvidiaDrmModeset") is None:
        reasons.append("nvidia-drm-modeset-unverified")
    if "xorg" in preferences:
        reasons.append("gdm-prefers-xorg")
    if "legacy-xorg" in preferences:
        reasons.append("gdm-prefers-legacy-xorg")
    if policy == "unknown":
        reasons.append("gdm-wayland-policy-unverified")

    if activity in ("inactive", "failed", "not-found"):
        action = "recover-factory-gdm"
        reasons.insert(0, f"gdm-{activity}")
    elif activity != "active":
        action = "inspect-gdm"
        reasons.insert(0, f"gdm-{activity}")
    elif gdm.get("nvidiaDrmModeset") == "N" or gdm.get("xwaylandExecutable") is False:
        action = "resolve-wayland-prerequisites"
    elif policy == "conflict":
        action = "inspect-gdm"
        reasons.insert(0, "gdm-wayland-policy-conflict")
    elif policy == "false":
        action = "offer-guarded-greetd"
        reasons.extend(
            ("native-gdm-fallback-required", "guarded-greetd-login-unverified")
        )
    elif policy == "unknown":
        action = "inspect-gdm"
    else:
        action = "verify-at-gdm"

    reasons.append("live-gdm-selector-unverified")
    return {
        "action": action,
        "reasons": reasons,
        "effectiveWaylandEnable": policy or "unknown",
    }


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Host:
    def __init__(self, root=Path("/"), owner=0):
        # Fixtures supply a temporary root. The CLI has no path or UID override.
        self.root = root.resolve()
        self.owner = owner

    def path(self, name):
        return self.root / str(name).lstrip("/")

    def present(self, name):
        try:
            self.path(name).lstat()
        except FileNotFoundError:
            return False
        return True

    def directory(self, name, *, sticky=False, immutable=False):
        path = self.path(name)
        try:
            properties = path.lstat()
        except FileNotFoundError:
            raise RegistrationError(
                f"required directory is missing at {name}"
            ) from None
        mode = properties.st_mode
        require(
            stat.S_ISDIR(mode)
            and properties.st_uid == self.owner
            and (not mode & 0o022 or (sticky and mode & stat.S_ISVTX))
            and mode & 0o001,
            f"expected a trusted, traversable directory at {name}",
        )
        if immutable:
            require(not mode & 0o222, "the Nix export directory is writable")
        return path

    def file(self, name, *, executable=False, immutable=False):
        try:
            fd = os.open(self.path(name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            raise RegistrationError(f"required file is missing at {name}") from None
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != self.owner
            or info.st_mode & (0o222 if immutable else 0o022)
            or (executable and info.st_mode & 0o005 != 0o005)
        ):
            os.close(fd)
            raise RegistrationError(f"expected a trusted file at {name}")
        return os.fdopen(fd, "rb")

    def text(self, name, *, immutable=False):
        with self.file(name, immutable=immutable) as stream:
            data = stream.read(MAX_TEXT + 1)
        require(len(data) <= MAX_TEXT, "registration file exceeds the size limit")
        return data.decode("utf-8")

    def link(self, name):
        if not self.present(name):
            return None
        path = self.path(name)
        properties = path.lstat()
        require(
            stat.S_ISLNK(properties.st_mode) and properties.st_uid == self.owner,
            f"foreign file at {name}",
        )
        return os.readlink(path)

    def set_link(self, name, old, new):
        path = self.path(name)
        require(self.link(name) == old, f"{name} changed during registration")
        if old == new:
            return
        if new is None:
            path.unlink()
        elif old is None:
            path.symlink_to(new)
        else:
            with tempfile.TemporaryDirectory(
                prefix=".selection-", dir=path.parent
            ) as directory:
                temporary = Path(directory) / "current"
                temporary.symlink_to(new)
                require(self.link(name) == old, f"{name} changed during registration")
                os.replace(temporary, path)
        sync_directory(path.parent)

    def platform(self):
        require(sys.platform == "linux", "register sessions locally on Ubuntu Linux")
        require(
            re.search(
                r'^ID=(?:ubuntu|"ubuntu")$', self.text("/usr/lib/os-release"), re.M
            )
            and self.path("/usr/sbin/gdm3").is_file(),
            "Ubuntu GDM could not be identified",
        )

    def nix(self, *args):
        profile = self.present(NIX_STORE)
        executable = NIX_STORE if profile else UBUNTU_NIX_STORE
        resolved = self.path(executable).resolve(strict=True)
        parent = STORE if profile else UBUNTU_NIX_STORE.parent
        self.directory(parent, sticky=profile)
        require(
            resolved.is_relative_to(self.path(parent)),
            "expected the system Nix executable",
        )
        with self.file(
            "/" + str(resolved.relative_to(self.root)),
            executable=True,
            immutable=profile,
        ):
            pass
        result = subprocess.run(
            [str(self.path(executable)), "--store", "daemon", *map(str, args)],
            # Nix dispatches its nix-store frontend through argv[0].
            executable=str(resolved),
            check=False,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=30,
            env={
                "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                "LC_ALL": "C",
                "NIX_CONFIG": "substitute = false\nbuilders =\nmax-jobs = 0",
            },
        )
        require(
            result.returncode == 0,
            "the system Nix store could not verify or retain the export",
        )
        return result.stdout.strip()

    def resolve_export(self, argument):
        resolved = argument.resolve(strict=True)
        require(resolved.is_relative_to(self.root), "expected a local Nix export")
        candidate = "/" + str(resolved.relative_to(self.root))
        require(
            BUNDLE.fullmatch(candidate),
            "expected the sparkwerx-local-sessions Nix store output",
        )
        return candidate

    def export(self, bundle):
        require(
            isinstance(bundle, str) and BUNDLE.fullmatch(bundle),
            "invalid Nix export identity",
        )
        self.directory("/nix")
        self.directory(STORE, sticky=True)
        relatives = ("", "bin", *(Path("share") / path for path in ASSET_DIRECTORIES))
        for relative in relatives:
            self.directory(Path(bundle) / relative, immutable=True)
        with self.file(
            Path(bundle) / "bin/sparkwerx-session-verify",
            executable=True,
            immutable=True,
        ):
            pass
        for session, label in ENTRIES.items():
            wrapper = Path(bundle) / f"bin/sparkwerx-session-{session}"
            with self.file(wrapper, executable=True, immutable=True):
                pass
            metadata = Path(bundle) / "share/wayland-sessions" / menu_name(session)
            entry = read_ini(self.text(metadata, immutable=True))
            require(
                entry.sections() == ["Desktop Entry"] and not entry.defaults(),
                f"invalid groups in {menu_name(session)}",
            )
            fields = entry["Desktop Entry"]
            require(
                fields.get("Type") == "Application"
                and fields.get("Name") == label
                and fields.get("DesktopNames")
                == {"hyprland": "Hyprland;", "noctalia": "Umbriel;"}[session]
                and fields.get("Exec") == fields.get("TryExec") == str(wrapper)
                and all(
                    fields.get(key, "false") == "false"
                    for key in ("NoDisplay", "Hidden")
                ),
                f"invalid registration metadata in {menu_name(session)}",
            )
            require(
                self.path(metadata).stat().st_mode & stat.S_IROTH,
                f"{menu_name(session)} must be readable by GDM",
            )
        share = Path(bundle) / "share"
        for asset in PORTAL_ASSETS:
            require(
                self.path(share / asset).stat().st_mode & stat.S_IROTH,
                f"{asset} must be readable by the desktop session",
            )
        for name, metadata, service in zip(
            PORTAL_MODELS, PORTAL_METADATA, PORTAL_SERVICES
        ):
            provider = read_ini(self.text(share / metadata, immutable=True))
            bus_name = service.stem
            require(
                provider.get("portal", "DBusName", fallback=None) == bus_name
                and provider.get("portal", "Interfaces", fallback="").strip(),
                f"invalid portal provider descriptor {metadata}",
            )
            definition = read_ini(self.text(share / service, immutable=True))
            group = "D-BUS Service"
            executable = definition.get(group, "Exec", fallback="")
            require(
                definition.get(group, "Name", fallback=None) == bus_name
                and not definition.has_option(group, "SystemdService")
                and executable == str(Path(bundle) / f"bin/sparkwerx-portal-{name}"),
                f"invalid D-Bus portal activation {service}",
            )
            with self.file(executable, executable=True, immutable=True):
                pass
        for preferences in PORTAL_PREFERENCES:
            configuration = read_ini(self.text(share / preferences, immutable=True))
            require(
                configuration.get("preferred", "default", fallback="").strip(),
                f"invalid portal preferences {preferences}",
            )
        self.nix("--check-validity", bundle)

    def state_directory(self):
        if not self.present(STATE):
            self.directory(STATE.parent)
            self.path(STATE).mkdir(mode=0o755)
            self.path(STATE).chmod(0o755)
            sync_directory(self.path(STATE.parent))
        self.directory(STATE)

    def read_record(self, name, mode):
        if not self.present(STATE):
            return None
        self.directory(STATE)
        if not self.present(name):
            return None
        require(
            stat.S_IMODE(self.path(name).lstat().st_mode) == mode,
            f"unexpected permissions for {name}",
        )
        record = json.loads(self.text(name))
        validate_record(record)
        return record

    def journal_present(self):
        if not self.present(RECORD):
            return False
        info = self.path(RECORD).lstat()
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == self.owner
            and stat.S_IMODE(info.st_mode) == 0o600,
            "private registration journal ownership or mode changed",
        )
        return True

    def load_record(self):
        return self.read_record(RECORD, 0o600) or new_record()

    def load_receipt(self):
        return self.read_record(RECEIPT, 0o644)

    def write_state(self, name, record, prior, mode):
        target = self.path(name)
        validate_record(record)
        fd, temporary = tempfile.mkstemp(prefix=".registration-", dir=target.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(record, stream, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fchmod(stream.fileno(), mode)
                os.fsync(stream.fileno())
            require(self.read_record(name, mode) == prior, f"{name} changed")
            if prior is not None:
                os.replace(temporary, target)
            else:
                os.link(temporary, target, follow_symlinks=False)
            sync_directory(target.parent)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def write_record(self, record, prior):
        previous = prior if self.present(RECORD) else None
        require(
            previous is not None or prior == new_record(),
            "registration journal disappeared",
        )
        self.write_state(RECORD, record, previous, 0o600)

    def write_receipt(self, record):
        # The private record only uses store identities at schema version 1.
        # Keep the public projection explicit if the journal gains private data.
        public = {key: record[key] for key in new_record()}
        previous = self.load_receipt()
        if public != previous:
            self.write_state(RECEIPT, public, previous, 0o644)

    def pin_path(self, bundle):
        return GC_ROOTS / Path(bundle).name

    def pin(self, bundle):
        self.directory(GC_ROOTS.parent)
        if not self.present(GC_ROOTS):
            self.path(GC_ROOTS).mkdir(mode=0o755)
            self.path(GC_ROOTS).chmod(0o755)
            sync_directory(self.path(GC_ROOTS.parent))
        self.directory(GC_ROOTS)
        name = self.pin_path(bundle)
        require(self.link(name) is None, f"foreign GC root at {name}")
        self.nix("--add-root", name, "--realise", bundle)
        require(
            self.link(name) == bundle, "Nix did not retain the exact session export"
        )
        sync_directory(self.path(GC_ROOTS))

    def factory_files(self):
        return sorted(
            str(directory / name)
            for directory in (MENU, Path("/usr/share/xsessions"))
            for name in FACTORY_ENTRIES
            if self.path(directory / name).is_file()
        )

    def gdm_activity(self):
        for unit in ("gdm.service", "gdm3.service"):
            try:
                output = subprocess.run(
                    [
                        str(self.path("/usr/bin/systemctl")),
                        "--system",
                        "show",
                        "--no-pager",
                        "--property=LoadState",
                        "--property=ActiveState",
                        unit,
                    ],
                    env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"},
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=8,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                return "unknown"
            rows = [
                line.partition("=")
                for line in output.stdout.splitlines()
                if "=" in line
            ]
            fields = {key: value for key, _, value in rows}
            if len(rows) != len(fields) or set(fields) != {"LoadState", "ActiveState"}:
                return "unknown"
            if (
                fields["LoadState"] == "not-found"
                and fields["ActiveState"] == "inactive"
                and output.returncode in (0, 4)
            ):
                continue
            if (
                output.returncode == 0
                and fields["LoadState"] in ("loaded", "masked")
                and fields["ActiveState"]
                in (
                    "active",
                    "inactive",
                    "activating",
                    "deactivating",
                    "failed",
                    "reloading",
                    "maintenance",
                    "refreshing",
                )
            ):
                return fields["ActiveState"]
            return "unknown"
        return "not-found"

    def wayland_evidence(self):
        def settings(path):
            try:
                if not self.present(path):
                    return {
                        "waylandEnable": "unspecified",
                        "preferredDisplayServer": "unspecified",
                    }
                values = read_ini(self.text(path))
                wayland = values.get("daemon", "WaylandEnable", fallback="unspecified")
                server = values.get(
                    "daemon", "PreferredDisplayServer", fallback="unspecified"
                )
                return {
                    "waylandEnable": wayland
                    if wayland in ("true", "false", "unspecified")
                    else "unknown",
                    "preferredDisplayServer": server
                    if server in ("wayland", "xorg", "legacy-xorg", "unspecified")
                    else "unknown",
                }
            except (ValueError, OSError, configparser.Error):
                return {"waylandEnable": "unknown", "preferredDisplayServer": "unknown"}

        static = settings("/etc/gdm3/custom.conf")
        runtime = settings("/run/gdm/custom.conf")
        alternate = settings("/run/gdm3/custom.conf")
        try:
            modeset = (
                self.path("/sys/module/nvidia_drm/parameters/modeset")
                .read_text()
                .strip()
            )
        except OSError:
            modeset = None
        xwayland = os.access(self.path("/usr/bin/Xwayland"), os.X_OK)
        blockers = [
            name
            for name, observed in (
                (
                    "gdm-custom-config-disables-wayland",
                    static["waylandEnable"] == "false",
                ),
                (
                    "gdm-runtime-config-disables-wayland",
                    runtime["waylandEnable"] == "false",
                ),
                (
                    "gdm3-runtime-config-disables-wayland",
                    alternate["waylandEnable"] == "false",
                ),
                ("nvidia-drm-modeset-off", modeset == "N"),
                ("xwayland-unavailable", not xwayland),
            )
            if observed
        ]
        evidence = {
            "activeState": self.gdm_activity(),
            "customConfig": static,
            "gdmRuntimeConfig": runtime,
            "gdm3RuntimeConfig": alternate,
            "nvidiaDrmModeset": modeset if modeset in ("Y", "N") else None,
            "xwaylandExecutable": xwayland,
            "observedWaylandBlockers": blockers,
            "liveMenuVerified": False,
            "policy": (
                "Registered entries describe files on disk. The live selector and "
                "an optional guarded greetd login each need physical console verification."
            ),
        }
        evidence["sessionRoute"] = session_route(evidence)
        return evidence


def new_record():
    return {
        "schemaVersion": 1,
        "current": None,
        "previous": None,
        "retained": [],
        "pending": None,
    }


def validate_record(record):
    require(
        isinstance(record, dict)
        and record.keys() == new_record().keys()
        and type(record["schemaVersion"]) is int
        and record["schemaVersion"] == 1,
        "unrecognized registration journal",
    )
    retained = record["retained"]
    require(
        isinstance(retained, list)
        and all(isinstance(item, str) and BUNDLE.fullmatch(item) for item in retained)
        and retained == sorted(set(retained)),
        "unrecognized registration retention list",
    )
    for name in ("current", "previous"):
        require(
            record[name] is None or record[name] in retained, "invalid selected export"
        )
    value = record["pending"]
    require(
        value is None
        or (
            isinstance(value, dict)
            and value.keys() == {"target"}
            and (
                value["target"] is None
                or (
                    isinstance(value["target"], str)
                    and BUNDLE.fullmatch(value["target"])
                )
            )
            and value["target"] != record["current"]
        ),
        "unrecognized pending registration",
    )


class Registration:
    def __init__(self, host):
        self.host = host

    def observe_surface(self, record, findings):
        h = self.host
        for directory in ASSET_DIRECTORIES:
            name = SYSTEM_SHARE / directory
            observe(findings, "required-directory", name, lambda: h.directory(name))
        current = observe(
            findings, "foreign-selection", CURRENT, lambda: h.link(CURRENT)
        )
        targets = {record["current"]}
        pending = record["pending"]
        if pending is not None:
            targets.add(pending["target"])
        if current is not UNREADABLE and current not in targets:
            findings.append(
                finding("selection-drift", CURRENT, f"foreign link at {CURRENT}")
            )
        for asset in ASSETS:
            host_name = SYSTEM_SHARE / asset
            found = observe(
                findings, "foreign-asset", host_name, lambda: h.link(host_name)
            )
            target = asset_target(asset)
            if pending is not None:
                possible = {None, target}
            else:
                possible = {target if record["current"] else None}
            if found is not UNREADABLE and found not in possible:
                code = "missing-asset" if found is None else "foreign-asset"
                findings.append(
                    finding(
                        code,
                        host_name,
                        f"foreign or missing session asset at {host_name}",
                    )
                )
        for asset in PORTAL_ASSETS:
            alternative = Path("/usr/local/share") / asset
            exists = observe(
                findings,
                "asset-unreadable",
                alternative,
                lambda: h.present(alternative),
            )
            if exists is True:
                findings.append(
                    finding(
                        "foreign-portal-asset",
                        alternative,
                        f"conflicting portal asset at {alternative}",
                    )
                )
        for session in ENTRIES:
            name = menu_name(session)
            for directory in (MENU, *OTHER_MENUS):
                variants = (
                    f"sparkwerx-{session}-xorg.desktop",
                    f"sparkwerx-{session}-wayland.desktop",
                )
                if directory != MENU:
                    variants = (name, *variants)
                for variant in variants:
                    alternative = directory / variant
                    exists = observe(
                        findings,
                        "asset-unreadable",
                        alternative,
                        lambda: h.present(alternative),
                    )
                    if exists is True:
                        findings.append(
                            finding(
                                "foreign-session-id",
                                alternative,
                                f"conflicting GDM identifier {name}",
                            )
                        )
        roots_present = observe(
            findings, "gc-roots-unreadable", GC_ROOTS, lambda: h.present(GC_ROOTS)
        )
        if roots_present is True:
            for directory in (GC_ROOTS.parent, GC_ROOTS):
                observe(
                    findings,
                    "gc-roots-unreadable",
                    directory,
                    lambda: h.directory(directory),
                )
        for bundle in record["retained"]:
            name = h.pin_path(bundle)
            pinned = observe(findings, "foreign-gc-root", name, lambda: h.link(name))
            if pinned is not UNREADABLE and pinned != bundle:
                code = "missing-gc-root" if pinned is None else "foreign-gc-root"
                findings.append(
                    finding(code, name, "a retained session GC root changed")
                )
        candidate = pending["target"] if pending else None
        if candidate and candidate not in record["retained"]:
            name = h.pin_path(candidate)
            pin = observe(findings, "foreign-gc-root", name, lambda: h.link(name))
            if pin is not UNREADABLE and pin not in (None, candidate):
                findings.append(
                    finding("foreign-gc-root", name, "foreign candidate GC root")
                )
        return current

    def inspect(self, record):
        findings = []
        current = self.observe_surface(record, findings)
        if findings:
            raise RegistrationError(findings[0]["message"])
        return current

    def public_status(self):
        """Inspect registration and its exact selection without opening the private journal."""
        h = self.host
        findings = []
        receipt = observe(findings, "receipt-unverified", RECEIPT, h.load_receipt)
        journal = observe(findings, "journal-unverified", RECORD, h.journal_present)
        state = "receipt" if isinstance(receipt, dict) else "empty"
        if receipt is UNREADABLE or journal is UNREADABLE:
            state = "unverified"
        elif receipt is None and journal:
            state = "legacy"
            findings.append(
                finding(
                    "legacy-private-state",
                    RECORD,
                    "The private registration has no public receipt. An authorized registration can verify it.",
                )
            )
        record = receipt if isinstance(receipt, dict) else new_record()
        expected = record["current"]
        if state == "legacy":
            # Observe the legacy graph without treating it as owned, settled,
            # or eligible for an unverified unchanged result.
            observed = observe(
                findings, "foreign-selection", CURRENT, lambda: h.link(CURRENT)
            )
            if isinstance(observed, str) and BUNDLE.fullmatch(observed):
                record = dict(record, current=observed, retained=[observed])
        current = self.observe_surface(record, findings)
        current = (
            current if isinstance(current, str) and BUNDLE.fullmatch(current) else None
        )
        if current is not None:
            observe(findings, "export-unverified", current, lambda: h.export(current))
        if (
            state == "receipt"
            and journal is False
            and record["retained"]
            and record["pending"] is None
        ):
            findings.append(
                finding(
                    "missing-private-journal",
                    RECORD,
                    "The settled registration journal is missing.",
                )
            )
        if record["pending"] is not None:
            findings.append(
                finding(
                    "pending-registration",
                    RECEIPT,
                    "Registration requires recovery. Use the authorized rollback command.",
                )
            )
        sampled = observe(findings, "receipt-unverified", RECEIPT, h.load_receipt)
        if sampled != receipt:
            state = "unverified"
            findings.append(
                finding(
                    "registration-changed",
                    RECEIPT,
                    "Registration changed during inspection. Rerun status.",
                )
            )
        factory = observe(findings, "factory-entries-unverified", MENU, h.factory_files)
        if factory is UNREADABLE:
            factory = []
        if not factory:
            findings.append(
                finding(
                    "missing-factory-session",
                    MENU,
                    "No stock Ubuntu or GNOME session entry was found.",
                )
            )
        if state in ("legacy", "unverified"):
            status = "unverified"
        elif record["pending"] is not None:
            status = "recovery-required"
        elif findings:
            status = "drifted"
        else:
            status = "registered" if current else "unregistered"
        return {
            "schemaVersion": 1,
            "status": status,
            "current": current,
            "expectedCurrent": expected,
            "currentVerified": status == "registered",
            "previous": record["previous"] if state == "receipt" else None,
            "rollbackAvailable": state == "receipt"
            and (record["pending"] is not None or expected != record["previous"]),
            "retained": record["retained"] if state == "receipt" else [],
            "findings": findings,
            **publication_paths(),
            "factoryEntries": factory,
            "gdm": h.wayland_evidence(),
        }

    def public_plan(self, argument):
        """Preview an exact local export as the operator's unprivileged account."""
        h = self.host
        result = self.public_status()
        findings = list(result["findings"])
        action = "blocked"
        candidate = observe(
            findings, "candidate-unverified", STORE, lambda: h.resolve_export(argument)
        )
        pin = None
        if candidate is not UNREADABLE:
            if candidate != result["current"] or not result["currentVerified"]:
                observe(
                    findings,
                    "candidate-unverified",
                    candidate,
                    lambda: h.export(candidate),
                )
            pin = h.pin_path(candidate)
            root = observe(findings, "foreign-gc-root", pin, lambda: h.link(pin))
            known = candidate in result["retained"]
            legacy = (
                [item["code"] for item in findings] == ["legacy-private-state"]
                and candidate == result["current"]
                and root == candidate
            )
            if root is not UNREADABLE and root is not None and not known and not legacy:
                findings.append(
                    finding("foreign-gc-root", pin, "candidate GC root already exists")
                )
            if not findings:
                action = "unchanged" if result["current"] == candidate else "register"
            elif legacy:
                action = "reconcile"
        return {
            **result,
            "findings": findings,
            "action": action,
            "candidate": candidate if candidate is not UNREADABLE else None,
            "gcRoot": str(pin) if pin else None,
        }

    def plan(self, argument):
        result = self.public_plan(argument)
        if result["action"] == "blocked":
            raise RegistrationError(result["findings"][0]["message"])
        return result

    def status(self):
        h = self.host
        record = h.load_record()
        current = self.inspect(record)
        if record["pending"] is None and current is not None:
            h.export(current)
        return {
            "status": (
                "recovery-required"
                if record["pending"] is not None
                else "registered"
                if current
                else "unregistered"
            ),
            "current": current,
            "previous": record["previous"],
            "rollbackAvailable": (
                record["pending"] is not None or record["current"] != record["previous"]
            ),
            "retained": record["retained"],
            **publication_paths(),
            "factoryEntries": h.factory_files(),
            "gdm": h.wayland_evidence(),
        }

    def select(self, target, old_targets):
        # A single pivot selects the session and portal assets. The public links
        # appear before the pivot and are dangling until the package is set.
        h = self.host
        old = h.link(CURRENT)
        require(old in old_targets, f"foreign link at {CURRENT}")
        if target is None:
            h.set_link(CURRENT, old, None)
        for asset in ASSETS:
            name = SYSTEM_SHARE / asset
            desired = asset_target(asset)
            found = h.link(name)
            require(found in (None, desired), f"foreign session asset at {name}")
            h.set_link(name, found, desired if target else None)
        if target is not None:
            h.set_link(CURRENT, old, target)

    def restore(self):
        h = self.host
        record = h.load_record()
        require(record["pending"] is not None, "no interrupted registration to restore")
        self.inspect(record)
        before = record["current"]
        candidate = record["pending"]["target"]
        if before is not None:
            h.export(before)
        self.select(before, {before, candidate})
        retained = set(record["retained"])
        # A greeter can open the new entry after the pivot, even before the
        # journal has settled. Preserve any already pinned generation.
        if candidate and h.link(h.pin_path(candidate)) == candidate:
            retained.add(candidate)
        recovered = dict(record, pending=None, retained=sorted(retained))
        self.inspect(recovered)
        h.write_record(recovered, record)
        h.write_receipt(recovered)
        return self.status()

    def transition(self, record, target):
        h = self.host
        self.inspect(record)
        require(
            record["pending"] is None, "registration was interrupted. Run rollback."
        )
        receipt = h.load_receipt()
        require(
            receipt is None or receipt["pending"] is None,
            "registration publication was interrupted. Run rollback.",
        )
        if target == record["current"]:
            result = self.status()
            if receipt is not None or h.journal_present():
                h.write_receipt(record)
            return result
        new_pin = target is not None and target not in record["retained"]
        if target is not None:
            h.export(target)
            require(
                h.factory_files(), "no stock Ubuntu or GNOME session entry was found"
            )
        if new_pin:
            require(
                h.link(h.pin_path(target)) is None, "candidate GC root already exists"
            )
        h.state_directory()
        pending = dict(record, pending={"target": target})
        h.write_receipt(pending)
        h.write_record(pending, record)
        try:
            if new_pin:
                h.pin(target)
            self.select(target, {record["current"]})
            retained = sorted(
                {*record["retained"], target} if target else record["retained"]
            )
            settled = dict(
                record,
                current=target,
                previous=record["current"],
                retained=retained,
                pending=None,
            )
            self.inspect(settled)
            h.write_record(settled, pending)
            h.write_receipt(settled)
        except (Exception, KeyboardInterrupt):
            try:
                self.restore()
            except (Exception, KeyboardInterrupt):
                print("Registration recovery required. Run rollback.", file=sys.stderr)
            raise
        return self.status()

    def change(self, action, argument=None):
        require(
            action in {"register", "unregister", "rollback"},
            "unknown registration action",
        )
        h = self.host
        record = h.load_record()
        if action == "rollback":
            if record["pending"] is not None:
                return self.restore()
            receipt = h.load_receipt()
            if receipt is not None and receipt != record:
                # An interruption between the two records leaves the private
                # commit authoritative after the actual graph checks out.
                result = self.status()
                h.write_receipt(record)
                return result
            require(
                record["current"] != record["previous"], "no prior selection to restore"
            )
            target = record["previous"]
        else:
            target = h.resolve_export(argument) if action == "register" else None
        return self.transition(record, target)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sparkwerx sessions", description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for name, description in (
        ("plan", "inspect a store export and preview GDM registration"),
        ("register", "install or upgrade the two Wayland entries"),
        ("unregister", "remove the two registered Wayland entries"),
        ("status", "inspect installed entries and GDM Wayland policy"),
        (
            "rollback",
            "restore the last selection or recover an interrupted registration",
        ),
    ):
        command = actions.add_parser(name, help=description)
        if name in ("plan", "register"):
            command.add_argument("export", type=Path)
    options = parser.parse_args(argv)
    host = Host()
    registration = Registration(host)
    if options.action in ("plan", "status"):
        findings = []
        platform = observe(
            findings, "platform-unverified", "/usr/sbin/gdm3", host.platform
        )
        if platform is UNREADABLE:
            gdm = {"activeState": "unknown", "liveMenuVerified": False}
            gdm["sessionRoute"] = session_route(gdm)
            result = {
                "schemaVersion": 1,
                "status": "unverified",
                "current": None,
                "expectedCurrent": None,
                "currentVerified": False,
                "previous": None,
                "rollbackAvailable": False,
                "retained": [],
                "findings": findings,
                **publication_paths(),
                "factoryEntries": [],
                "gdm": gdm,
            }
            if options.action == "plan":
                result.update(action="blocked", candidate=None, gcRoot=None)
        elif options.action == "plan":
            result = registration.public_plan(options.export)
        else:
            result = registration.public_status()
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    try:
        require(os.geteuid() == 0, "use sudo for the local GDM registration commands")
        host.platform()
        from . import greeter
        from .lock import host_lock

        try:
            with host_lock():
                greeter.require_registration_idle()
                registration.change(options.action, getattr(options, "export", None))
                result = registration.public_status()
        except (greeter.GreeterError, RuntimeError) as exc:
            raise RegistrationError(str(exc)) from None
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except KeyboardInterrupt:
        print(
            "Registration interrupted. Inspect status before trying again.",
            file=sys.stderr,
        )
        return 130
    except (
        OSError,
        ValueError,
        RuntimeError,
        configparser.Error,
        subprocess.SubprocessError,
    ) as exc:
        detail = str(exc) if isinstance(exc, RegistrationError) else type(exc).__name__
        print(f"Session registration failed. {detail}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
