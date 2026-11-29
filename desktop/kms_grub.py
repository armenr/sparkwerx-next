"""Parse supported Ubuntu GRUB layouts and emit the persistent fallback."""

import os
import re
import subprocess
import sys
from pathlib import Path

TRIAL_ENTRY = "sparkwerx-kms-trial"
TICKET = "sparkwerx_kms_ticket"
FALLBACK = "sparkwerx-factory-kms-off"
ON = "nvidia_drm.modeset=1"
OFF = "nvidia_drm.modeset=0"
GENERATOR = "/etc/grub.d/10_linux"
HOOK = "/etc/grub.d/42_sparkwerx_kms"
DEFAULTS = "/etc/default/grub.d/zz-sparkwerx-kms.cfg"

CUSTOM_HOOK = """if [ -f  ${config_directory}/custom.cfg ]; then
  source ${config_directory}/custom.cfg
elif [ -z "${config_directory}" -a -f  $prefix/custom.cfg ]; then
  source $prefix/custom.cfg
fi"""
ONE_SHOT = """if [ "${next_entry}" ] ; then
  set default="${next_entry}"
  set next_entry=
  save_env next_entry
  set boot_once=true
else
  set default="0"
fi"""
SECTION = re.compile(
    r"^### BEGIN (/etc/grub.d/[^\n]+) ###\n(.*?)^### END \1 ###[ \t]*\n",
    re.M | re.S,
)
LINUX = re.compile(r"^[ \t]*linux(?:efi)?[ \t]+(.+)$", re.M)
INITRD = re.compile(r"^[ \t]*initrd(?:efi)?[ \t]+(.+)$", re.M)
RELEASE = r"[A-Za-z0-9_.+-]+"
MAX_BOOT_TEXT = 2 * 1024 * 1024
DEFAULTS_BYTES = b"""# Managed by Sparkwerx. Ubuntu reads these files in filename order.
GRUB_CMDLINE_LINUX_DEFAULT="${GRUB_CMDLINE_LINUX_DEFAULT} nvidia_drm.modeset=1"
GRUB_TIMEOUT_STYLE=menu
GRUB_TIMEOUT=5
GRUB_RECORDFAIL_TIMEOUT=30
"""


class KMSError(ValueError):
    """An operator diagnostic that can be printed without private boot data."""


def require(condition, message):
    if not condition:
        raise KMSError(message)


def command(args, *, env=None, data=None, timeout=30):
    result = subprocess.run(
        args, input=data, env=env, capture_output=True, timeout=timeout, check=False
    )
    name = Path(args[0]).name
    require(result.returncode == 0, f"{name} failed. Boot output is private.")
    require(
        len(result.stdout) <= MAX_BOOT_TEXT,
        f"{name} output exceeds the inspection limit",
    )
    return result.stdout.decode("utf-8")


def safe_words(arguments):
    require(
        not re.search(r"""['";|&\\#()]""", arguments),
        "compound or quoted Linux boot arguments need review",
    )
    return arguments.split()


def kms_arguments(words):
    return [word for word in words if word.startswith(("nvidia_drm.", "nvidia-drm."))]


def check_arguments(words, expected=()):
    require(
        kms_arguments(words) == list(expected)
        and not any(
            word in ("--", "nomodeset", "recovery")
            or word.startswith(("init=", "rdinit=", "systemd.unit="))
            for word in words
        ),
        "conflicting Linux boot arguments need review",
    )


