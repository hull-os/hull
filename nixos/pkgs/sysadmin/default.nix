# The system-admin commands (sys-disks, sys-mount, sys-service, sys-partition, sys-format): each script's own header
# declares it (ui-map reads them here: PACKAGED_DIRS). Installed system-wide from the store, so agentd-root can run
# this exact, committed copy as root; the safety rules (sysadmin.py) run every time. Tests run in the build, on disk
# image files and a made-up drive list. docs/system-admin.md.
{ lib, runCommand, makeWrapper, python3, util-linux, e2fsprogs, dosfstools, udisks, systemd }:

let
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.fileFilter (f: f.name != "default.nix") ./.;
  };
  tools = lib.makeBinPath [ util-linux e2fsprogs dosfstools udisks systemd ];
  commands = [ "sys-disks" "sys-mount" "sys-service" "sys-partition" "sys-format" ];
in
runCommand "sysadmin" { nativeBuildInputs = [ makeWrapper util-linux e2fsprogs dosfstools ]; } ''
  mkdir -p $out/libexec/sysadmin $out/bin
  cp ${src}/sysadmin.py ${lib.concatMapStringsSep " " (c: "${src}/${c}") commands} $out/libexec/sysadmin/
  # tests: a made-up drive list and image files (nothing real)
  cp -r ${src}/. "$TMPDIR/t" && chmod -R u+w "$TMPDIR/t" && (cd "$TMPDIR/t" && ${python3}/bin/python3 -m unittest -q test_sysadmin)
  ${lib.concatMapStringsSep "\n" (c: ''
    makeWrapper ${python3}/bin/python3 $out/bin/${c} --add-flags $out/libexec/sysadmin/${c} --prefix PATH : ${tools}
  '') commands}
''
