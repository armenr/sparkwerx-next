{ lib, stdenvNoCC, python3, releaseSource }:

stdenvNoCC.mkDerivation {
  name = "sparkwerx";
  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../sparkwerx
      ../bootstrap/management.py
      ./tailscale-release.json
      (lib.fileset.fileFilter (file: file.hasExt "py") ../lib)
      ./release.json
      (lib.fileset.fileFilter (file: file.hasExt "py" || file.hasExt "json") ./userland)
    ];
  };
  nativeBuildInputs = [ python3 ];
  dontBuild = true;

  installPhase = ''
    runHook preInstall
    mkdir -p "$out/bin" "$out/share/sparkwerx"
    cp -R sparkwerx bootstrap lib nix "$out/share/sparkwerx/"
    ln -s ${releaseSource} "$out/share/sparkwerx/release-source"
    patchShebangs "$out/share/sparkwerx/sparkwerx"
    ln -s "$out/share/sparkwerx/sparkwerx" "$out/bin/sparkwerx"
    runHook postInstall
  '';

  meta.mainProgram = "sparkwerx";
}
