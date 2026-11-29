{ pkgs, sunshine, hyprland }:
assert sunshine.privateWaylandInput or false;
let
  canvas = pkgs.runCommandCC "sparkwerx-stream-canvas" {
    nativeBuildInputs = [ pkgs.pkg-config pkgs.wayland-scanner ];
    buildInputs = [ pkgs.wayland ];
  } ''
    protocol=${pkgs.wayland-protocols}/share/wayland-protocols/stable/xdg-shell/xdg-shell.xml
    wayland-scanner client-header "$protocol" xdg-shell-client-protocol.h
    wayland-scanner private-code "$protocol" xdg-shell-protocol.c
    mkdir -p "$out/bin"
    $CC -std=c11 -Wall -Wextra -Werror -I. ${./canvas.c} xdg-shell-protocol.c \
        $(pkg-config --cflags --libs wayland-client) -o "$out/bin/canvas"
    "$out/bin/canvas" --timing-self-test
  '';
  tools = pkgs.writeText "stream-tools.json" (builtins.toJSON {
    Hyprland = "${hyprland}/bin/Hyprland";
    hyprctl = "${hyprland}/bin/hyprctl";
    seatd = "${pkgs.lib.getBin pkgs.seatd}/bin/seatd";
    "libgbm.so.1" = "${pkgs.libgbm}/lib/libgbm.so.1";
    "libdrm.so.2" = "${pkgs.libdrm}/lib/libdrm.so.2";
    sunshine = "${sunshine}/bin/sunshine";
    sunshineVersion = sunshine.version;
    canvas = "${canvas}/bin/canvas";
    nft = "${pkgs.nftables}/bin/nft";
    nixStore = "${pkgs.nix}/bin/nix-store";
  });
in
pkgs.runCommand "sparkwerx-stream" {
  meta.mainProgram = "sparkwerx-stream";
  passthru.tests.network = pkgs.testers.runNixOSTest {
    name = "sparkwerx-stream-network";
    nodes.machine = {
      environment.systemPackages = [ pkgs.python3 pkgs.nftables pkgs.iproute2 pkgs.util-linux ];
    };
    testScript = ''
      machine.start()
      machine.wait_for_unit("multi-user.target")
      machine.succeed("unshare --net -- ${pkgs.python3}/bin/python3 -B ${../../tests/test_desktop_stream_netns.py} ${./firewall.py}")
    '';
  };
} ''
  desktop="$out/share/sparkwerx/desktop"
  mkdir -p "$desktop/session" "$out/bin"
  ${pkgs.lib.concatMapStringsSep "\n" (src:
    ''cp ${src} "$desktop/${builtins.baseNameOf src}"'') [
    ../lock.py ../mode.py ../kms.py ../kms_host.py ../kms_grub.py
  ]}
  ${pkgs.lib.concatMapStringsSep "\n" (src:
    ''cp ${src} "$desktop/session/${builtins.baseNameOf src}"'') [
    ./controller.py ./display.py ./firewall.py ./hardware.py ./report.py ./worker.py
  ]}
  cp ${tools} "$desktop/session/tools.json"
  cat >"$out/bin/sparkwerx-stream" <<EOF
  #!${pkgs.runtimeShell}
  exec ${pkgs.python3}/bin/python3 -I -B -c 'import sys; sys.path.insert(0, "$out/share/sparkwerx"); from desktop.session.controller import entry; entry()' "\$@"
  EOF
  chmod 0555 "$out/bin/sparkwerx-stream"
  "$out/bin/sparkwerx-stream" --help >/dev/null
  export XDG_RUNTIME_DIR="$TMPDIR/runtime"
  mkdir -m 700 "$XDG_RUNTIME_DIR"
  ${pkgs.python3}/bin/python3 -I -B - "$out/share/sparkwerx" "$TMPDIR" <<'PYCONFIG'
  import sys
  from pathlib import Path
  sys.path.insert(0, sys.argv[1])
  from desktop.session.display import PRESETS, render_config, configuration
  for name, preset in PRESETS.items():
      (Path(sys.argv[2]) / (name + ".lua")).write_text(render_config(preset))
  fixture = Path(sys.argv[2])
  options = configuration(fixture, "100.64.0.1", "/dev/dri/renderD129")
  (fixture / "sunshine.conf").write_text("".join(f"{key} = {value}\n" for key, value in options.items()))
  PYCONFIG
  # This unknown command exits after config and logging initialization, before devices or listeners.
  result=0
  XDG_CONFIG_HOME="$TMPDIR/config" ${sunshine}/bin/sunshine "$TMPDIR/sunshine.conf" \
    --sparkwerx-check-config > sunshine-check.log 2>&1 || result=$?
  test "$result" -eq 7
  grep -F 'Unknown command: sparkwerx-check-config' sunshine-check.log
  if grep -Fi 'Unrecognized configurable option' sunshine-check.log; then exit 1; fi
  for config in "$TMPDIR"/*.lua; do
    ${hyprland}/bin/Hyprland --verify-config -c "$config" > verify.log 2>&1 || { cat verify.log; exit 1; }
    grep -F 'config ok' verify.log
  done
''
