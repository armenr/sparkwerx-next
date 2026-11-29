{ runCommand, lib, python3, binutils, cudaPackages_13_0, nccl, release }:

let
  inherit (release.nccl) version cudaArch;
  library = "${lib.getLib nccl}/lib/libnccl.so.2";
in
runCommand "sparkwerx-nccl-${version}-gb10-check" {
  nativeBuildInputs = [ binutils cudaPackages_13_0.cuda_cuobjdump python3 ];
} ''
  readelf -h '${library}' | grep -E 'Machine:.*AArch64'
  readelf -d '${library}' | grep -F 'Library soname: [libnccl.so.2]'
  # NCCL also embeds auxiliary kernels for the SM100 family. The main build
  # must contain native GB10 device code even when those images are present.
  cuobjdump --list-elf '${library}' > images
  grep -E '\.${cudaArch}\.cubin' images > /dev/null
  python3 - '${library}' '${version}' <<'PY'
  import ctypes
  import sys
  nccl = ctypes.CDLL(sys.argv[1])
  version = ctypes.c_int()
  major, minor, patch = map(int, sys.argv[2].split("."))
  expected = major * 10000 + minor * 100 + patch
  if nccl.ncclGetVersion(ctypes.byref(version)) or version.value != expected:
      raise SystemExit("Unexpected NCCL runtime version")
  PY
  touch "$out"
''
