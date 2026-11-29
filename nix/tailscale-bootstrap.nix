{ lib, fetchurl, python3, runCommand }:
let
  pin = builtins.fromJSON (builtins.readFile ./tailscale-release.json);
  source = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [ ../bootstrap ../lib/management_identity.py ../lib/tailscale_cli.py ];
  };
  upstream = fetchurl {
    url = "https://pkgs.tailscale.com/stable/tailscale_${pin.version}_arm64.tgz";
    sha256 = pin.archiveSha256;
  };
in
runCommand "sparkwerx-tailscale-bootstrap-${pin.version}" { } ''
  cd ${source}
  ${python3}/bin/python3 -B -m unittest discover -s bootstrap -p test_management.py
  mkdir -p "$out"
  ${python3}/bin/python3 -I bootstrap/package.py \
    ${./tailscale-release.json} ${upstream} "$out"
''
