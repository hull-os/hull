# Assistant — the local agent's chat window (Tauri 2 + React), built from the committed `main`
# branch of ~/src/assistant (so unfinished edits can't break a rebuild: commit, then
# `sysbuild request`). It only talks to the agent service (pkgs/agent). docs/local-agent.md → The chat window, apps.md.
{
  lib, rustPlatform, importNpmLock, runCommand, zstd, nodejs, cargo-tauri, pkg-config, wrapGAppsHook3,
  webkitgtk_4_1, gtk3, libsoup_3, openssl, glib, librsvg, glasshost,
}:

let
  src = builtins.fetchGit (import ../lib/sources.nix).assistant;

  # two stages: the Rust dependencies compile once and are reused until the Cargo files change (../lib/rust-deps.nix)
  rust = import ../lib/rust-deps.nix { inherit lib rustPlatform zstd; } {
    pname = "assistant"; version = "0.1.0"; src = src; cargoRoot = "src-tauri";
    buildInputs = [ webkitgtk_4_1 gtk3 libsoup_3 openssl glib librsvg ];
    nativeBuildInputs = [ cargo-tauri.hook nodejs pkg-config wrapGAppsHook3 ];
  };
in
rustPlatform.buildRustPackage rec {
  pname = "assistant";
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

  # The app map (~/system/docs/system-map.md → App maps): the Assistant's declared view (app/src/help.ts),
  # compiled by @chris/ui's ui-map-app and installed where ui-map merges it into the system map. Fails the build if a
  # declaration is invalid.
  postInstall = ''
    (cd "$NIX_BUILD_TOP/source" && node node_modules/@chris/ui/scripts/ui-map-app.mjs \
      --app assistant --src app/src --out "$out/share/ui-map/assistant.json")
  '';

  preFixup = ''
    gappsWrapperArgs+=(
      # WebKitGTK + NVIDIA on Wayland: avoid a blank window
      --set-default WEBKIT_DISABLE_DMABUF_RENDERER 1
    )
  '';

  # The window is glasshost's (a transparent GTK 4 window, docs/glasshost.md; Tauri's cannot paint transparency here):
  # `assistant` runs the same front end there and the Tauri binary becomes `assistant-core`, the `--serve` bridge to the
  # agent service. glasshost is single-instance: a later launch brings the window forward (`--conversation ID` opens it).
  postFixup = ''
    mv $out/bin/assistant $out/bin/assistant-core
    mkdir -p $out/share/assistant
    cp -r "$NIX_BUILD_TOP/source/dist" $out/share/assistant/app
    cat > $out/bin/assistant <<'SH'
    #!/bin/sh
    conv=""
    [ "$1" = "--conversation" ] && conv="$2"
    exec @glasshost@/bin/glasshost --bundle @out@/share/assistant/app --bridge "@out@/bin/assistant-core --serve" \
      --title Assistant --class assistant --size 900x720 --sock assistant.sock \
      --start-cmd open_target --start "$conv" --event open-conversation
    SH
    sed -i "s|@out@|$out|g; s|@glasshost@|${glasshost}|g; s/^    //" $out/bin/assistant
    chmod +x $out/bin/assistant
  '';

  meta = {
    description = "Assistant: the local agent's chat window (conversations, approvals, results, undo)";
    mainProgram = "assistant";
    platforms = lib.platforms.linux;
  };
}
