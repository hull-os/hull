# The desktop's own cursor themes (plain-dark, plain-light) from design-system/cursors, built by Nix and put on the system icon
# path (/run/current-system/sw/share/icons) so every account finds them: XCURSOR_THEME / hyprctl setcursor name them
# (ui-build picks one per theme). On this desktop ~/.local/share/icons (the hand-installed copy) still wins; a new machine
# has only this one. see: docs/desktop.md → Cursors
{ stdenvNoCC, python3, imagemagick, hyprcursor, xcursorgen }:

stdenvNoCC.mkDerivation {
  pname = "hull-cursors";
  version = "1";
  # the committed main branch, like the apps
  src = builtins.fetchGit (import ../lib/sources.nix).design-system;
  nativeBuildInputs = [ python3 imagemagick hyprcursor xcursorgen ];
  buildPhase = ''
    runHook preBuild
    export HOME=$TMPDIR
    cp -r cursors $TMPDIR/cursors && chmod -R u+w $TMPDIR/cursors
    python3 $TMPDIR/cursors/build.py
    runHook postBuild
  '';
  installPhase = ''
    runHook preInstall
    for v in plain-dark plain-light; do
      mkdir -p $out/share/icons
      cp -r --no-preserve=mode $TMPDIR/cursors/build/$v $out/share/icons/$v
    done
    runHook postInstall
  '';
}
