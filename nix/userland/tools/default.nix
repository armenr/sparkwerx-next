{ pkgs }:
let
  source = (builtins.fromJSON (builtins.readFile ./releases.json)).devbox;
in {
  inherit (pkgs) ncdu lazydocker;
  devbox = pkgs.stdenvNoCC.mkDerivation {
    pname = "devbox";
    inherit (source) version;
    src = pkgs.fetchurl { inherit (source) url hash; };
    sourceRoot = ".";
    dontFixup = true;
    installPhase = ''
      install -Dm755 devbox "$out/bin/devbox"
      export HOME="$TMPDIR" DEVBOX_NO_TELEMETRY=1
      test "$("$out/bin/devbox" version)" = "$version"
    '';
    meta = {
      license = pkgs.lib.licenses.asl20;
      homepage = source.release;
      platforms = [ "aarch64-linux" ];
      sourceProvenance = [ pkgs.lib.sourceTypes.binaryNativeCode ];
    };
  };
}