def first_entry(text, release=None, *, kms=()):
    entry = re.search(r"^menuentry [^\n]+ \{\n", text, re.M)
    require(entry is not None, "no supported top-level Ubuntu entry")
    require(
        not re.search(r"^\s*(?:submenu|menuentry)\s", text[: entry.start()], re.M),
        "an unexpected menu precedes the Ubuntu entry",
    )
    end = re.search(r"^[ \t]*\}[ \t]*$", text[entry.end() :], re.M)
    require(end is not None, "incomplete Ubuntu entry")
    body = text[entry.end() : entry.end() + end.start()]
    without_variables = re.sub(r"\$\{[A-Za-z_][A-Za-z_0-9]*\}", "", body)
    require(
        not re.search(
            r"[{}]|^\s*(?:source|configfile|savedefault|initrdfail|save_env)\b",
            without_variables,
            re.M,
        ),
        "unsupported command or nested block in the Ubuntu entry",
    )
    linux = list(LINUX.finditer(body))
    initrd = list(INITRD.finditer(body))
    require(
        len(linux) == len(initrd) == 1 and linux[0].start() < initrd[0].start(),
        "expected one kernel followed by one initramfs in the Ubuntu entry",
    )
    words = safe_words(linux[0][1])
    require(words, "Ubuntu boot entry has no kernel path")
    kernel = re.fullmatch(rf"(?:/boot)?/vmlinuz-({RELEASE})", words[0])
    require(kernel is not None, "unsupported Ubuntu kernel path")
    require(
        release is None or kernel[1] == release,
        "first kernel differs from the running kernel",
    )
    require(
        re.fullmatch(
            r"(?:/boot)?/initrd.img-" + re.escape(kernel[1]), initrd[0][1].strip()
        )
        is not None,
        "first entry does not use the matching Ubuntu initramfs",
    )
    check_arguments(words[1:], kms)
    return body, linux[0]


def trial_entry(config, release, nonce):
    require(re.fullmatch(r"[0-9a-f]{32}", nonce), "invalid one-boot marker")
    require(config.count(CUSTOM_HOOK) == 1, "expected one factory custom.cfg hook")
    require(
        TRIAL_ENTRY not in config and TICKET not in config,
        "trial identifiers already in GRUB",
    )
    body, linux = first_entry(config, release)
    # Reset before reading the disk back. A stale RAM value cannot pass.
    gate = f"""  set sparkwerx_kms_arg=
  if [ "${{{TICKET}}}" = "{nonce}" ]; then
    set {TICKET}=consumed-{nonce}
    if save_env {TICKET}; then
      set {TICKET}=unverified
      if load_env {TICKET}; then
        if [ "${{{TICKET}}}" = "consumed-{nonce}" ]; then
          set sparkwerx_kms_arg={ON}
        fi
      fi
    fi
  fi
"""
    body = body[: linux.end()] + " $sparkwerx_kms_arg" + body[linux.end() :]
    return (
        "# Private boot arguments copied from this host.\n"
        f"menuentry 'Sparkwerx KMS trial (one boot)' --id {TRIAL_ENTRY} {{\n"
        + gate
        + body
        + "}\n"
    ).encode()


def without_argument(line, argument):
    return re.sub(r"[ \t]" + re.escape(argument) + r"(?=[ \t]|$)", "", line, count=1)


def fallback_entry(linux_config):
    body, linux = first_entry(linux_config, kms=(ON,))
    replacement = without_argument(linux[0], ON) + " " + OFF
    body = body[: linux.start()] + replacement + body[linux.end() :]
    return (
        f"menuentry 'Sparkwerx: factory settings (NVIDIA KMS off)' --id {FALLBACK} {{\n"
        + body
        + "}\n"
    )


def sections(config):
    matches = list(SECTION.finditer(config))
    parts = {match[1]: match[2] for match in matches}
    require(
        len(matches) == len(parts)
        and len(matches) == len(re.findall(r"^### BEGIN /etc/grub.d/", config, re.M))
        and {"/etc/grub.d/00_header", GENERATOR} <= parts.keys(),
        "unsupported generated GRUB section markers",
    )
    return parts


def check_menu(config, header):
    live = "\n".join(
        line for line in config.splitlines() if not line.lstrip().startswith("#")
    )
    settings = re.findall(r"\bset[ \t]+timeout(?:_style)?[ \t]*=[^\n]*", live)
    timeouts = [value for value in settings if value.startswith("set timeout=")]
    styles = [value for value in settings if value.startswith("set timeout_style=")]
    require(
        styles and all(value.rstrip() == "set timeout_style=menu" for value in styles),
        "factory fallback menu is hidden or uses an unsupported timeout style",
    )
    require(
        len(settings) == len(timeouts) + len(styles)
        and timeouts
        and all(
            re.fullmatch(r"set timeout=(?:[5-9]|[12][0-9]|30)[ \t]*", value)
            for value in timeouts
        ),
        "factory fallback menu has an invalid timeout",
    )
    require(
        re.search(
            r'^\s*if \[ "\$\{recordfail\}" = 1 \] ; then[ \t]*\n'
            r"[ \t]*set timeout=30[ \t]*\n[ \t]*else\b[\s\S]*?^\s*set timeout=5[ \t]*$",
            header,
            re.M,
        ),
        "factory fallback needs the 30-second failed-boot and 5-second normal menu",
    )


