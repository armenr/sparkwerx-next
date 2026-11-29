{ pkgs }:
let
  source = (builtins.fromJSON (builtins.readFile ./releases.json)).devbox;
in {
  inherit (pkgs) ncdu lazydocker;
  # Keep the locked Nixpkgs cmd/devbox build and shell completions.
  # The upstream 0.23 release requires the Go 1.27 toolchain.
  devbox = (pkgs.devbox.override { buildGoModule = pkgs.buildGo127Module; }).overrideAttrs {
    inherit (source) version vendorHash;
    src = pkgs.fetchurl {
      name = "devbox-${source.version}.tar.gz";
      inherit (source) url hash;
    };
    ldflags = [
      "-s" "-w"
      "-X go.jetify.com/devbox/internal/build.Version=${source.version}"
      "-X go.jetify.com/devbox/internal/build.Commit=${source.revision}"
    ];
  };
}
