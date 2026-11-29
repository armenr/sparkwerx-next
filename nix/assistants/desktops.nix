{
  lib,
  stdenvNoCC,
  fetchurl,
  chatgpt,
  binutils,
  dpkg,
  desktop-file-utils,
  makeWrapper,
  python3,
  writeShellScriptBin,
}:
let
  pins = lib.importJSON ./desktops/pins.json;
  policyManager = writeShellScriptBin "sparkwerx-desktop-policy" ''
    exec /usr/bin/python3 -I ${./desktops/policy.py} ${apps.chatgpt} ${apps.claude-desktop} "$@"
  '';
  package =
    pname: executable: desktopId: homepage:
    let
      pin = pins.${pname};
      isChatGPT = pname == "chatgpt";
    in
    stdenvNoCC.mkDerivation {
      inherit pname;
      inherit (pin) version;
      src = fetchurl { inherit (pin) url sha256; };
      nativeBuildInputs = [
        binutils
        dpkg
        desktop-file-utils
        makeWrapper
      ];

      # These ELF files target Ubuntu's loader, GTK and graphics drivers. Keep
      # the signed application, bundled helpers and their paths together.
      dontUnpack = true;
      dontFixup = true;
      installPhase = ''
        test "$(dpkg-deb -f "$src" Architecture)" = arm64
        test "$(dpkg-deb -f "$src" Version)" = "$version"
        test "$(dpkg-deb -f "$src" Package)" = "$pname"
        # The data filter drops setuid permission bits before extraction, so
        # an unprivileged Nix builder can unpack the vendor Chromium helper.
        dpkg-deb --fsys-tarfile "$src" | ${lib.getExe python3} -c '
        import sys, tarfile
        with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
            archive.extractall("root", filter="data")
        '
        mkdir -p "$out/bin" "$out/lib" "$out/share"
        mv "root/usr/lib/$pname" "$out/lib/"
        mv root/usr/share/{applications,doc,pixmaps} "$out/share/"
        for dir in icons metainfo swcatalog; do
          if test -d "root/usr/share/$dir"; then mv "root/usr/share/$dir" "$out/share/"; fi
        done
        appRoot="$out/lib/$pname"
        app="$appRoot/${executable}"
        test -x "$app"
        readelf -h "$app" | grep -q 'Machine:.*AArch64'
        readelf -l "$app" | grep -F '/lib/ld-linux-aarch64.so.1'
        # Nix profiles cannot provide a setuid sandbox. Both publishers supply
        # a user-namespace profile for Ubuntu 24.04.
        test -z "$(find "$appRoot" -type f -perm /6000 -print -quit)"
      ''
      + (
        if isChatGPT then
          ''
            # Reuse the locked Nixpkgs writable bundled-plugin cache adapter.
            makeWrapper ${lib.getExe chatgpt.launcher} "$out/bin/chatgpt" \
              --set CHATGPT_EXECUTABLE "$app" \
              --set CHATGPT_RESOURCES_SOURCE "$appRoot/resources" \
              --set CHATGPT_RESOURCES_CACHE_KEY "''${out##*/}"
          ''
        else
          ''
            ln -s "../lib/$pname/${executable}" "$out/bin/$pname"
            resources="$appRoot/resources"
            install -Dm644 "$resources/linux-mime/com.anthropic.Claude.xml" \
              "$out/share/mime/packages/com.anthropic.Claude.xml"
            provider="$resources/gnome-search-provider"
            id=com.anthropic.Claude
            install -Dm644 "$provider/$id.search-provider.ini" \
              "$out/share/gnome-shell/search-providers/$id.search-provider.ini"
            service="$out/share/dbus-1/services/$id.SearchProvider.service"
            install -Dm644 "$provider/$id.SearchProvider.service" "$service"
            substituteInPlace "$service" --replace-fail "/usr/lib/$pname/" "$appRoot/"
          ''
      )
      + ''
        entry="$out/share/applications/${desktopId}.desktop"
        substituteInPlace "$entry" --replace-fail "Exec=$pname " "Exec=$out/bin/$pname "
        desktop-file-validate "$entry"
        test -f "$out/share/pixmaps/$pname.png"
        test -f "$appRoot/resources/app.asar"
        # A profile for administrator review only. One attachment per immutable
        # generation lets an old and a new profile coexist during rollback.
        name="sparkwerx-''${out##*/}"
        policy="$out/share/sparkwerx/apparmor/$name"
        mkdir -p "$(dirname "$policy")"
        cat > "$policy" <<EOF
        abi <abi/4.0>,
        include <tunables/global>
        profile $name "$app" flags=(unconfined) {
          userns,
        }
        EOF
      '';
      meta = {
        description = "Native ${pname} desktop for the Ubuntu ARM64 graphical session";
        inherit homepage;
        license = lib.licenses.unfree;
        sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
        platforms = [ "aarch64-linux" ];
        mainProgram = pname;
        hydraPlatforms = [ ];
      };
      passthru = { inherit policyManager; };
    };
  apps = {
    chatgpt = package "chatgpt" "ChatGPT" "chatgpt" "https://learn.chatgpt.com/docs/linux/linux-app";
    claude-desktop =
      package "claude-desktop" "claude-desktop" "com.anthropic.Claude"
        "https://claude.ai/download";
  };
in
apps
