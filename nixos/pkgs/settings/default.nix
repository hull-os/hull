# Settings — this desktop's live OS settings app (Tauri 2 + React), built from the committed `main`
# branch of ~/src/settings (so unfinished edits can't break a rebuild: commit, then
# `sudo nixos-rebuild switch`). npm packages are fetched one by one (no hash to update). See ~/system/docs/settings-app.md and apps.md.
{
  lib, rustPlatform, importNpmLock, runCommand, zstd, nodejs, cargo-tauri, pkg-config, wrapGAppsHook3,
  webkitgtk_4_1, gtk3, libsoup_3, openssl, glib, librsvg, glasshost,
}:

let
  src = builtins.fetchGit (import ../lib/sources.nix).settings;

  # two stages: the Rust dependencies compile once and are reused until the Cargo files change (../lib/rust-deps.nix)
  rust = import ../lib/rust-deps.nix { inherit lib rustPlatform zstd; } {
    pname = "settings"; version = "0.1.0"; src = src; cargoRoot = "src-tauri";
    buildInputs = [ webkitgtk_4_1 gtk3 libsoup_3 openssl glib librsvg ];
    nativeBuildInputs = [ cargo-tauri.hook nodejs pkg-config wrapGAppsHook3 ];
  };
in
rustPlatform.buildRustPackage rec {
  pname = "settings";
  version = "0.1.0";
  inherit src;

  cargoRoot = "src-tauri";
  buildAndTestSubdir = cargoRoot;
  cargoDeps = rust.cargoDeps;
  preBuild = rust.preBuild;
  passthru.deps = rust.deps;

  # npm packages one by one (../lib/npm-deps.nix): offline when nothing changed; no dependency hash to keep
  npmDeps = import ../lib/npm-deps.nix { inherit lib importNpmLock runCommand; } src;

  nativeBuildInputs = [ cargo-tauri.hook nodejs importNpmLock.npmConfigHook pkg-config wrapGAppsHook3 zstd ];
  buildInputs = [ webkitgtk_4_1 gtk3 libsoup_3 openssl glib librsvg ];

  doCheck = false;

  # The app map (~/system/docs/system-map.md → App maps): Settings' declared views and actions (app/src/help.ts),
  # compiled by @chris/ui's ui-map-app and installed where ui-map merges it into the system map. Fails the build if a
  # declaration is invalid.
  postInstall = ''
    (cd "$NIX_BUILD_TOP/source" && node node_modules/@chris/ui/scripts/ui-map-app.mjs \
      --app settings --src app/src --out "$out/share/ui-map/settings.json")
  '';

  preFixup = ''
    gappsWrapperArgs+=(
      # WebKitGTK + NVIDIA on Wayland: avoid a blank window
      --set-default WEBKIT_DISABLE_DMABUF_RENDERER 1
    )
  '';

  # The window is NOT Tauri's (a transparent GTK 3 webview paints half a page here): `settings` runs the same front end
  # in glasshost (a transparent GTK 4 window, docs/glasshost.md) and the Tauri binary becomes `settings-core`, the
  # long-running bridge (`--serve`) and the command-line doors (`--invoke`, `--dump`, `--do`, `--hypr`).
  postFixup = ''
    mv $out/bin/settings $out/bin/settings-core
    mkdir -p $out/share/settings
    cp -r "$NIX_BUILD_TOP/source/dist" $out/share/settings/app
    cat > $out/bin/settings <<'SH'
    #!/bin/sh
    case "$1" in
      --invoke|--dump|--do|--hypr|--serve) exec @out@/bin/settings-core "$@" ;;
    esac
    page=""
    [ "$1" = "--page" ] && page="$2"
    exec @glasshost@/bin/glasshost --bundle @out@/share/settings/app --bridge "@out@/bin/settings-core --serve" \
      --title Settings --class settings --size 980x680 --sock settings.sock --start "$page"
    SH
    sed -i "s|@out@|$out|g; s|@glasshost@|${glasshost}|g; s/^    //" $out/bin/settings
    chmod +x $out/bin/settings
  '';

  meta = {
    description = "Settings: live system settings (theme, audio, input, Bluetooth, network) for this desktop";
    mainProgram = "settings";
    platforms = lib.platforms.linux;
  };
}
