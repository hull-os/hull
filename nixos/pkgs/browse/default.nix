# browse — the file explorer (Chris's fork of Xplorer, public since 2026-12-14): Tauri 2 + React, npm (pnpm until 2026-12-13).
# Built from the `main` branch of ~/src/browse (committed work only); commit, then `sysbuild request`.
# npm packages are fetched one by one (../lib/npm-deps.nix): no hash to update. See docs/apps.md.
#
# Two stages (../lib/rust-deps.nix, shared with the other apps): the Rust dependencies compile once and are reused
# until the Cargo files change; a source change compiles only the app's own crate.
{
  lib, runCommand, zstd, rustPlatform, importNpmLock, nodejs, cargo-tauri, pkg-config,
  wrapGAppsHook3, webkitgtk_4_1, gtk3, libsoup_3, openssl, glib, librsvg, libayatana-appindicator,
  dbus, gst_all_1, sqlite, ffmpeg-headless, fileop, glasshost,
}:

let
  # Build the COMMITTED `main` branch, not the working tree: unfinished edits in the checkout (or another
  # session's branch checked out there) can't break `nixos-rebuild`. Commit to main, then rebuild.
  cleanSrc = builtins.fetchGit (import ../lib/sources.nix).browse;

  pname = "browse";
  version = "1.0.0-alpha.1";
  cargoRoot = "apps/src-tauri";

  buildInputs = [
    webkitgtk_4_1 gtk3 libsoup_3 openssl glib librsvg libayatana-appindicator dbus sqlite
  ] ++ (with gst_all_1; [  # video/audio in previews (WebKitGTK plays media through GStreamer)
    gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad gst-plugins-ugly gst-libav
  ]);

  # two stages: the Rust dependencies compile once and are reused until the Cargo files change (../lib/rust-deps.nix)
  rust = import ../lib/rust-deps.nix { inherit lib rustPlatform zstd; } {
    inherit pname version cargoRoot buildInputs;
    src = cleanSrc;
    nativeBuildInputs = [ cargo-tauri.hook nodejs pkg-config wrapGAppsHook3 ];
    # libgit2-sys 0.17 needs libgit2 1.8.x; nixpkgs' is newer, so build the crate's bundled copy (the cargo setup hook
    # exports LIBGIT2_NO_VENDOR=1); in both stages, so their environments match
    preBuildBoth = "export LIBGIT2_NO_VENDOR=0";
  };
in
rustPlatform.buildRustPackage (finalAttrs: {
  inherit pname version cargoRoot buildInputs;
  src = cleanSrc;

  buildAndTestSubdir = finalAttrs.cargoRoot;
  cargoDeps = rust.cargoDeps;

  # npm packages one by one (../lib/npm-deps.nix): offline when nothing changed, placeholders for other platforms
  npmDeps = import ../lib/npm-deps.nix { inherit lib importNpmLock runCommand; } cleanSrc;

  nativeBuildInputs = [
    cargo-tauri.hook nodejs importNpmLock.npmConfigHook pkg-config wrapGAppsHook3 zstd
  ];

  doCheck = false;
  preBuild = rust.preBuild;

  # The desktop entry Tauri writes can't be a default handler: no MimeType, and Exec doesn't pass the path on.
  # browse opens a folder given as its first argument (main.rs: "folder-opened"), so declare it a folder handler.
  postInstall = ''
    desktop=$out/share/applications/browse.desktop
    sed -i -e 's|^Exec=browse$|Exec=browse %f|' $desktop
    echo 'MimeType=inode/directory;' >> $desktop

    # glass window: the front end, for glasshost (BROWSE_BUNDLE); the hidden Tauri window of the relay loads relay.html from it
    mkdir -p $out/share/browse
    cp -r "$NIX_BUILD_TOP/$sourceRoot/apps/client/dist" $out/share/browse/app

    # browse is also the file chooser apps get through xdg-desktop-portal (src/portal.rs: `browse --portal`)
    mkdir -p $out/share/xdg-desktop-portal/portals $out/share/dbus-1/services
    cat > $out/share/xdg-desktop-portal/portals/browse.portal <<EOF
    [portal]
    DBusName=org.freedesktop.impl.portal.desktop.browse
    Interfaces=org.freedesktop.impl.portal.FileChooser
    EOF
    cat > $out/share/dbus-1/services/org.freedesktop.impl.portal.desktop.browse.service <<EOF
    [D-BUS Service]
    Name=org.freedesktop.impl.portal.desktop.browse
    Exec=$out/bin/browse --portal
    EOF
  '';

  preFixup = ''
    gappsWrapperArgs+=(
      --prefix LD_LIBRARY_PATH : ${lib.makeLibraryPath [ libayatana-appindicator ]}
      # ffmpeg grabs a frame for video thumbnails (operations/video_thumbnail_ops.rs)
      --prefix PATH : ${lib.makeBinPath [ ffmpeg-headless ]}
      # copy / move / rename / delete and undo run through the system's fileop (docs/fileop.md)
      --prefix PATH : ${lib.makeBinPath [ fileop ]}
      # the window is glasshost's (transparent; docs/glasshost.md); this process keeps a hidden window and relays to it.
      # Picker mode (another app's file dialog) and BROWSE_NO_GLASS=1 keep Tauri's own window.
      --set BROWSE_GLASSHOST ${glasshost}/bin/glasshost
      --set BROWSE_BUNDLE $out/share/browse/app
      # WebKitGTK + NVIDIA on Wayland: avoid a blank window
      --set-default WEBKIT_DISABLE_DMABUF_RENDERER 1
    )
  '';

  passthru = { inherit (rust) deps; };

  meta = {
    description = "browse: the file explorer";
    mainProgram = "browse";
    platforms = lib.platforms.linux;
  };
})
