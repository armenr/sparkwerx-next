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
  cuobjdump --list-elf '${library}' > images
  grep -E '\.${cudaArch}\.cubin' images > /dev/null
  if grep -E 'ELF file.*\.sm_[[:alnum:]]+\.cubin' images | grep -vF '.${cudaArch}.cubin'; then
    echo 'Unexpected architecture in the GB10 binary' >&2
    exit 1
  fi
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
