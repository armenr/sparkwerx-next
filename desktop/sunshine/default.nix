{ lib, stdenv, sunshine, hyprland, cudaPackages_13_0, wayland, wayland-scanner,
  pkg-config, libxkbcommon, python3, runCommand, runCommandCC, binutils }:

let
  # Start from Nixpkgs' fixed Sunshine source, web UI and ARM64 FFmpeg hashes.
  cuda = cudaPackages_13_0;
  upstream = sunshine.override { cudaSupport = true; cudaPackages = cuda; };
  sources = runCommand "sparkwerx-wayland-input-sources" {
    nativeBuildInputs = [ python3 wayland-scanner ];
  } ''
    mkdir -p "$out"
    cp ${./wayland-input.cpp} "$out/wayland-input.cpp"
    cp ${./wayland-input.hpp} "$out/wayland-input.hpp"
    upstream=${sunshine.src}/third-party/libvirtualhid
    python3 ${./keymap.py} "$upstream/src/platform/linux/uhid_backend.cpp" > "$out/sparkwerx-keyboard-map.hpp"
    cp "$upstream/LICENSES/MIT.md" "$out/libvirtualhid-MIT.md"
    for name in keyboard pointer; do
      if test "$name" = keyboard; then
        xml=${hyprland.src}/protocols/virtual-keyboard-unstable-v1.xml
      else
        xml=${hyprland.src}/protocols/wlr-virtual-pointer-unstable-v1.xml
      fi
      wayland-scanner client-header "$xml" "$out/virtual-$name-client.h"
      wayland-scanner server-header "$xml" "$out/virtual-$name-server.h"
      wayland-scanner private-code "$xml" "$out/virtual-$name.c"
    done
  '';
  protocolCheck = runCommandCC "sparkwerx-wayland-input-check" {
    nativeBuildInputs = [ pkg-config ];
    buildInputs = [ wayland libxkbcommon ];
  } ''
    $CC -c ${sources}/virtual-{keyboard,pointer}.c $(pkg-config --cflags wayland-client)
    $CXX -std=c++20 -pthread -Wall -Wextra -Werror -I${sources} ${./wayland-input-test.cpp} \
      virtual-keyboard.o virtual-pointer.o $(pkg-config --cflags --libs wayland-client wayland-server xkbcommon) \
      -o check
    mkdir -p "$out/bin"
    ./check --self-test
    install -m755 check "$out/bin/sparkwerx-input-check"
    install -Dm444 ${sources}/libvirtualhid-MIT.md "$out/share/licenses/libvirtualhid-MIT.md"
  '';
in
assert stdenv.hostPlatform.system == "aarch64-linux";
assert sunshine.version == "2026.914.233613";
assert hyprland.version == "0.57.2";
upstream.overrideAttrs (old: {
  pname = "sparkwerx-sunshine-private-wayland";
  patches = (old.patches or []) ++ [ ./private-session.patch ./gb10-cuda.patch ];
  buildInputs = old.buildInputs ++ [ libxkbcommon ];
  postPatch = (old.postPatch or "") + ''
    mkdir -p src/platform/linux/input/sparkwerx
    cp ${sources}/* src/platform/linux/input/sparkwerx/
  '';
  cmakeFlags = old.cmakeFlags ++ [
    (lib.cmakeBool "SUNSHINE_ENABLE_CUDA" true)
    (lib.cmakeBool "CUDA_FAIL_ON_MISSING" true)
  ];
  postBuild = (old.postBuild or "") + ''
    test -s CMakeFiles/sunshine.dir/src/platform/linux/cuda.cpp.o
    test -s CMakeFiles/sunshine.dir/src/platform/linux/cuda.cu.o
    ${cuda.cuda_cuobjdump}/bin/cuobjdump --list-elf CMakeFiles/sunshine.dir/src/platform/linux/cuda.cu.o > cubins
    grep -E 'sm_121([.]|$)' cubins > /dev/null
    test -s CMakeFiles/sunshine.dir/src/platform/linux/input/sparkwerx/wayland-input.cpp.o
    test ! -e CMakeFiles/sunshine.dir/src/platform/virtualhid_input.cpp.o
    ${binutils}/bin/nm --defined-only --demangle sunshine > symbols
    grep -F 'cuda::make_avcodec_gl_encode_device(' symbols > /dev/null
    test -x ${protocolCheck}/bin/sparkwerx-input-check
  '';
  installPhase = ''
    runHook preInstall
    install -Dm755 sunshine "$out/bin/sunshine"
    mkdir -p "$out/assets"
    cp -rL assets/. "$out/assets/"
    test -s "$out/assets/shaders/opengl/ConvertY.frag"
    test -s "$out/assets/web/index.html"
    install -Dm444 ${sources}/libvirtualhid-MIT.md "$out/share/licenses/libvirtualhid-MIT.md"
    runHook postInstall
  '';
  # Keep the launcher's narrow bridge to the vendor EGL/NVENC libraries.
  postFixup = assert lib.hasInfix "--set LD_LIBRARY_PATH " old.postFixup;
    lib.replaceStrings [ "--set LD_LIBRARY_PATH " ] [ "--prefix LD_LIBRARY_PATH : " ] old.postFixup;
  doInstallCheck = false; # This output intentionally installs no udev/systemd artifacts.
  disallowedRequisites = (old.disallowedRequisites or []) ++ [ cuda.cuda_nvcc ];
  passthru = (old.passthru or {}) // { inherit protocolCheck; privateWaylandInput = true; };
})
