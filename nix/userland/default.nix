{ nixpkgs, home-manager, assistantPackages ? { } }:
{
  username ? "example",
  homeDirectory ? "/home/${username}",
  desktop ? "factory-gnome",
  codex ? desktop == "factory-gnome",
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
    config.allowUnfreePredicate = p: builtins.elem (nixpkgs.lib.getName p) [ "lmstudio" "claude-code" ];
  };
  homeConfiguration = home-manager.lib.homeManagerConfiguration {
    inherit pkgs;
    modules = [
      ./module.nix
      {
        home = { inherit username homeDirectory stateVersion; };
        sparkwerx.userland = {
          enable = true;
          inherit desktop codex portal admin assistantPackages;
        };
      }
    ] ++ modules;
  };
  inherit (homeConfiguration) config;
in {
  inherit homeConfiguration;
  package = config.home.path;
  tools = (import ./tools { inherit pkgs; }) // assistantPackages;
  manifest = {
    schemaVersion = 1;
    inherit system;
    inherit (config.sparkwerx.userland) desktop codex portal admin;
    assistants = map (name: {
      inherit name;
      version = nixpkgs.lib.getVersion config.sparkwerx.userland.assistantPackages.${name};
    }) config.sparkwerx.userland.selectedAssistants;
    packages = map (p: {
      name = nixpkgs.lib.getName p;
      version = nixpkgs.lib.getVersion p;
    }) (nixpkgs.lib.unique config.home.packages);
  };
}
