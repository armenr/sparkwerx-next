{ lib, python3, writeTextFile }:
writeTextFile {
  name = "sparkwerx-sudo-policy";
  destination = "/bin/sparkwerx-sudo-policy";
  executable = true;
  text = "#!${python3}/bin/python3 -I\n" + builtins.readFile ../../sudo_policy/policy.py;
  meta = {
    mainProgram = "sparkwerx-sudo-policy";
    platforms = lib.platforms.linux;
  };
}
