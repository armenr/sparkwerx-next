{ lib, libnotify, python3, runCommand, callPackage, operator ? callPackage ../operator.nix { } }:
runCommand "sparkwerx-firmware" {
  source = lib.fileset.toSource {
    root = ../..;
    fileset = lib.fileset.fileFilter (file: file.hasExt "py") ../../firmware;
  };
  meta.mainProgram = "sparkwerx-firmware";
} ''
  mkdir -p "$out/bin" "$out/libexec/sparkwerx" "$out/lib/systemd/system" "$out/share/xdg/autostart"
  cp -r "$source/firmware" "$out/libexec/sparkwerx/"
  chmod u+w "$out/libexec/sparkwerx/firmware"
  cat > "$out/libexec/sparkwerx/firmware/package_paths.py" <<PY
PACKAGE = "$out"
QUALIFIER = "${operator}/bin/sparkwerx"
NOTIFY_SEND = "${libnotify}/bin/notify-send"
PY
  cat > "$out/bin/sparkwerx-firmware" <<PY
#!${python3}/bin/python3 -I
import runpy
import sys
sys.path[:0] = ["$out/libexec/sparkwerx", "${operator}/share/sparkwerx"]
runpy.run_module("firmware.cli", run_name="__main__")
PY
  chmod +x "$out/bin/sparkwerx-firmware"
  substitute ${./sparkwerx-firmware.service} "$out/lib/systemd/system/sparkwerx-firmware.service" \
    --replace-fail '@out@' "$out"
  cp ${./sparkwerx-firmware-check.timer} "$out/lib/systemd/system/sparkwerx-firmware-check.timer"
  cp ${./sparkwerx-firmware-auto.timer} "$out/lib/systemd/system/sparkwerx-firmware-auto.timer"
  substitute ${./sparkwerx-firmware.desktop} "$out/share/xdg/autostart/sparkwerx-firmware.desktop" \
    --replace-fail '@out@' "$out"
''
