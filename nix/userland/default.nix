{ nixpkgs, home-manager }:
{
  username ? "example",
  homeDirectory ? "/home/${username}",
  desktop ? "headless",
  codex ? false,
  portal ? false,
  admin ? false,
  modules ? [ ],
  overlays ? [ ],
  stateVersion ? "26.05",
}:
let
  system = "aarch64-linux";
  pkgs = import nixpkgs {
    inherit system overlays;
    config.allowUnfreePredicate = p: nixpkgs.lib.getName p == "lmstudio";
  };
  homeConfiguration = home-manager.lib.homeManagerConfiguration {
    inherit pkgs;
    modules = [
      ./module.nix
      {
        home = { inherit username homeDirectory stateVersion; };
        sparkwerx.userland = { enable = true; inherit desktop codex portal admin; };
      }
    ] ++ modules;
  };
  inherit (homeConfiguration) config;
in {
  inherit homeConfiguration;
  package = config.home.path;
  tools = import ./tools { inherit pkgs; };
  manifest = {
    schemaVersion = 1;
    inherit system;
    inherit (config.sparkwerx.userland) desktop codex portal admin;
    packages = map (p: {
      name = nixpkgs.lib.getName p;
      version = nixpkgs.lib.getVersion p;
    }) (nixpkgs.lib.unique config.home.packages);
  };
}
