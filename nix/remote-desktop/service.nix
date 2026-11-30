{ runCommandCC, pkg-config, python3, sunshineAttached, acl, openssl, libgbm, libdrm, wayland }:

runCommandCC "sparkwerx-sunshine-seat" { nativeBuildInputs = [ pkg-config ]; buildInputs = [ libdrm ]; } ''
  base="$out/share/sparkwerx"
  mkdir -p "$out/bin" "$out/libexec" "$out/lib/systemd/system" "$base/sessions" "$base/lib"
  test -s "${sunshineAttached}/assets/desktop.png"
  cp -R ${../../streaming} "$base/streaming"
  $CC -O2 -Wall -Wextra -Werror "$base/streaming/scanout.c" -o "$out/libexec/query-scanout" $(pkg-config --cflags --libs libdrm)
  cp ${../../sessions/graphics.py} "$base/sessions/graphics.py"
  cp ${../../lib/tailscale_cli.py} "$base/lib/tailscale_cli.py"
  touch "$base/sessions/__init__.py" "$base/lib/__init__.py"
  cat > "$base/tools.json" <<'EOF'
  ${builtins.toJSON {
    moonlightPresets = sunshineAttached.moonlightPresets or false;
    strictWlrOutput = sunshineAttached.strictWlrOutput or false;
    sunshine = "${sunshineAttached}/bin/sunshine";
    getfacl = "${acl}/bin/getfacl";
    setfacl = "${acl}/bin/setfacl";
    openssl = "${openssl}/bin/openssl";
    graphics = {
      "libgbm.so.1" = "${libgbm}/lib/libgbm.so.1";
      "libdrm.so.2" = "${libdrm}/lib/libdrm.so.2";
      "libwayland-server.so.0" = "${wayland}/lib/libwayland-server.so.0";
    };
  }}
  EOF
  printf '#!/bin/sh\nexec %s -IB %s "$@"\n' ${python3}/bin/python3 "$base/streaming/main.py" > "$out/bin/sparkwerx-sunshine-seat"
  chmod 0555 "$out/bin/sparkwerx-sunshine-seat"
  substitute "$base/streaming/controller.service" "$out/lib/systemd/system/sparkwerx-sunshine-seat.service" \
    --replace-fail @launcher@ "$out/bin/sparkwerx-sunshine-seat"
  "$out/bin/sparkwerx-sunshine-seat" --help >/dev/null
''
