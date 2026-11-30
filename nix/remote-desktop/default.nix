{ lib, stdenv, sunshine, cudaPackages_13_0 }:

let
  cuda = cudaPackages_13_0;
  upstream = sunshine.override { cudaSupport = true; cudaPackages = cuda; };
in
assert stdenv.hostPlatform.system == "aarch64-linux";
assert sunshine.version == "2026.914.233613";
upstream.overrideAttrs (old: {
  pname = "sparkwerx-sunshine-attached";
  passthru = (old.passthru or { }) // { strictWlrOutput = true; moonlightPresets = true; };
  patches = (old.patches or [ ]) ++ [
    ./gb10-cuda.patch ./loopback-admin.patch ./strict-wlr-output.patch ./app-wlr-output.patch
  ];
  cmakeFlags = old.cmakeFlags ++ [
    (lib.cmakeBool "SUNSHINE_ENABLE_CUDA" true)
    (lib.cmakeBool "CUDA_FAIL_ON_MISSING" true)
  ];
  postBuild = (old.postBuild or "") + ''
    ${cuda.cuda_cuobjdump}/bin/cuobjdump --list-elf CMakeFiles/sunshine.dir/src/platform/linux/cuda.cu.o > cubins
    grep -E 'sm_121([.]|$)' cubins
    test -s CMakeFiles/sunshine.dir/src/platform/linux/input/virtualhid.cpp.o
  '';
  # Preserve the runtime path to the factory NVIDIA libraries supplied by the session.
  postFixup = assert lib.hasInfix "--set LD_LIBRARY_PATH " old.postFixup;
    lib.replaceStrings [ "--set LD_LIBRARY_PATH " ] [ "--prefix LD_LIBRARY_PATH : " ] old.postFixup;
  disallowedRequisites = (old.disallowedRequisites or [ ]) ++ [ cuda.cuda_nvcc ];
})
