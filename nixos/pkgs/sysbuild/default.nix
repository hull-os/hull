# sysbuildd — the system service's daemon (docs/system-service.md): one queue for builds, upgrades, rollbacks and
# cleanup. Runs as root from the Nix store, so changing it needs a rebuild. The `sysbuild` command that talks to it is
# ~/system/bin/sysbuild; `sysbuild-tick` is the timers' way in. Tests: python3 -m unittest discover -s nixos/pkgs/sysbuild
{ lib, runCommand, makeWrapper, python3 }:

let
  files = [ "sysbuildd.py" "builder.py" "restart.py" "planner_link.py" "cleanup.py" "sysbuild_tick.py" "library.py" "watch.py" "seed.py" "trailers.py" "updates.py" ];
  src = lib.fileset.toSource { root = ./.; fileset = lib.fileset.unions (map (f: ./. + "/${f}") files); };
in
runCommand "sysbuildd" { nativeBuildInputs = [ makeWrapper ]; } ''
  mkdir -p $out/lib/sysbuild $out/bin
  ${lib.concatMapStrings (f: "cp ${src}/${f} $out/lib/sysbuild/\n") files}
  ${python3}/bin/python3 -m py_compile $out/lib/sysbuild/*.py
  makeWrapper ${python3}/bin/python3 $out/bin/sysbuildd --add-flags "$out/lib/sysbuild/sysbuildd.py"
  makeWrapper ${python3}/bin/python3 $out/bin/sysbuild-tick --add-flags "$out/lib/sysbuild/sysbuild_tick.py"
''
