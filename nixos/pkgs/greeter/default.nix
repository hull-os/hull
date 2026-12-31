# greeter — the login screen: a screenhost bundle (React on @chris/ui/screens, the Hull logo from the brand
# repo) built from the committed `main` of ~/src/greeter, plus the commands greetd runs:
#   greeter            the greeter greetd shows (user `greeter`): cage + screenhost --greetd with this bundle. If it
#                      fails to start or crashes it falls back to agreety (greetd's text login), so a broken screen
#                      never locks anyone out; Ctrl+Alt+F2 is a text login either way
#   hyprland-session   what greetd starts after a login (and at boot, as the autologin): the same uwsm-managed
#                      Hyprland SDDM started
#   wallpaper          the desktop wallpaper (a chosen splash): this bundle's wallpaper mode on screenhost's background layer
#   hull-welcome     first run in the user's session (release image): the welcome window, assistants and their sign-ins
#   share/greeter      the built bundle
# Theme and fonts are baked into the bundle (no ~/.config for user `greeter`): the screen follows the theme when
# the package is rebuilt. Used by the `greetd` specialisation in configuration.nix. docs/greeter.md.
# tier: apply
# touches: secrets
# run-by: greetd
# see: docs/greeter.md
{ lib, stdenv, nodejs, importNpmLock, runCommand, writeShellScript, makeWrapper, cage, greetd, uwsm, screenhost, user }:   # user: the owner (hull.owner.name), the account the greeter logs in

let
  src = builtins.fetchGit (import ../lib/sources.nix).greeter;
  # the Hull logo: used from the local checkout's committed main (a pinned public input on the release image, 5c1bb669)
  brand = builtins.fetchGit (import ../lib/sources.nix).brand;
in
stdenv.mkDerivation {
  pname = "greeter";
  version = "0.1.0";
  inherit src;
  npmDeps = import ../lib/npm-deps.nix { inherit lib importNpmLock runCommand; } src;
  nativeBuildInputs = [ nodejs importNpmLock.npmConfigHook makeWrapper ];

  buildPhase = ''
    runHook preBuild
    # the brand repo with this project's node_modules beside it (its imports: react, gsap)
    cp -r ${brand} "$TMPDIR/brand" && chmod -R u+w "$TMPDIR/brand"
    ln -s "$PWD/node_modules" "$TMPDIR/brand/node_modules"
    BRAND_DIR="$TMPDIR/brand" npm run build
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p $out/share/greeter $out/bin
    cp -r dist/. $out/share/greeter/
    test -f $out/share/greeter/index.html

    cat > $out/bin/hyprland-session <<'SH'
    #!/bin/sh
    # uwsm looks for hyprland.desktop in XDG_DATA_DIRS/wayland-sessions: a greetd session has no desktop environment yet
    export XDG_DATA_DIRS="''${XDG_DATA_DIRS:+$XDG_DATA_DIRS:}/run/current-system/sw/share"
    exec ${uwsm}/bin/uwsm start -e -D Hyprland hyprland.desktop
    SH

    cat > $out/bin/greeter <<'SH'
    #!/bin/sh
    # run by greetd as user greeter. A clean exit means the login happened (screenhost asked greetd to start the
    # session); anything else, and the text greeter takes over.
    export WLR_NO_HARDWARE_CURSORS=1
    ${cage}/bin/cage -s -- ${screenhost}/bin/screenhost --bundle @out@/share/greeter --greetd --user ${user} \
      --session-cmd @out@/bin/hyprland-session --firstboot-sock /run/hull-firstboot.sock
    rc=$?
    [ "$rc" -eq 0 ] && exit 0
    echo "greeter: the screen failed (status $rc); falling back to the text login" >&2
    exec ${greetd}/bin/agreety --cmd @out@/bin/hyprland-session
    SH
    cat > $out/bin/wallpaper <<'SH'
    #!/bin/sh
    # the desktop wallpaper: this same bundle in its wallpaper mode (only the splash chosen in Settings → Appearance,
    # themed, on the background layer behind every window). Started by hyprland.lua; it follows ui-build's
    # /var/lib/ui/theme.json by itself.
    exec ${screenhost}/bin/screenhost --bundle @out@/share/greeter --layer background --hash wallpaper
    SH
    cat > $out/bin/hull-welcome <<'SH'
    #!/bin/sh
    # first run in the user's session (autostart in hyprland.lua): the welcome screen (full screen like the sign-in pages; a window it opens, the sign-in terminal, takes its place), where the user picks and signs in to
    # their assistants. Only on a machine the first-boot screen set up, and only until it has been done once.
    [ -e /var/lib/hull/onboarded ] || exit 0
    [ -e "$HOME/.config/hull/welcomed" ] && exit 0
    # Wait (up to 15 s) for the top bar's layer first: a bar that maps after the full-screen window is drawn over it
    # (seen on img12), one that is already there is hidden by it (img11).
    for _ in $(seq 1 30); do hyprctl layers 2>/dev/null | grep -q 'namespace: bar' && break; sleep 0.5; done
    sleep 1
    exec ${screenhost}/bin/screenhost --bundle @out@/share/greeter --fullscreen --hash welcome
    SH
    sed -i "s|@out@|$out|g; s/^    //" $out/bin/greeter $out/bin/hull-welcome $out/bin/hyprland-session $out/bin/wallpaper
    chmod +x $out/bin/greeter $out/bin/hyprland-session $out/bin/wallpaper $out/bin/hull-welcome
    runHook postInstall
  '';

  dontFixup = true;
  meta.mainProgram = "greeter";
}
