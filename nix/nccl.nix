{ lib, fetchurl, cudaPackages_13_0, release }:

let
  inherit (release.nccl) version revision archiveUrl archiveSha256 cudaArch;
  cuda = cudaPackages_13_0;
in
# The Nixpkgs recipe supplies an SBSA CUDA toolkit, its matching host compiler,
# and the wrappers needed to compile NCCL inside a sandbox without a GPU.
cuda.nccl.overrideAttrs (old: {
  inherit version;
  src = fetchurl {
    name = "nccl-${revision}.tar.gz";
    url = archiveUrl;
    sha256 = archiveSha256;
  };
  preBuild = (old.preBuild or "") + ''
    ${lib.getBin cuda.cuda_nvcc}/bin/nvcc --list-gpu-code | grep -Fx '${cudaArch}'
  '';
  makeFlags = old.makeFlags ++ [ "NCCL_GIT_COMMIT_HASH=${revision}" ];
  postInstall = (old.postInstall or "") + ''
    install -Dm444 LICENSE.txt "$out/share/licenses/nccl/LICENSE.txt"
  '';
  meta = old.meta // {
    changelog = "https://github.com/NVIDIA/nccl/commit/${revision}";
    license = [ lib.licenses.asl20 lib.licenses.bsd3 ];
    platforms = [ "aarch64-linux" ];
  };
})
