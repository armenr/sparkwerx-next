{
  binutils,
  codex,
  python3,
  runCommand,
}:
runCommand "codex-${codex.version}-arm64-check"
  {
    nativeBuildInputs = [
      binutils
      python3
    ];
  }
  ''
    export HOME="$TMPDIR/home"
    mkdir -p "$HOME"
    for binary in bin/codex bin/codex-code-mode-host codex-resources/voice/bin/codex-voice-host; do
      readelf -h "${codex}/$binary" | grep -Eq 'Machine: +AArch64$'
    done
    ${codex}/bin/codex --version | grep -Fx 'codex-cli ${codex.version}'
    ${codex}/bin/codex --enable code_mode features list > features
    grep -Eq '^code_mode[[:space:]].*[[:space:]]true$' features
    timeout 30 python3 -B ${./check-codex-host.py} ${codex}/bin/codex-code-mode-host
    test -e ${codex.tests.voice-runtime}
    touch "$out"
  ''
