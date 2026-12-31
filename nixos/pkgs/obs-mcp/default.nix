# obs-mcp + obs-ctl + obs-screen-picker — drive OBS Studio over obs-websocket. obs-mcp is the MCP server Claude uses
# (registered at user scope, see docs/obs.md); obs-ctl is the same logic as a command (the bar's record button);
# obs-screen-picker answers the screen-share portal for OBS (whole screen, no dialog; ~/.config/hypr/xdph.conf).
# Source is in this folder; edits need `sudo nixos-rebuild switch`.
{ lib, runCommand, makeWrapper, python3, jq, gawk, xdg-desktop-portal-hyprland }:

let
  py = python3.withPackages (p: [ p.mcp p.obsws-python ]);
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [ ./obs_ctl.py ./obs_mcp.py ./obs-screen-picker.sh ];
  };
in
runCommand "obs-mcp" { nativeBuildInputs = [ makeWrapper ]; } ''
  mkdir -p $out/lib/obs-mcp $out/bin
  cp ${src}/*.py $out/lib/obs-mcp/
  ${py}/bin/python3 -m py_compile $out/lib/obs-mcp/*.py
  makeWrapper ${py}/bin/python3 $out/bin/obs-mcp --add-flags "$out/lib/obs-mcp/obs_mcp.py"
  makeWrapper ${py}/bin/python3 $out/bin/obs-ctl --add-flags "$out/lib/obs-mcp/obs_ctl.py"
  substitute ${src}/obs-screen-picker.sh $out/bin/obs-screen-picker \
    --subst-var-by hyprctl /run/current-system/sw/bin/hyprctl \
    --subst-var-by jq ${jq}/bin/jq \
    --subst-var-by awk ${gawk}/bin/awk \
    --subst-var-by picker ${xdg-desktop-portal-hyprland}/bin/hyprland-share-picker
  chmod +x $out/bin/obs-screen-picker
''
