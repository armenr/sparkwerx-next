{
  lib,
  pkgs,
  stdenv,
  hyprland,
  xdg-desktop-portal-hyprland,
  libgbm,
  libdrm,
  wayland,
  libglvnd,
  pkg-config,
  python3,
  desktop-file-utils,
  runCommand,
  runCommandCC,
  packages ? pkgs.callPackage ./noctalia-packages.nix { },
}:

assert stdenv.hostPlatform.system == "aarch64-linux";
assert hyprland.version == "0.57.2";
assert xdg-desktop-portal-hyprland.version == "1.5.0";
let
  inherit (packages)
    shell
    compositor
    files
    portal
    pamHelper
    ;
  greeterBundle = pkgs.callPackage ./greeter.nix { noctaliaGreeter = packages.greeter; };
  programs = [
    shell
    files
    compositor
    hyprland
  ];
  renderer =
    runCommandCC "sparkwerx-wayland-egl-check"
      {
        nativeBuildInputs = [ pkg-config ];
        buildInputs = [
          wayland
          libglvnd
        ];
      }
      ''
        mkdir -p "$out/bin"
        $CC -std=c11 -Wall -Wextra -Werror ${../../sessions/egl-check.c} \
          $(pkg-config --cflags --libs wayland-client egl glesv2) -o "$out/bin/sparkwerx-egl-check"
      '';
  manifest = pkgs.writeText "sparkwerx-local-session-tools.json" (
    builtins.toJSON {
      shell = "${shell}/bin/noctalia";
      files = "${files}/bin/luciole";
      umbriel = "${compositor}/bin/umbriel";
      startHyprland = "${hyprland}/bin/start-hyprland";
      hyprctl = "${hyprland}/bin/hyprctl";
      pamHelper = "${pamHelper}/bin/noctalia-pam-helper";
      "libgbm.so.1" = "${libgbm}/lib/libgbm.so.1";
      "libdrm.so.2" = "${libdrm}/lib/libdrm.so.2";
      "libwayland-server.so.0" = "${wayland}/lib/libwayland-server.so.0";
      binDirs = lib.makeBinPath programs;
      dataDirs = lib.makeSearchPath "share" programs;
      portals = {
        hyprland = "${xdg-desktop-portal-hyprland}/libexec/xdg-desktop-portal-hyprland";
        umbriel = "${portal}/libexec/xdg-desktop-portal-umbriel";
        luciole = "${files}/bin/luciole";
      };
    }
  );
