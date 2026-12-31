# hull-firstboot — what first-boot onboarding asks root for: setting the user's password, once. A socket-activated
# helper (modules/firstboot.nix); the login screen talks to it through screenhost. The tests run in the build.
# tier: apply
# touches: secrets
# run-by: systemd (hull-firstboot.socket)
# see: docs/iso.md → First boot
{ lib, runCommand, makeWrapper, python3, shadow }:

let
  src = lib.fileset.toSource { root = ./.; fileset = lib.fileset.unions [ ./hull_firstboot.py ./test_firstboot.py ]; };
in
runCommand "firstboot" { nativeBuildInputs = [ makeWrapper ]; meta.mainProgram = "hull-firstboot"; } ''
  mkdir -p $out/lib/firstboot $out/bin
  cp ${src}/hull_firstboot.py $out/lib/firstboot/
  (cd ${src} && ${python3}/bin/python3 -m unittest -q test_firstboot)
  makeWrapper ${python3}/bin/python3 $out/bin/hull-firstboot --add-flags "$out/lib/firstboot/hull_firstboot.py" \
    --add-flags "--chpasswd ${shadow}/bin/chpasswd"
''
