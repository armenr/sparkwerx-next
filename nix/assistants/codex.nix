{
  codex,
  fetchFromGitHub,
  fetchurl,
  stdenv,
}:
let
  release = builtins.fromJSON (builtins.readFile ./codex-release.json);
  v8 = release.rustyV8;
  v8Url = "https://github.com/openai/codex/releases/download/rusty-v8-v${v8.version}";
  v8Profile = "ptrcomp_sandbox_release_${v8.target}";
  codexWithV8 = codex.override {
    librusty_v8 = fetchurl {
      url = "${v8Url}/librusty_v8_${v8Profile}.a.gz";
      sha256 = v8.archiveSha256;
    };
    librusty_v8_src_binding = fetchurl {
      url = "${v8Url}/src_binding_${v8Profile}.rs";
      sha256 = v8.bindingSha256;
    };
  };
in
assert stdenv.hostPlatform.rust.rustcTarget == v8.target;
# Keep the locked Rust toolchain, helper binaries, store layout and patches.
codexWithV8.overrideAttrs {
  inherit (release) version cargoHash;
  buildCommit = release.revision;
  src = fetchFromGitHub {
    owner = "openai";
    repo = "codex";
    rev = release.revision;
    hash = release.sourceHash;
  };
}
