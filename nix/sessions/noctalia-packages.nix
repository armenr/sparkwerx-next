{ callPackage, noctalia, noctalia-greeter }:
let
  sources = builtins.fromJSON (builtins.readFile ./sources.json);
  stable = selection: package:
    assert package.version == selection.version;
    assert package.src.outputHash == selection.narHash;
    package;

  # Import the Nix recipe from each immutable upstream tree. All three use
  # this repository's locked package set, without another nixpkgs evaluation.
  rolling = selection: args:
    let
      source = builtins.fetchTarball {
        name = "source";
        url = "https://codeload.github.com/${selection.repository}/tar.gz/${selection.revision}";
        sha256 = selection.narHash;
      };
      package = callPackage (source + "/nix/package.nix") args;
    in
    assert package.version == selection.version;
    package;

  shell = stable sources.shell noctalia;
in
{
  inherit shell;
  greeter = stable sources.greeter noctalia-greeter;
  files = rolling sources.files { buildRevision = sources.files.revision; };
  compositor = rolling sources.compositor { rev = sources.compositor.revision; };
  portal = rolling sources.portal { };
  pamHelper = callPackage ./packages/ubuntu-pam-helper.nix { inherit shell; };
}
