{ pkgs, mkUserEnvironment }:
let
  inherit (pkgs) lib;
  base = mkUserEnvironment { };
  legacy = mkUserEnvironment { desktop = "headless"; };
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
assert lib.sort builtins.lessThan (names legacy) == [ "devbox" "hm-session-vars.sh" "lazydocker" "ncdu" ];
assert base.manifest.desktop == "factory-gnome";
assert (map (p: p.name) base.manifest.assistants) == [ "codex" "claude-code" "chatgpt" "claude-desktop" ];
assert lib.all (name: builtins.elem base.tools.${name} (state base).home.packages)
  [ "codex" "claude-code" "chatgpt" "claude-desktop" ];
assert !builtins.elem "ghostty" (names base);
assert !(state base).systemd.user.enable && !(state base).xdg.enable && !(state base).xdg.portal.enable;
assert builtins.elem personal.tools.codex (state personal).home.packages && builtins.elem "jq" (names personal);
assert lib.all (p: builtins.elem "ghostty" (names p)) [ gnome kde hyprland portal ];
assert !(state hyprland).xdg.portal.enable && (state portal).xdg.portal.enable;
assert (state admin).programs.home-manager.enable && (state admin).programs.man.enable;
pkgs.runCommand "sparkwerx-user-environment-check" { } ''
  export HOME="$TMPDIR" DEVBOX_NO_TELEMETRY=1
  ${base.package}/bin/ncdu --version | grep -Fx 'ncdu ${base.tools.ncdu.version}'
  ${base.package}/bin/lazydocker --version | grep -Fx 'Version: ${base.tools.lazydocker.version}'
  test "$(${base.package}/bin/devbox version)" = "${base.tools.devbox.version}"
  ${personal.package}/bin/codex --version | grep -Fx 'codex-cli ${base.tools.codex.version}'
  test -x ${base.package}/bin/claude
  for desktop in ${base.tools.chatgpt} ${base.tools.claude-desktop}; do
    test -n "$(find "$desktop/share/applications" -name '*.desktop' -print -quit)"
  done
  for entry in chatgpt.desktop com.anthropic.Claude.desktop; do
    test -f "${base.homeConfiguration.activationPackage}/home-files/.local/share/applications/$entry"
  done
  test -x ${personal.package}/bin/jq
  touch "$out"
''
