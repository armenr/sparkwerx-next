{ config, lib, pkgs, ... }:
let
  cfg = config.sparkwerx.userland;
  tools = import ./tools { inherit pkgs; };
  graphical = cfg.desktop != "headless";
  hyprland = cfg.desktop == "hyprland";
in {
  options.sparkwerx.userland = {
    enable = lib.mkEnableOption "the SparkWerx user environment";
    desktop = lib.mkOption {
      type = lib.types.enum [ "headless" "gnome" "hyprland" "kde" ];
      default = "headless";
      description = "User session targeted by the profile. GNOME and KDE use an existing desktop.";
    };
    codex = lib.mkEnableOption "the pinned Codex CLI";
    admin = lib.mkEnableOption "Home Manager CLI and its manual";
    portal = lib.mkEnableOption "Hyprland and GTK portals in a Hyprland session";
  };
  config = lib.mkIf cfg.enable (lib.mkMerge [
    {
      assertions = [
        { assertion = pkgs.stdenv.hostPlatform.system == "aarch64-linux";
          message = "The DGX Spark user environment requires aarch64-linux."; }
        { assertion = !cfg.portal || hyprland;
          message = "Select the Hyprland desktop to enable its portal."; }
      ];
      home.packages = [ tools.ncdu tools.lazydocker tools.devbox ]
        ++ lib.optional cfg.codex tools.codex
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
