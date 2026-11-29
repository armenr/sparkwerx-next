{ lib, stdenvNoCC, stdenv, appimageTools, fetchurl, makeWrapper, source }:
let
  contents = appimageTools.extract {
    pname = "lmstudio";
    inherit (source) version;
    src = fetchurl { inherit (source) url hash; };
  };
in stdenvNoCC.mkDerivation {
  pname = "lmstudio";
  inherit (source) version;
  dontUnpack = true;
  nativeBuildInputs = [ makeWrapper ];
  installPhase = ''
    mkdir -p "$out/bin" "$out/share/icons"
    cp -r ${contents}/usr/share/icons/hicolor "$out/share/icons/"
    install -Dm444 ${contents}/ai.elementlabs.lmstudio.desktop \
      "$out/share/applications/ai.elementlabs.lmstudio.desktop"
    substituteInPlace "$out/share/applications/ai.elementlabs.lmstudio.desktop" \
      --replace-fail 'Exec=AppRun %U' 'Exec=lm-studio %U'

    # Start Electron directly. DGX Ubuntu must provide an operable Chromium
    # sandbox for the graphical UI. Keep the bundled CLI's appended data.
    test -x ${contents}/lm-studio
    makeWrapper ${contents}/lm-studio "$out/bin/lm-studio" --set APPDIR ${contents}
    test -x ${contents}/resources/app/.webpack/lms
    makeWrapper ${contents}/resources/app/.webpack/lms "$out/bin/lms" \
      --prefix LD_LIBRARY_PATH : "${lib.makeLibraryPath [ stdenv.cc.cc.lib ]}"
  '';
  dontPatchELF = true;
  dontStrip = true;
  meta = {
    license = lib.licenses.unfree;
    homepage = "https://lmstudio.ai/";
    mainProgram = "lm-studio";
    platforms = [ "aarch64-linux" ];
    sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
  };
}
