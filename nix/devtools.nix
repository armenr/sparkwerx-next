{
  actionlint,
  fetchurl,
  git,
  mkShellNoCC,
  nixfmt,
  python3,
  ruff,
  shellcheck,
  stdenvNoCC,
  versionCheckHook,
}:

let
  # Retire this dev-only override when locked Nixpkgs supplies the selected Ruff release.
  ruffVersion = "0.17.6";
  ruffTargets = {
    aarch64-darwin = {
      target = "aarch64-apple-darwin";
      hash = "sha256-cqiGJTByzRu2pZeKM6WnrdhI7jFaiw8VifFkoRwmMo0=";
    };
    aarch64-linux = {
      target = "aarch64-unknown-linux-musl";
      hash = "sha256-3Jb+7SDfeMlJgQbNJIPnEKTbiwCxOnWVSyo3vJ9h5lw=";
    };
    x86_64-linux = {
      target = "x86_64-unknown-linux-musl";
      hash = "sha256-PI1aQmRVjfixWHzjJAm2WAabah71v+TSeUMesdtioYM=";
    };
  };
  ruffTarget = ruffTargets.${stdenvNoCC.hostPlatform.system};
  ruffAsset = "ruff-${ruffTarget.target}.tar.gz";
  ruffPublisher = stdenvNoCC.mkDerivation {
    pname = "ruff";
    version = ruffVersion;
    src = fetchurl {
      url = "https://releases.astral.sh/github/ruff/releases/download/${ruffVersion}/${ruffAsset}";
      inherit (ruffTarget) hash;
    };

    dontBuild = true;
    dontFixup = true;
    installPhase = ''
      runHook preInstall
      install -Dm755 ruff "$out/bin/ruff"
      runHook postInstall
    '';

    nativeInstallCheckInputs = [ versionCheckHook ];
    doInstallCheck = true;
    meta = ruff.meta // {
      platforms = builtins.attrNames ruffTargets;
      changelog = "https://github.com/astral-sh/ruff/releases/tag/${ruffVersion}";
    };
  };
in
mkShellNoCC {
  name = "sparkwerx-dev";
  packages = [
    actionlint
    git
    nixfmt
    python3
    ruffPublisher
    shellcheck
  ];
}
