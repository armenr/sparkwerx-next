"""Run the developer checks shared by local checkouts and ARM64 CI."""

import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent


def run(*args):
    print("+", *args, flush=True)
    subprocess.run(args, cwd=ROOT, check=True)


def main():
    output = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT
    )
    files = []
    for entry in output.split(b"\0"):
        if not entry:
            continue
        path = Path(entry.decode())
        if (ROOT / path).is_file() and not (ROOT / path).is_symlink():
            files.append(path)

    python_files = []
    shell_files = []
    for path in files:
        with (ROOT / path).open("rb") as stream:
            shebang = stream.readline(256) if stream.read(2) == b"#!" else b""
        if path.suffix == ".py" or b"python" in shebang:
            python_files.append(str(path))
        if path.suffix == ".sh" or shebang.strip().split(b"/")[-1] in {b"sh", b"bash", b"env bash", b"env sh"}:
            shell_files.append(str(path))
        if path.suffix == ".json":
            try:
                json.loads((ROOT / path).read_bytes())
            except ValueError as error:
                raise SystemExit(f"{path}: {error}") from error
    run("ruff", "check", "--no-cache", "--select", "E9,F63,F7,F82", "--", *python_files)
    if shell_files:
        run("shellcheck", "--severity=error", "--", *shell_files)
    workflows = sorted(str(path) for path in files if path.parent == Path(".github/workflows")
                       and path.suffix in {".yaml", ".yml"})
    run("actionlint", *workflows)
    run(sys.executable, "-B", "dev/check_docs.py")
    run(sys.executable, "-B", "-m", "unittest", "discover", "-s", "dev", "-p", "test_*.py")


if __name__ == "__main__":
    main()
