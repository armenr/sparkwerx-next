{ pkgs }:
let
  inherit (pkgs) lib;
  sources = builtins.fromJSON (builtins.readFile ./releases.json);
  # These ARM64 bundles use the vendor's binaries. Keep signatures and the
  # factory glibc interpreter intact, including Deno's embedded LMS payload.
  bundle = name: license: phases:
    let source = sources.${name}; in
    pkgs.stdenvNoCC.mkDerivation ({
      pname = name;
      inherit (source) version;
      src = pkgs.fetchurl { inherit (source) url hash; };
      nativeBuildInputs = [ pkgs.makeWrapper ];
      dontFixup = true;
      meta = {
        inherit license;
        homepage = source.release;
        platforms = [ "aarch64-linux" ];
        sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
      };
    } // phases);
in {
  inherit (pkgs) ncdu lazydocker ghostty hyprland chromium;

  devbox = bundle "devbox" lib.licenses.asl20 {
    sourceRoot = ".";
    installPhase = ''
      install -Dm755 devbox "$out/bin/devbox"
      export HOME="$TMPDIR" DEVBOX_NO_TELEMETRY=1
      test "$("$out/bin/devbox" version)" = "$version"
    '';
  };

  codex = bundle "codex" lib.licenses.asl20 {
    dontUnpack = true;
    installPhase = ''
      mkdir -p "$out"
      tar xzf "$src" -C "$out"
      test -x "$out/bin/codex-code-mode-host"
      test -x "$out/codex-path/rg"
      test -x "$out/codex-resources/bwrap"
      test "$(HOME="$TMPDIR" "$out/bin/codex" --version)" = "codex-cli $version"
    '';
  };

  zed-editor = bundle "zed" lib.licenses.gpl3Only {
    sourceRoot = "zed.app";
    installPhase = ''
      mkdir -p "$out"
      cp -r . "$out/"
      test -x "$out/libexec/zed-editor"
      wrapProgram "$out/bin/zed" --set ZED_UPDATE_EXPLANATION "Managed by SparkWerx"
    '';
  };

  lmstudio = pkgs.callPackage ./lmstudio.nix { source = sources.lmstudio; };
}
