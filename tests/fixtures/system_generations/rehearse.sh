#!/usr/bin/env bash
# Run as root inside a fresh disposable Debian or Ubuntu systemd container.
# Arguments are the checkout and two realized configs with different boot edges.
# Pass --controller-only first when rehearsing before dispatcher integration.
set -euo pipefail

controller_only=false
if [[ ${1:-} == --controller-only ]]; then
    controller_only=true
    shift
fi
repo=${1:?checkout path required}
canary=${2:?realized no-boot canary required}
boot_canary=${3:?realized boot canary required}
[[ $EUID == 0 && $(ps -p 1 -o comm=) == systemd ]]
systemd-detect-virt --quiet --container
[[ -d $canary && -d $boot_canary && $canary != "$boot_canary" ]]

if [[ $controller_only == true ]]; then
    cli=(python3 -B "$repo/system/generations.py")
else
    cli=("$repo/sparkwerx" system)
fi
units=/etc/systemd/system
marker=/etc/sparkwerx/system-canary
manager_state=/var/lib/system-manager/state/system-manager-state.json
journal=/var/lib/sparkwerx/system-generations/state.json
profile=/nix/var/nix/profiles/system-manager-profiles/system-manager
roots=/nix/var/nix/gcroots/sparkwerx-system-generations
current=/nix/var/nix/gcroots/system-manager-current
guard=sparkwerx-system-guard.timer
boot_edge=$units/default.target.wants/system-manager.target
tmpfiles=/etc/tmpfiles.d/sparkwerx-generation-qa.conf
sentinel=/run/sparkwerx-generation-qa-must-stay-absent

absent() {
    for path in "$@"; do
        [[ ! -e $path && ! -L $path ]] || { printf 'Unexpected path %s\n' "$path" >&2; return 1; }
    done
}

status_fields() {
    local expected_accepted=$1 expected_active=$2 expected_pending=$3
    python3 -c '
import json
import sys

view = json.load(sys.stdin)
accepted, active, pending = sys.argv[1:]
assert view["accepted"] == (accepted or None), view
assert view["active"] == view["selected"] == (active or None), view
assert bool(view["pending"]) == (pending == "yes"), view
' "$expected_accepted" "$expected_active" "$expected_pending"
}

absent "$journal" "$manager_state" "$profile" "$current" "$marker" "$boot_edge" "$roots" \
    "$units/$guard" "$units/sparkwerx-system-guard.service" "$units/userborn.service" "$tmpfiles" "$sentinel"
"${cli[@]}" status | status_fields '' '' no
runuser -u nobody -- "${cli[@]}" plan "$canary"
absent "$journal" "$manager_state" "$profile" "$marker"

# Use unrelated administrator-owned resources that an unbounded engine might touch.
printf 'f %s 0644 root root -\n' "$sentinel" > "$tmpfiles"
cat > "$units/userborn.service" <<'EOF'
[Unit]
Description=Unrelated administrator-owned test unit
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/true
EOF
systemctl daemon-reload
systemctl start userborn.service
userborn_invocation=$(systemctl show userborn.service -p InvocationID --value)
[[ -n $userborn_invocation ]]
useradd --no-create-home --shell /run/system-manager/sw/bin/bash sparkwerx-generation-qa
protected=(/etc/passwd /etc/group /etc/shadow /etc/nix/nix.conf "$tmpfiles" "$units/userborn.service")
before=$(sha256sum "${protected[@]}")

printf '\nFirst activation and rollback to the original empty state\n'
"${cli[@]}" apply "$canary"
systemctl is-enabled --quiet "$guard"
for unit in "$guard" sparkwerx-system-canary.service system-manager.target; do
    systemctl is-active --quiet "$unit"
done
"${cli[@]}" status | status_fields '' "$canary" yes
"${cli[@]}" rollback
"${cli[@]}" status | status_fields '' '' no
absent "$marker" "$profile" "$profile-1-link" "$current" "$roots/${canary##*/}" "$units/$guard" "$sentinel"
[[ $(sha256sum "${protected[@]}") == "$before" ]]
[[ $(systemctl show userborn.service -p InvocationID --value) == "$userborn_invocation" ]]
systemctl is-active --quiet userborn.service

printf '\nConfirm the first generation and inspect it without privileges\n'
"${cli[@]}" apply "$canary"
"${cli[@]}" confirm
runuser -u nobody -- "${cli[@]}" status | status_fields "$canary" "$canary" no
runuser -u nobody -- "${cli[@]}" plan "$canary" | python3 -c 'import json, sys; assert json.load(sys.stdin)["plan"] == "no-change"'
[[ $(readlink -f "$profile-1-link") == "$canary" ]]

printf '\nLet the real systemd timer restore the first generation after expiry\n'
"${cli[@]}" apply "$boot_canary"
"${cli[@]}" status | status_fields "$canary" "$boot_canary" yes
[[ -L $boot_edge ]]
python3 - "$journal" <<'PY'
import json
import os
from pathlib import Path
import sys
import time

journal = Path(sys.argv[1])
data = json.loads(journal.read_text())
assert data["pending"]["stage"] == "ready"
data["pending"]["deadline"] = int(time.time()) - 1
temporary = journal.with_name("qa-expired-state.json")
temporary.write_text(json.dumps(data) + "\n")
temporary.chmod(journal.stat().st_mode & 0o777)
os.replace(temporary, journal)
PY
for ((seconds = 0; seconds < 30; seconds++)); do
    [[ -e $units/$guard ]] || break
    sleep 1
done
"${cli[@]}" status | status_fields "$canary" "$canary" no
absent "$units/$guard" "$units/sparkwerx-system-guard.service" "$boot_edge" \
    "$profile-2-link" "$roots/${boot_canary##*/}" "$sentinel"
[[ $(readlink -f "$profile") == "$canary" ]]
[[ $(readlink -f "$current") == "$canary" ]]

printf '\nConfirm the boot canary and prove Nix recognizes both GC roots\n'
"${cli[@]}" apply "$boot_canary"
"${cli[@]}" confirm
runuser -u nobody -- "${cli[@]}" status | status_fields "$boot_canary" "$boot_canary" no
[[ -L $boot_edge ]]
[[ $(readlink -f "$profile-1-link") == "$canary" && $(readlink -f "$profile-2-link") == "$boot_canary" ]]
gc_roots=$(nix-store --gc --print-roots)
for target in "$canary" "$boot_canary"; do
    root=$roots/${target##*/}
    grep -Fx -e "$root -> $target" -e "\"$root\" -> $target" <<< "$gc_roots"
done
[[ $(sha256sum "${protected[@]}") == "$before" ]]
[[ $(systemctl show userborn.service -p InvocationID --value) == "$userborn_invocation" ]]
absent "$sentinel"
printf '\nSystem Manager rehearsal passed\n'
