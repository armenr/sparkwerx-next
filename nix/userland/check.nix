{ pkgs, mkUserEnvironment }:
let
  inherit (pkgs) lib;
  base = mkUserEnvironment { };
  devboxPin = (builtins.fromJSON (builtins.readFile ./tools/releases.json)).devbox;
  personal = mkUserEnvironment {
    modules = [ { home.packages = [ pkgs.jq ]; } ];
  };
  admin = mkUserEnvironment { admin = true; };
  names = profile: map (p: p.name) profile.manifest.packages;
  state = profile: profile.homeConfiguration.config;
in
assert !(builtins.functionArgs mkUserEnvironment ? desktop);
assert !(builtins.functionArgs mkUserEnvironment ? portal);
assert base.manifest.desktop == "factory-gnome";
assert (map (p: p.name) base.manifest.assistants) == [ "codex" "claude-code" "chatgpt" "claude-desktop" ];
assert lib.all (name: builtins.elem base.tools.${name} (state base).home.packages)
  [ "codex" "claude-code" "chatgpt" "claude-desktop" ];
assert !(state base).wayland.windowManager.hyprland.enable;
assert !(state base).xdg.mimeApps.enable && !(state base).xdg.userDirs.enable;
assert !(state base).systemd.user.enable && !(state base).xdg.enable && !(state base).xdg.portal.enable;
assert builtins.elem personal.tools.codex (state personal).home.packages && builtins.elem "jq" (names personal);
assert (state admin).programs.home-manager.enable && (state admin).programs.man.enable;
pkgs.runCommand "sparkwerx-user-environment-check" { } ''
  export HOME="$TMPDIR" DEVBOX_NO_TELEMETRY=1
  ${base.package}/bin/ncdu --version | grep -Fx 'ncdu ${base.tools.ncdu.version}'
  ${base.package}/bin/lazydocker --version | grep -Fx 'Version: ${base.tools.lazydocker.version}'
  test "$(${base.package}/bin/devbox version)" = "${base.tools.devbox.version}"
  ${base.package}/bin/devbox version --verbose | grep -E '^Commit: +${devboxPin.revision}$'
  ${personal.package}/bin/codex --version | grep -Fx 'codex-cli ${base.tools.codex.version}'
  test -x ${base.package}/bin/claude
  for desktop in ${base.tools.chatgpt} ${base.tools.claude-desktop}; do
    test -n "$(find "$desktop/share/applications" -name '*.desktop' -print -quit)"
  done
  generation=${base.homeConfiguration.activationPackage}
  for entry in chatgpt.desktop com.anthropic.Claude.desktop; do
    test -f "$generation/home-files/.local/share/applications/$entry"
  done
  cache="$generation/assistant-mimeinfo.cache"
  grep -Fx 'x-scheme-handler/codex=chatgpt.desktop;' "$cache"
  grep -Fx 'x-scheme-handler/claude=com.anthropic.Claude.desktop;' "$cache"
  if grep -Eq '^x-scheme-handler/https?=' "$cache"; then
    echo 'The assistant registration must preserve the session browser.' >&2
    exit 1
  fi
  test -x ${personal.package}/bin/jq
  touch "$out"
''
