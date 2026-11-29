{ pkgs }:
let
  ffmpeg = pkgs.lib.getBin pkgs.ffmpeg-headless;
in
pkgs.runCommand "sparkwerx-capture" {
  meta.mainProgram = "sparkwerx-capture";
  meta.description = "Verify saved Sunshine changing-frame captures using local FFmpeg decoding";
  passthru.tests.verifier = pkgs.runCommand "sparkwerx-capture-verifier-check" {
    nativeBuildInputs = [ pkgs.python3 ];
    SPARKWERX_TEST_FFMPEG = "${ffmpeg}/bin/ffmpeg";
    SPARKWERX_TEST_FFPROBE = "${ffmpeg}/bin/ffprobe";
  } ''
    mkdir -p desktop/capture tests
    cp ${./verify.py} desktop/capture/verify.py
    cp ${../../tests/test_desktop_capture.py} tests/test_desktop_capture.py
    python3 -B -m unittest discover -s tests -v
    touch "$out"
  '';
} ''
  install -Dm444 ${./verify.py} "$out/share/sparkwerx/capture/verify.py"
  mkdir -p "$out/bin"
  cat > "$out/bin/sparkwerx-capture" <<EOF
  #!${pkgs.runtimeShell}
  exec ${pkgs.python3}/bin/python3 -I -B -c 'import sys; sys.path.insert(0, "$out/share/sparkwerx/capture"); from verify import main; raise SystemExit(main(ffmpeg="${ffmpeg}/bin/ffmpeg", ffprobe="${ffmpeg}/bin/ffprobe"))' "\$@"
  EOF
  chmod 0555 "$out/bin/sparkwerx-capture"
  "$out/bin/sparkwerx-capture" verify --help >/dev/null
''
