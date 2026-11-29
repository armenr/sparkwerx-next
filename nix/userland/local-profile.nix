{ releaseRef, username, homeDirectory }:
let
  sparkwerx = builtins.getFlake releaseRef;
  userEnvironment = sparkwerx.lib.mkUserEnvironment { inherit username homeDirectory; };
in userEnvironment.homeConfiguration.activationPackage
