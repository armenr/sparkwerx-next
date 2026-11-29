{
  stdenvNoCC,
  dpkg,
  fetchurl,
  patchelf,
  binutils,
  callPackage,
  greetd,
  noctaliaGreeter,
}:
let
  noblePolicy = fetchurl {
    url = "https://ports.ubuntu.com/ubuntu-ports/pool/universe/g/greetd/greetd_0.9.0-4ubuntu1_arm64.deb";
    hash = "sha256-SyLunWwlnEsQtcG2eW/QtKO3dnq811Jv4UI8dLRe6iY=";
  };
  wrapped = callPackage ./greeter-graphics.nix { inherit noctaliaGreeter; };
  manifest = builtins.toJSON {
    schema = 1;
    inherit (greetd) version;
    greeter = "${wrapped}/bin/noctalia-greeter-session";
    greeterVersion = noctaliaGreeter.version;
  };
in
assert stdenvNoCC.hostPlatform.system == "aarch64-linux";
stdenvNoCC.mkDerivation {
  pname = "sparkwerx-session-greeter";
  version = noctaliaGreeter.version;
  nativeBuildInputs = [
    dpkg
    patchelf
    binutils
  ];
  dontUnpack = true;
  dontBuild = true;
  dontFixup = true;

  installPhase = ''
    runHook preInstall
    install -Dm755 ${greetd}/bin/greetd "$out/bin/greetd"
    # PAM must load Ubuntu's libpam, glibc and policy modules into the same
    # process. Only the greetd daemon runs on the host ABI. The unprivileged
    # Noctalia compositor and UI keep their immutable Nix runtime.
    patchelf --set-interpreter /lib/ld-linux-aarch64.so.1 --remove-rpath "$out/bin/greetd"
    test "$(patchelf --print-interpreter "$out/bin/greetd")" = /lib/ld-linux-aarch64.so.1
    test -z "$(patchelf --print-rpath "$out/bin/greetd")"
    needed=$(patchelf --print-needed "$out/bin/greetd")
    grep -qx 'libpam.so.0' <<< "$needed"
    while read -r item; do
      case "$item" in
        libc.so.6|libpam.so.0|libpam_misc.so.0|libgcc_s.so.1|ld-linux-aarch64.so.1|libdl.so.2|libm.so.6|libpthread.so.0|librt.so.1) ;;
        *) echo "Unexpected greetd host ABI dependency $item" >&2; exit 1 ;;
      esac
    done <<< "$needed"
    versions=$(readelf --version-info "$out/bin/greetd")
    if grep -q GLIBC_PRIVATE <<< "$versions"; then exit 1; fi
    required=$(sed -n 's/.*Name: GLIBC_\([0-9.]*\) .*/\1/p' <<< "$versions" | sort -V | tail -n1)
    test -n "$required"
    test "$(printf '%s\n' "$required" 2.39 | sort -V | tail -n1)" = 2.39

    # Extract the distribution's PAM templates without installing a package,
    # enabling any unit, running maintainer scripts, or copying its binary.
    dpkg-deb -x ${noblePolicy} noble-policy
    install -Dm644 noble-policy/etc/pam.d/greetd "$out/share/sparkwerx/pam/user"
    install -Dm644 noble-policy/etc/pam.d/greetd-greeter "$out/share/sparkwerx/pam/greeter"
    cat > "$out/share/sparkwerx/greeter.json" <<'MANIFEST'
    ${manifest}
    MANIFEST
    test -x ${wrapped}/bin/noctalia-greeter-session
    runHook postInstall
  '';

  meta.platforms = [ "aarch64-linux" ];
}
