{ lib, claude-code }:
let
  manifest = lib.importJSON ./claude-code.json;
  selected = claude-code.override { inherit manifest; };
in
selected.overrideAttrs (previous: {
  # Keep upgrades on the same Nix generation lifecycle as initial installation.
  installPhase = assert lib.hasInfix "--set DISABLE_AUTOUPDATER 1" previous.installPhase;
    lib.replaceString "--set DISABLE_AUTOUPDATER 1" "--set DISABLE_UPDATES 1" previous.installPhase;
})
