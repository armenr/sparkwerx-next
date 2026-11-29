# Builds one System Manager generation for a non-NixOS node.
{ system-manager, system ? "aarch64-linux", marker ? "canary", boot ? false }:
assert builtins.elem system [ "aarch64-linux" "x86_64-linux" ];
assert builtins.match "[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}" marker != null;
assert builtins.isBool boot;
system-manager.lib.makeSystemConfig {
  # Upstream calls its Rust recipe directly for both the activation scripts and
  # the embedded engine. Scope this override to the reviewed recipe only.
  overlays = [
    (_final: prev: {
      rustPlatform = prev.rustPlatform // {
        buildRustPackage = args:
          let drv = prev.rustPlatform.buildRustPackage args; in
          if (drv.pname or null) == "system-manager" then
            assert drv.version == "1.1.0";
            drv.overrideAttrs (old: {
              patches = (old.patches or [ ]) ++ [
                ./patches/skip-empty-tmpfiles.patch
                ./patches/scope-userborn-to-profile.patch
                ./patches/atomic-state-file.patch
              ];
            })
          else drv;
      };
    })
  ];
  modules = [
    ({ config, lib, pkgs, ... }: {
      nixpkgs.hostPlatform = system;
      nix.enable = false;
      services.userborn.enable = false;
      services.userborn.package = lib.mkForce (pkgs.runCommand "disabled-userborn" { } ''
        mkdir -p "$out/bin"
      '');
      security.enableWrappers = false;
      system-manager.linkCurrentSystem = false;
      system-manager.preActivationAssertions.nonNixOS = {
        enable = true;
        script = ''
          . /etc/os-release
          test "$ID" = ubuntu || test "$ID" = debian
        '';
      };
      environment.systemPackages = lib.mkForce [ ];
      environment.etc = {
        "profile.d/system-manager-path.sh".enable = lib.mkForce false;
        "environment.d/10-system-manager.conf".enable = lib.mkForce false;
        "tmpfiles.d".enable = lib.mkForce false;
        "sparkwerx/system-canary".text = ''
          owner=SparkWerx
          marker=${marker}
        '';
      };
      systemd.services.system-manager-path.enable = lib.mkForce false;
      systemd.targets.system-manager.wantedBy = lib.mkForce (lib.optional boot "default.target");
      systemd.services.sparkwerx-system-canary = {
        description = "SparkWerx system generation canary";
        wantedBy = [ "system-manager.target" ];
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = "${pkgs.coreutils}/bin/test /etc/sparkwerx/system-canary -ef ${config.environment.etc."sparkwerx/system-canary".source}";
        };
      };

      # Refuse a new implicit host owner if the upstream modules gain defaults.
      assertions = [
        {
          assertion = builtins.attrNames (lib.filterAttrs (_: x: x.enable) config.environment.etc)
            == [ "sparkwerx/system-canary" "systemd/system" ];
          message = "Only the canary and its unit tree may be installed in /etc.";
        }
        {
          assertion = builtins.attrNames config.build.services == [
            "sparkwerx-system-canary.service"
            "sysinit-reactivation.target"
            "system-manager.target"
          ] && config.systemd.packages == [ ];
          message = "The SparkWerx system generation only owns its canary and two manager targets.";
        }
      ];
    })
  ];
}
