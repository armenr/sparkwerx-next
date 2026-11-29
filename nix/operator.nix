{ lib, stdenvNoCC, python3 }:

stdenvNoCC.mkDerivation {
  name = "sparkwerx";
  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../sparkwerx
      (lib.fileset.fileFilter (file: file.hasExt "py") ../lib)
      ./release.json
    ];
  };
  nativeBuildInputs = [ python3 ];
  dontBuild = true;

  installPhase = ''
    runHook preInstall
    mkdir -p "$out/bin" "$out/share/sparkwerx"
    cp -R sparkwerx lib nix "$out/share/sparkwerx/"
    patchShebangs "$out/share/sparkwerx/sparkwerx"
    ln -s "$out/share/sparkwerx/sparkwerx" "$out/bin/sparkwerx"
    runHook postInstall
  '';

  meta.mainProgram = "sparkwerx";
}
