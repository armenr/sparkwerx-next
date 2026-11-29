{ config, lib, pkgs, ... }:
let
  cfg = config.sparkwerx.userland;
  tools = import ./tools { inherit pkgs; };
in {
  options.sparkwerx.userland = {
    enable = lib.mkEnableOption "the SparkWerx user environment";
    assistantPackages = lib.mkOption {
      type = lib.types.attrsOf lib.types.package;
      default = { };
      description = "Assistant packages from the release flake.";
    };
    selectedAssistants = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "codex" "claude-code" "chatgpt" "claude-desktop" ];
      readOnly = true;
      internal = true;
    };
    admin = lib.mkEnableOption "Home Manager CLI and its manual";
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      { assertion = lib.all (name: builtins.hasAttr name cfg.assistantPackages) cfg.selectedAssistants;
        message = "The SparkWerx release must supply all four assistant packages."; }
      { assertion = pkgs.stdenv.hostPlatform.system == "aarch64-linux";
        message = "The DGX Spark user environment requires aarch64-linux."; }
    ];
    home.packages = [ tools.ncdu tools.lazydocker tools.devbox ]
      ++ map (name: cfg.assistantPackages.${name}) cfg.selectedAssistants;
    programs.home-manager.enable = lib.mkDefault cfg.admin;
    programs.man.enable = lib.mkDefault cfg.admin;
    programs.man.man-db.enable = lib.mkDefault cfg.admin;
    manual.manpages.enable = lib.mkDefault cfg.admin;
    systemd.user.enable = lib.mkDefault false;
    xdg.enable = lib.mkDefault false;
    xdg.mime.enable = lib.mkDefault false;
    xdg.mimeApps.enable = lib.mkDefault false;
    xdg.userDirs.enable = lib.mkDefault false;
    xdg.portal.enable = lib.mkDefault false;

    # Reach the factory GNOME launcher even before a new shell loads the Nix profile.
    xdg.dataFile = {
      "applications/chatgpt.desktop".source =
        "${cfg.assistantPackages.chatgpt}/share/applications/chatgpt.desktop";
      "applications/com.anthropic.Claude.desktop".source =
        "${cfg.assistantPackages.claude-desktop}/share/applications/com.anthropic.Claude.desktop";
    };
  };
}
