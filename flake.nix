{
  description = "SparkWerx local provisioning, fleet administration and GB10 runtimes";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
  inputs.home-manager.url = "github:nix-community/home-manager/5f5abf5eb8de62d954232f3797b5bf4505656b91";
  inputs.home-manager.inputs.nixpkgs.follows = "nixpkgs";
  inputs.system-manager.url = "github:numtide/system-manager/release-26.05";

  outputs = { self, nixpkgs, home-manager, system-manager, ... }:
    let
      inherit (nixpkgs) lib;
      release = builtins.fromJSON (builtins.readFile ./nix/release.json);
      eachSystem = lib.genAttrs [
        "aarch64-darwin"
        "aarch64-linux"
        "x86_64-linux"
      ];
      operatorFor = system: nixpkgs.legacyPackages.${system}.callPackage ./nix/operator.nix {
        releaseSource = self.outPath;
      };
      userPackages = import nixpkgs {
        system = "aarch64-linux";
        config.allowUnfreePredicate = p:
          builtins.elem (lib.getName p) [ "chatgpt" "claude-code" "claude-desktop" ];
      };
      desktops = userPackages.callPackage ./nix/assistants/desktops.nix { };
      localSessions = userPackages.callPackage ./nix/sessions { };
      assistantPackages = {
        inherit (desktops) chatgpt claude-desktop;
        codex = userPackages.callPackage ./nix/assistants/codex.nix { };
        claude-code = userPackages.callPackage ./nix/assistants/claude-code.nix { };
      };
      mkUserEnvironment = import ./nix/userland { inherit nixpkgs home-manager assistantPackages; };
      capability = lib.concatStringsSep "." (builtins.match "sm_([1-9][0-9]*)([0-9])" release.nccl.cudaArch);
      # Evaluate the NVIDIA license and architecture settings only for the GB10 runtime.
      gpuPackages = import nixpkgs {
        system = "aarch64-linux";
        config = {
          allowUnfree = true;
          cudaCapabilities = [ capability ];
          cudaForwardCompat = false;
        };
      };
      nccl = gpuPackages.callPackage ./nix/nccl.nix { inherit release; };
      ncclPortable = gpuPackages.callPackage ./nix/nccl-portable.nix { inherit nccl; };
    in
    assert release.schemaVersion == 1;
    {
      lib = { inherit mkUserEnvironment; };
      systemConfigs.canary = import ./nix/system { inherit system-manager; system = "aarch64-linux"; };
      devShells = eachSystem (system: {
        default = nixpkgs.legacyPackages.${system}.callPackage ./nix/devtools.nix { };
      });
      packages = eachSystem (system: rec {
        sparkwerx = operatorFor system;
        default = sparkwerx;
        tailscale-bootstrap = nixpkgs.legacyPackages.${system}.callPackage ./nix/tailscale-bootstrap.nix { };
      } // lib.optionalAttrs (system == "aarch64-linux") {
        inherit nccl;
        nccl-portable = ncclPortable;
        inherit (assistantPackages) codex claude-code chatgpt claude-desktop;
        desktop-policy = desktops.chatgpt.policyManager;
        local-sessions = localSessions;
        sunshine-attached = gpuPackages.callPackage ./nix/remote-desktop { };
        sunshine-seat = gpuPackages.callPackage ./nix/remote-desktop/service.nix {
          sunshineAttached = self.packages.aarch64-linux.sunshine-attached;
        };
        session-greeter = localSessions.greeterBundle;
        firmware = userPackages.callPackage ./nix/firmware { operator = operatorFor "aarch64-linux"; };
        sudo-policy = userPackages.callPackage ./nix/sudo-policy { };
        user-environment = (mkUserEnvironment { }).package;
      });

      apps = eachSystem (system: rec {
        sparkwerx = {
          type = "app";
          program = "${operatorFor system}/bin/sparkwerx";
          meta.description = "Inspect, commission and qualify DGX Sparks";
        };
        default = sparkwerx;
      });

      checks = eachSystem (system:
        let pkgs = nixpkgs.legacyPackages.${system}; in
        {
          operator = pkgs.runCommand "sparkwerx-operator-check" { } ''
            cp -R ${operatorFor system}/share/sparkwerx app
            cd app
            chmod u+w .
            cp -R ${./tests} tests
            cp -R ${./streaming} streaming
            chmod u+w bootstrap
            cp ${./bootstrap/package.py} bootstrap/package.py
            cp ${./bootstrap/tailscaled.service} bootstrap/tailscaled.service
            ${operatorFor system}/bin/sparkwerx onboard --help > /dev/null
            ${pkgs.python3}/bin/python3 -B -m unittest discover -s tests
            ${pkgs.python3}/bin/python3 -B -m unittest discover -s ${./sudo_policy} -p test_policy.py
            touch "$out"
          '';
        } // lib.optionalAttrs (system == "aarch64-linux") {
          nccl = gpuPackages.callPackage ./nix/check-nccl.nix { inherit nccl release; };
          nccl-portable = ncclPortable;
          codex = pkgs.callPackage ./nix/assistants/check-codex.nix { inherit (assistantPackages) codex; };
          user-environment = import ./nix/userland/check.nix { inherit pkgs mkUserEnvironment; };
        });
    };
}
