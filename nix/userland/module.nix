{ config, lib, pkgs, ... }:
let
  cfg = config.sparkwerx.userland;
  tools = import ./tools { inherit pkgs; };
  # Configuring an existing display and managing an HM graphical session are
  # independent. The shared baseline runs on GNOME without managing its files.
  graphical = builtins.elem cfg.desktop [ "gnome" "hyprland" "kde" ];
  factory = cfg.desktop == "factory-gnome";
  hyprland = cfg.desktop == "hyprland";
in {
  options.sparkwerx.userland = {
    enable = lib.mkEnableOption "the SparkWerx user environment";
    desktop = lib.mkOption {
      type = lib.types.enum [ "factory-gnome" "headless" "gnome" "hyprland" "kde" ];
      default = "factory-gnome";
      description = "User session targeted by the profile. GNOME and KDE use an existing desktop.";
    };
    codex = lib.mkOption {
      type = lib.types.bool;
      default = factory;
      description = "Install the pinned Codex CLI.";
    };
    assistantPackages = lib.mkOption {
      type = lib.types.attrsOf lib.types.package;
      default = { };
      description = "Assistant packages from the release flake.";
    };
    selectedAssistants = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      readOnly = true;
      internal = true;
    };
    admin = lib.mkEnableOption "Home Manager CLI and its manual";
    portal = lib.mkEnableOption "Hyprland and GTK portals in a Hyprland session";
  };
  config = lib.mkIf cfg.enable (lib.mkMerge [
    {
      sparkwerx.userland.selectedAssistants =
        if factory then [ "codex" "claude-code" "chatgpt" "claude-desktop" ]
        else lib.optional cfg.codex "codex";
      assertions = [
        { assertion = !factory || cfg.codex;
          message = "The shared factory GNOME baseline includes the Codex CLI."; }
        { assertion = lib.all (name: builtins.hasAttr name cfg.assistantPackages) cfg.selectedAssistants;
          message = "The SparkWerx release must supply every selected assistant package."; }
        { assertion = pkgs.stdenv.hostPlatform.system == "aarch64-linux";
          message = "The DGX Spark user environment requires aarch64-linux."; }
        { assertion = !cfg.portal || hyprland;
          message = "Select the Hyprland desktop to enable its portal."; }
      ];
      home.packages = [ tools.ncdu tools.lazydocker tools.devbox ]
        ++ (map (name: cfg.assistantPackages.${name}) cfg.selectedAssistants)
        ++ lib.optional graphical tools.ghostty;
      programs.home-manager.enable = lib.mkDefault cfg.admin;
      programs.man.enable = lib.mkDefault cfg.admin;
      programs.man.man-db.enable = lib.mkDefault cfg.admin;
      manual.manpages.enable = lib.mkDefault cfg.admin;
      systemd.user.enable = lib.mkDefault graphical;
      xdg.enable = lib.mkDefault graphical;
      xdg.mime.enable = lib.mkDefault graphical;
      xdg.mimeApps.enable = lib.mkDefault false;
      xdg.userDirs.enable = lib.mkDefault false;
      xdg.portal.enable = lib.mkDefault false;
    }
    (lib.mkIf factory {
      # An existing factory login need not include the Nix profile in
      # XDG_DATA_DIRS. Advertise just the two home-installed launchers.
      xdg.dataFile = {
        "applications/chatgpt.desktop".source =
          "${cfg.assistantPackages.chatgpt}/share/applications/chatgpt.desktop";
        "applications/com.anthropic.Claude.desktop".source =
          "${cfg.assistantPackages.claude-desktop}/share/applications/com.anthropic.Claude.desktop";
      };
    })
    (lib.mkIf hyprland {
      wayland.windowManager.hyprland = {
        enable = true;
        package = tools.hyprland;
        systemd.enable = false;
        portalPackage = null;
      };
    })
    (lib.mkIf cfg.portal {
      xdg.portal = {
        enable = lib.mkForce true;
        extraPortals = [ pkgs.xdg-desktop-portal-hyprland pkgs.xdg-desktop-portal-gtk ];
        config.hyprland.default = [ "hyprland" "gtk" ];
      };
    })
  ]);
}
