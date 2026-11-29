{ lib, stdenvNoCC, patchelf, binutils, nukeReferences, shell }:
assert stdenvNoCC.hostPlatform.system == "aarch64-linux";
stdenvNoCC.mkDerivation {
  pname = "sparkwerx-ubuntu-noctalia-pam-helper";
  inherit (shell) version;
  dontUnpack = true;
  nativeBuildInputs = [ patchelf binutils nukeReferences ];
  allowedReferences = [ "out" ];
  installPhase = ''
    runHook preInstall
    binary="$out/libexec/noctalia-pam-helper"
    install -Dm755 ${shell}/libexec/noctalia/noctalia-pam-helper "$binary"
    patchelf --remove-rpath --set-interpreter /lib/ld-linux-aarch64.so.1 "$binary"
    # patchelf may leave unused copies of the old runpath in .dynstr.
    nuke-refs "$binary"
    mkdir -p "$out/bin"
    cat > "$out/bin/noctalia-pam-helper" <<EOF
    #!/bin/sh
    unset LD_LIBRARY_PATH LD_PRELOAD LD_AUDIT
    exec "$binary" "\$@"
    EOF
    chmod 0555 "$out/bin/noctalia-pam-helper"
    runHook postInstall
  '';
  # Fixup must preserve the Ubuntu interpreter and empty library search path.
  dontPatchShebangs = true;
  dontPatchELF = true;
  doInstallCheck = true;
  installCheckPhase = ''
    runHook preInstallCheck
    binary="$out/libexec/noctalia-pam-helper"
    test "$(patchelf --print-interpreter "$binary")" = /lib/ld-linux-aarch64.so.1
    test -z "$(patchelf --print-rpath "$binary")"
    patchelf --print-needed "$binary" | sort > needed
    printf '%s\n' ld-linux-aarch64.so.1 libc.so.6 libgcc_s.so.1 libpam.so.0 libstdc++.so.6 | sort | diff -u - needed
    # Ubuntu 24.04 supplies glibc 2.39 and libstdc++ through GLIBCXX_3.4.33.
    readelf --version-info "$binary" > versions
    for item in GLIBC:2.39 GLIBCXX:3.4.33; do
      name="''${item%:*}"
      limit="''${item#*:}"
      highest=$(sed -n "s/.*Name: ''${name}_\([0-9.]*\) .*/\1/p" versions | sort -V | tail -1)
      test -n "$highest"
      test "$(printf '%s\n' "$highest" "$limit" | sort -V | tail -1)" = "$limit"
    done
    runHook postInstallCheck
  '';
  meta = {
    description = "Noctalia's same-release lock-screen helper for the Ubuntu login PAM stack";
    mainProgram = "noctalia-pam-helper";
    platforms = [ "aarch64-linux" ];
    license = lib.licenses.mit;
  };
}
