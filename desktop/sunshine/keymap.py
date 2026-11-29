"""Take the VK-to-evdev translation from the release's MIT-licensed Linux backend."""
from pathlib import Path
import sys


def header(source):
    start = source.index("    template<typename Target, std::size_t Size>\n    std::optional<Target> mapped_keyboard_code(")
    end = source.index("\n    int mouse_button_to_linux(", start)
    mapping = source[start:end]
    if "int key_code_to_linux(KeyboardKeyCode key_code)" not in mapping:
        raise ValueError("review the new libvirtualhid key translation")
    return """// Extracted from libvirtualhid; see share/licenses/libvirtualhid-MIT.md.
#pragma once
#include <algorithm>
#include <array>
#include <cstdint>
#include <optional>
#include <utility>
#include <linux/input-event-codes.h>
namespace linux_keymap {
using KeyboardKeyCode = std::uint16_t;
""" + mapping + "\n}\n"


if __name__ == "__main__":
    print(header(Path(sys.argv[1]).read_text()), end="")
