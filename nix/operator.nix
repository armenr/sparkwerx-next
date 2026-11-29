{ lib, stdenvNoCC, python3, makeWrapper, curl, gnupg, gitMinimal, releaseSource }:

stdenvNoCC.mkDerivation {
  name = "sparkwerx";
  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../sparkwerx
      ../bootstrap/management.py
      ../flake.lock
      (lib.fileset.fileFilter (file: file.hasExt "py") ../lib)
      (lib.fileset.fileFilter (file: file.hasExt "py") ../sessions)
      (lib.fileset.fileFilter (file: file.hasExt "py") ../system)
      (lib.fileset.fileFilter (file: file.hasExt "py") ../firmware)
      (lib.fileset.fileFilter (file: file.hasExt "json") ../nix)
      (lib.fileset.fileFilter (file: file.hasExt "py") ./userland)
    ];
  };
  nativeBuildInputs = [ python3 makeWrapper ];
  dontBuild = true;

  installPhase = ''
    runHook preInstall
    mkdir -p "$out/bin" "$out/share/sparkwerx"
    cp -R sparkwerx flake.lock bootstrap firmware lib nix sessions system "$out/share/sparkwerx/"
    ln -s ${releaseSource} "$out/share/sparkwerx/release-source"
    patchShebangs "$out/share/sparkwerx/sparkwerx"
    ln -s "$out/share/sparkwerx/sparkwerx" "$out/bin/sparkwerx"
    wrapProgram "$out/bin/sparkwerx" --run \
      'if [ "$1" = audit ]; then export PATH="${lib.makeBinPath [ curl gnupg gitMinimal ]}:$PATH"; fi'
    runHook postInstall
  '';

  meta.mainProgram = "sparkwerx";
}