in
runCommand "sparkwerx-local-sessions"
  {
    nativeBuildInputs = [
      python3
      desktop-file-utils
    ];
    passthru = { inherit packages renderer greeterBundle; };
  }
  ''
    share="$out/share"; code="$share/sparkwerx/sessions"; config="$share/sparkwerx"
    mkdir -p "$out/bin" "$out/libexec" "$code" "$share/wayland-sessions" \
      "$share/xdg-desktop-portal/portals" "$share/dbus-1/services"
    cp ${../../sessions/__init__.py} "$code/__init__.py"
    cp ${../../sessions/runtime.py} "$code/runtime.py"
    cp ${../../sessions/graphics.py} "$code/graphics.py"
    cp ${manifest} "$code/tools.json"
    ln -s ${greeterBundle} "$share/sparkwerx/greeter-bundle"
    ln -s ${renderer}/bin/sparkwerx-egl-check "$out/libexec/sparkwerx-egl-check"
    for tool in ${shell}/bin/noctalia ${files}/bin/luciole ${compositor}/bin/umbriel \
        ${pamHelper}/bin/noctalia-pam-helper ${hyprland}/bin/start-hyprland \
        ${portal}/libexec/xdg-desktop-portal-umbriel ${xdg-desktop-portal-hyprland}/libexec/xdg-desktop-portal-hyprland; do
      test -x "$tool"
    done
    make_entry() {
      cat >"$out/bin/$1" <<EOF
    #!${pkgs.runtimeShell}
    exec ${python3}/bin/python3 -I -B -c 'import sys; sys.path.insert(0, "$share/sparkwerx"); from sessions.runtime import entry; raise SystemExit(entry("$2"))' "\$@"
    EOF
      chmod 0555 "$out/bin/$1"
    }
    ${python3}/bin/python3 -I -B -c "import sys; sys.path.insert(0, '$share/sparkwerx'); from sessions import runtime; assert callable(runtime.entry)"
    make_entry sparkwerx-session-start start
    make_entry sparkwerx-session-verify verify
    # Start Ubuntu's terminal with the factory graphics loader. The compositor
    # and its native Nix clients use a private, generation-specific driver path.
    cat >"$out/bin/sparkwerx-terminal" <<EOF
    #!${pkgs.runtimeShell}
    unset LD_LIBRARY_PATH GBM_BACKEND GBM_BACKENDS_PATH __EGL_VENDOR_LIBRARY_FILENAMES \\
      __EGL_EXTERNAL_PLATFORM_CONFIG_FILENAMES VK_DRIVER_FILES
    exec /usr/bin/x-terminal-emulator "\$@"
    EOF
    chmod 0555 "$out/bin/sparkwerx-terminal"
    for kind in hyprland noctalia; do
      if [ "$kind" = hyprland ]; then title='Hyprland (SparkWerx)'; desktop=Hyprland; else title='Noctalia (Umbriel)'; desktop=Umbriel; fi
      bin="sparkwerx-session-$kind"
      make_entry "$bin" "$kind"
      cat >"$share/wayland-sessions/sparkwerx-$kind.desktop" <<EOF
    [Desktop Entry]
    Name=$title
    Exec=$out/bin/$bin
    TryExec=$out/bin/$bin
    Type=Application
    EOF
      # Validate the freedesktop fields before adding GDM's session-specific
      # DesktopNames key, which desktop-file-utils rejects on application files.
      desktop-file-validate "$share/wayland-sessions/sparkwerx-$kind.desktop"
      printf 'DesktopNames=%s;\n' "$desktop" >>"$share/wayland-sessions/sparkwerx-$kind.desktop"
    done
    for provider in hyprland umbriel luciole; do
      make_entry "sparkwerx-portal-$provider" "portal-$provider"
      case "$provider" in
        hyprland) descriptor=${xdg-desktop-portal-hyprland}/share/xdg-desktop-portal/portals/hyprland.portal ;;
        umbriel) descriptor=${portal}/share/xdg-desktop-portal/portals/umbriel.portal ;;
        luciole) descriptor=${files}/share/xdg-desktop-portal/portals/luciole.portal ;;
      esac
      cp "$descriptor" "$share/xdg-desktop-portal/portals/sparkwerx-$provider.portal"
      cat >"$share/dbus-1/services/org.freedesktop.impl.portal.desktop.$provider.service" <<EOF
    [D-BUS Service]
    Name=org.freedesktop.impl.portal.desktop.$provider
    Exec=$out/bin/sparkwerx-portal-$provider
    EOF
      if [ "$provider" != luciole ]; then
        cat >"$share/xdg-desktop-portal/$provider-portals.conf" <<EOF
    [preferred]
    default=sparkwerx-$provider;gtk;
    org.freedesktop.impl.portal.FileChooser=sparkwerx-luciole;gtk;
    EOF
      fi
    done
    substitute ${hyprland}/share/hypr/hyprland.lua "$config/hyprland.lua" \
      --replace-fail 'local terminal    = "kitty"' "local terminal    = \"$out/bin/sparkwerx-terminal\"" \
      --replace-fail 'local fileManager = "dolphin"' 'local fileManager = "${files}/bin/luciole"' \
      --replace-fail 'local menu        = "hyprlauncher"' 'local menu        = "${shell}/bin/noctalia msg panel-toggle launcher"'
    cat >>"$config/hyprland.lua" <<EOF
    hl.on("hyprland.start", function() hl.exec_cmd("$out/bin/sparkwerx-session-start") end)
    EOF
    substitute ${compositor}/share/umbriel/config.toml "$config/umbriel.toml" \
      --replace-fail '# autostart = ["noctalia", "kitty"]' "autostart = [\"$out/bin/sparkwerx-session-start\"]" \
      --replace-fail 'action = "spawn kitty"' "action = \"spawn $out/bin/sparkwerx-terminal\"" \
      --replace-fail $'\n[keybinds]\n' $'\n[keybinds]\n"Mod+E" = "spawn ${files}/bin/luciole"\n'
    export HOME="$TMPDIR/home" XDG_RUNTIME_DIR="$TMPDIR/runtime"
    mkdir -pm700 "$HOME" "$XDG_RUNTIME_DIR"
    ${hyprland}/bin/Hyprland --verify-config -c "$config/hyprland.lua" > parser.log 2>&1
    grep -F 'config ok' parser.log
    ${compositor}/bin/umbriel config validate -c "$config/umbriel.toml"
  ''