def check_enabled(config):
    parts = sections(config)
    require(HOOK in parts, "persistent fallback section is missing")
    require(
        parts[HOOK].strip() == fallback_entry(parts[GENERATOR]).strip()
        and config.count("--id " + FALLBACK) == 1,
        "persistent fallback is stale, changed, or duplicated",
    )
    header = parts["/etc/grub.d/00_header"]
    check_menu(config, header)
    require(
        header.count(ONE_SHOT) == 1
        and len(re.findall(r"^\s*set default=", header, re.M)) == 2,
        "default boot policy changed",
    )
    for line in LINUX.finditer(parts[GENERATOR]):
        words = safe_words(line[1])
        require(
            kms_arguments(words) == ([] if is_recovery(words) else [ON]),
            "unexpected KMS policy on a Linux entry",
        )
    return parts


def is_recovery(words):
    return "recovery" in words or "nomodeset" in words


def check_linux_change(factory, enabled):
    before, after = list(LINUX.finditer(factory)), list(LINUX.finditer(enabled))
    require(
        len(before) == len(after) and before,
        "Ubuntu generator changed the Linux entry count",
    )
    result = []
    cursor = 0
    for old, new in zip(before, after):
        words = safe_words(old[1])
        require(not kms_arguments(words), "factory Linux entry has a KMS override")
        restored = new[0] if is_recovery(words) else without_argument(new[0], ON)
        require(
            safe_words(restored) == safe_words(old[0]),
            "unrelated Linux boot arguments changed",
        )
        result.extend((enabled[cursor : new.start()], old[0]))
        cursor = new.end()
    result.append(enabled[cursor:])
    require(
        "".join(result) == factory, "unrelated Ubuntu Linux generator output changed"
    )


def menu_only(text):
    def is_setting(line):
        return re.match(r"[ \t]*set timeout(?:_style)?=", line.lstrip()) is not None

    text = re.sub(
        r"(?m)^([ \t]*)elif sleep(?: --verbose)? --interruptible [0-9]+ ; then$",
        r"\1else",
        text,
    )
    return [
        line
        for line in text.splitlines()
        if not is_setting(line) and not line.lstrip().startswith("#")
    ]


def verify_change(factory, enabled):
    before, after = sections(factory), check_enabled(enabled)
    require(HOOK not in before, "factory output already has a Sparkwerx fallback")
    require(
        list(before) == [name for name in after if name != HOOK]
        and list(after) == sorted(after),
        "GRUB generator sections changed order",
    )
    require(
        SECTION.sub("", factory).split() == SECTION.sub("", enabled).split(),
        "content outside GRUB generator sections changed",
    )
    for name, original in before.items():
        if name == "/etc/grub.d/00_header":
            require(
                menu_only(original) == menu_only(after[name]),
                "GRUB header logic changed",
            )
        elif name == GENERATOR:
            check_linux_change(original, after[name])
        else:
            require(after[name] == original, "unrelated GRUB generator output changed")


def emit_fallback():
    # grub-mkconfig supplies the current arguments and invokes us in generator
    # order. Rerun 10_linux to follow the kernel and initramfs on future updates.
    args = safe_words(
        os.environ.get("GRUB_CMDLINE_LINUX", "")
        + " "
        + os.environ.get("GRUB_CMDLINE_LINUX_DEFAULT", "")
    )
    check_arguments(args, (ON,))
    require(
        tuple(
            os.environ.get(name)
            for name in (
                "GRUB_TIMEOUT_STYLE",
                "GRUB_TIMEOUT",
                "GRUB_RECORDFAIL_TIMEOUT",
            )
        )
        == ("menu", "5", "30"),
        "persistent fallback menu settings were overridden",
    )
    print(fallback_entry(command([GENERATOR], timeout=180)), end="")


if __name__ == "__main__":
    try:
        emit_fallback()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        diagnostic = str(exc) if isinstance(exc, KMSError) else type(exc).__name__
        print(f"Sparkwerx KMS fallback failed. {diagnostic}", file=sys.stderr)
        raise SystemExit(1) from None
