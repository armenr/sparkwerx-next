"""Build a portable archive and a digest-bound activation command on the workstation."""

import hashlib
import json
from pathlib import Path
import sys
import tarfile
import zipfile


def package(pin_file, archive, output):
    pin = json.loads(pin_file.read_bytes())
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != pin["archiveSha256"]:
            raise ValueError("Tailscale archive differs from the pinned upstream digest")
    name = "sparkwerx-management.pyz"
    dest = output / name
    source = Path(__file__).resolve().parent
    prefix = f"tailscale_{pin['version']}_arm64/"
    with tarfile.open(archive, "r:gz") as vendor, zipfile.ZipFile(dest, "w") as bundle:
        files = {"__main__.py": (source / "management.py").read_bytes(),
                 "tailscaled.service": (source / "tailscaled.service").read_bytes()}
        for binary in ("tailscale", "tailscaled"):
            member = vendor.getmember(prefix + binary)
            if not member.isfile():
                raise ValueError("Expected regular files for the upstream ARM64 binaries")
            files[binary] = vendor.extractfile(member).read()
        digests = {key: hashlib.sha256(value).hexdigest() for key, value in files.items() if key != "__main__.py"}
        if digests != pin["files"]:
            raise ValueError("The management files differ from the pinned release manifest")
        files["lib/__init__.py"] = b""
        for module in ("management_identity.py", "tailscale_cli.py"):
            files["lib/" + module] = (source.parent / "lib" / module).read_bytes()
        files["release.json"] = json.dumps(pin, sort_keys=True).encode("ascii")
        for key, value in files.items():
            # Fixed ZIP timestamps make the digest independent of the build time.
            bundle.writestr(zipfile.ZipInfo(key), value, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    with dest.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    # The operator copies this command from the trusted workstation. The caller's
    # shell opens the input file. Root verifies its private copy before executing.
    for action in ("plan", "apply", "rollback"):
        prefix = "" if action == "plan" else "sudo "
        temporary = "/tmp" if action == "plan" else "/run"
        command = (
            f"{prefix}/bin/sh -c 'set -eu; umask 077; cd /; "
            f'd=$(/usr/bin/mktemp -d {temporary}/sparkwerx-bootstrap.XXXXXXXX); '
            'trap "/usr/bin/unlink \\"$d/p.pyz\\"; /usr/bin/rmdir \\"$d\\"" EXIT; '
            'trap "exit 129" HUP; trap "exit 130" INT; trap "exit 143" TERM; '
            '/usr/bin/cat > "$d/p.pyz"; '
            'printf "%s  %s\\n" "$1" "$d/p.pyz" | /usr/bin/sha256sum -c --status; '
            f'/usr/bin/python3 -I "$d/p.pyz" --{action}\' sparkwerx {digest} < ./{name}\n'
        )
        (output / f"{action}.txt").write_text(command)


if __name__ == "__main__":
    package(*map(Path, sys.argv[1:]))
