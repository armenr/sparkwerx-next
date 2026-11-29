{ lib, runCommand, nccl, patchelf, binutils, python3, cudaPackages_13_0 }:

let
  release = builtins.fromJSON (builtins.readFile ./release.json);
  patched = nccl.overrideAttrs (old: {
    patches = (old.patches or [ ]) ++ [ ./fortify-inet-pton.patch ];
  });
in
runCommand "sparkwerx-nccl-portable-${release.nccl.version}" {
  nativeBuildInputs = [ patchelf binutils python3 cudaPackages_13_0.cuda_cuobjdump ];
  allowedReferences = [ ];
} ''
  library="$out/lib/libnccl.so.2"
  install -Dm755 ${lib.getLib patched}/lib/libnccl.so.2 "$library"
  install -Dm444 ${patched}/share/licenses/nccl/LICENSE.txt "$out/share/licenses/nccl/LICENSE.txt"
  # Clear the old string as well as the ELF tag so the bundle has no Nix references.
  patchelf --set-rpath "" "$library"
  patchelf --remove-rpath "$library"
  readelf -h "$library" | grep -E 'Machine:.*AArch64'
  test "$(patchelf --print-soname "$library")" = libnccl.so.2
  test -z "$(patchelf --print-rpath "$library")"
  cuobjdump --list-elf "$library" > images
  grep -F '.${release.nccl.cudaArch}.cubin' images > /dev/null
  python3 ${./portable-manifest.py} ${./release.json} "$out"
''
