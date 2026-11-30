{
  pkgs,
  python3,
  runCommand,
  libgbm,
  libdrm,
  wayland,
  noctaliaGreeter,
}:
runCommand "sparkwerx-greeter-graphics" { } ''
  test -r ${wayland}/lib/libwayland-server.so.0
  mkdir -p "$out/bin" "$out/share/sparkwerx/sessions"
  code="$out/share/sparkwerx/sessions"
  cp ${../../sessions/__init__.py} "$code/__init__.py"
  cp ${../../sessions/graphics.py} "$code/graphics.py"
  cp ${../../sessions/runtime.py} "$code/runtime.py"
  cp ${../../sessions/greeter_graphics.py} "$code/greeter_graphics.py"
  # Replace the release's fixed /tmp path with the fresh private session dir.
  substitute ${noctaliaGreeter.src}/scripts/noctalia-greeter-session "$code/upstream" \
    --replace-fail 'XDG_RUNTIME_DIR="/tmp/noctalia-runtime-$(id -u)"' ': "''${XDG_RUNTIME_DIR:?missing private greeter runtime}"'
  chmod 0555 "$code/upstream"
  patchShebangs "$code/upstream"
  cat >"$out/bin/noctalia-greeter-session" <<EOF
  #!${pkgs.runtimeShell}
  exec ${python3}/bin/python3 -I -B -c 'import sys; sys.path.insert(0, "$out/share/sparkwerx"); from sessions.greeter_graphics import main; raise SystemExit(main("$code/upstream", "${noctaliaGreeter}/bin/noctalia-greeter", "${noctaliaGreeter}/bin/noctalia-greeter-compositor", "${libgbm}/lib/libgbm.so.1", "${libdrm}/lib/libdrm.so.2", "${wayland}/lib/libwayland-server.so.0"))'
  EOF
  chmod 0555 "$out/bin/noctalia-greeter-session"
  ${python3}/bin/python3 -I -B -c "import sys; sys.path.insert(0, '$out/share/sparkwerx'); from sessions.greeter_graphics import main"
''
