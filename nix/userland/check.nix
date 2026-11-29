{ pkgs, mkUserEnvironment }:
let
  inherit (pkgs) lib;
  base = mkUserEnvironment { };
  personal = mkUserEnvironment {
    codex = true;
    modules = [ { home.packages = [ pkgs.jq ]; } ];
  };
  gnome = mkUserEnvironment { desktop = "gnome"; };
  kde = mkUserEnvironment { desktop = "kde"; };
  hyprland = mkUserEnvironment { desktop = "hyprland"; };
  portal = mkUserEnvironment { desktop = "hyprland"; portal = true; };
  admin = mkUserEnvironment { admin = true; };
  names = profile: map (p: p.name) profile.manifest.packages;
  state = profile: profile.homeConfiguration.config;
in
assert lib.sort builtins.lessThan (names base) == [ "devbox" "hm-session-vars.sh" "lazydocker" "ncdu" ];
assert !(state base).systemd.user.enable && !(state base).xdg.enable && !(state base).xdg.portal.enable;
assert builtins.elem "codex" (names personal) && builtins.elem "jq" (names personal);
assert lib.all (p: builtins.elem "ghostty" (names p)) [ gnome kde hyprland portal ];
assert !(state hyprland).xdg.portal.enable && (state portal).xdg.portal.enable;
assert (state admin).programs.home-manager.enable && (state admin).programs.man.enable;
pkgs.runCommand "sparkwerx-user-environment-check" { } ''
  export HOME="$TMPDIR" DEVBOX_NO_TELEMETRY=1
  ${base.package}/bin/ncdu --version | grep -Fx 'ncdu ${base.tools.ncdu.version}'
  ${base.package}/bin/lazydocker --version | grep -Fx 'Version: ${base.tools.lazydocker.version}'
  test "$(${base.package}/bin/devbox version)" = "${base.tools.devbox.version}"
  ${personal.package}/bin/codex --version | grep -Fx 'codex-cli ${base.tools.codex.version}'
  test -x ${personal.package}/bin/jq
  touch "$out"
''
