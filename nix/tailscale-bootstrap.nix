{ fetchurl, python3, runCommand }:
let
  pin = builtins.fromJSON (builtins.readFile ./tailscale-release.json);
  upstream = fetchurl {
    url = "https://pkgs.tailscale.com/stable/tailscale_${pin.version}_arm64.tgz";
    sha256 = pin.archiveSha256;
  };
in
runCommand "sparkwerx-tailscale-bootstrap-${pin.version}" { } ''
  ${python3}/bin/python3 -B -m unittest discover -s ${../bootstrap} -p test_management.py
  mkdir -p "$out"
  ${python3}/bin/python3 -I ${../bootstrap}/package.py \
    ${./tailscale-release.json} ${upstream} "$out"
''
