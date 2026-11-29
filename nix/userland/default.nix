{ nixpkgs, home-manager, assistantPackages ? { } }:
{
  username ? "example",
  homeDirectory ? "/home/${username}",
  admin ? false,
  modules ? [ ],
  overlays ? [ ],
  stateVersion ? "26.05",
}:
let
  system = "aarch64-linux";
  pkgs = import nixpkgs { inherit system overlays; };
  homeConfiguration = home-manager.lib.homeManagerConfiguration {
    inherit pkgs;
    modules = [
      ./module.nix
      {
        home = { inherit username homeDirectory stateVersion; };
        sparkwerx.userland = {
          enable = true;
          inherit admin assistantPackages;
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
    schemaVersion = 2;
    inherit system;
    desktop = "factory-gnome";
    inherit (config.sparkwerx.userland) admin;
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
