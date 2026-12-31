# agentd-root: the local agent's only way to root. A system service on /run/agentd-root.sock (socket-activated, the
# owner's socket, mode 600) that runs only sys-partition, sys-format and sys-service, from the store, after checking
# the caller (the owner, inside agentd's service) and running the command's dry run as root. Not on PATH: agentd's
# sys-* commands reach it themselves. Tests run in the build. docs/system-admin.md → agentd-root.
{ lib, runCommand, makeWrapper, python3 }:

let
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [ ./agentd_root.py ./test_agentd_root.py ];
  };
in
runCommand "agentd-root" { nativeBuildInputs = [ makeWrapper ]; meta.mainProgram = "agentd-root"; } ''
  mkdir -p $out/lib/agentd-root $out/bin
  cp ${src}/agentd_root.py $out/lib/agentd-root/
  cp ${src}/*.py "$TMPDIR"/ && (cd "$TMPDIR" && ${python3}/bin/python3 -m unittest -q test_agentd_root)
  makeWrapper ${python3}/bin/python3 $out/bin/agentd-root --add-flags "$out/lib/agentd-root/agentd_root.py"
''
