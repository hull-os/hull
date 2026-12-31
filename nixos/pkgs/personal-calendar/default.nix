# planner (Personal Calendar) — the calendar + tasks app (Tauri 2 + React, Python tools), built from the committed main
# of its own repo (nixos/pkgs/lib/sources.nix). Rebuild after commits there (`sysbuild request`). npm packages: one fetch per package from package-lock.json (importNpmLock, verified by the
# lockfile's integrity), so a lockfile change downloads only what changed and builds work offline otherwise; no
# dependency hash to keep up to date. See ~/system/docs/apps.md.
{
  lib, rustPlatform, importNpmLock, runCommand, zstd, nodejs, cargo-tauri, pkg-config, wrapGAppsHook3,
  makeWrapper, writeShellScript, webkitgtk_4_1, gtk3, libsoup_3, openssl, glib, librsvg,
  libayatana-appindicator, python3, glasshost,
}:

let
  # the committed main, without build output / dependencies (like the other apps: unfinished edits can't break a build)
  checkout = builtins.fetchGit (import ../lib/sources.nix).personal-calendar;
  cleanSrc = lib.cleanSourceWith {
    src = lib.cleanSource checkout;
    filter = path: type:
      let rel = lib.removePrefix (toString checkout + "/") (toString path);
      in !(builtins.elem rel [ "node_modules" "dist" "src-tauri/target" ".claude" ]);
  };

  # requirements.txt
  # two stages: the Rust dependencies compile once and are reused until the Cargo files change (../lib/rust-deps.nix)
  rust = import ../lib/rust-deps.nix { inherit lib rustPlatform zstd; } {
    pname = "personal-calendar"; version = "0.1.0"; src = cleanSrc; cargoRoot = "src-tauri";
    buildInputs = [ webkitgtk_4_1 gtk3 libsoup_3 openssl glib librsvg libayatana-appindicator ];
    nativeBuildInputs = [ cargo-tauri.hook nodejs pkg-config wrapGAppsHook3 makeWrapper ];
  };

  python = python3.withPackages (p: with p; [ httpx beautifulsoup4 psycopg python-dateutil tzdata ]);
in
rustPlatform.buildRustPackage rec {
  pname = "personal-calendar";
  version = "0.1.0";
  src = cleanSrc;

  cargoRoot = "src-tauri";
  buildAndTestSubdir = cargoRoot;
  cargoDeps = rust.cargoDeps;
  preBuild = rust.preBuild;
  passthru.deps = rust.deps;

  npmDeps = import ../lib/npm-deps.nix { inherit lib importNpmLock runCommand; } cleanSrc;

  nativeBuildInputs = [
    cargo-tauri.hook nodejs importNpmLock.npmConfigHook pkg-config wrapGAppsHook3 makeWrapper zstd
  ];
  buildInputs = [ webkitgtk_4_1 gtk3 libsoup_3 openssl glib librsvg libayatana-appindicator ];

  doCheck = false; # the Python tests run from the repo (python -m unittest discover -s tests)

  postInstall = ''
    # the Python tools + schema the app runs (read-only; data goes to ~/.local/share/personal-calendar)
    mkdir -p $out/share/personal-calendar
    cp -r tools db $out/share/personal-calendar/

    # command-line helpers: personal-calendar-db (set-url, init, status) and personal-calendar-sync
    makeWrapper ${python}/bin/python $out/bin/personal-calendar-db \
      --add-flags $out/share/personal-calendar/tools/db.py
    makeWrapper ${python}/bin/python $out/bin/personal-calendar-sync \
      --add-flags $out/share/personal-calendar/tools/sync.py
    # the local API (127.0.0.1:8770) on its own: run by the user service personal-calendar-server (configuration.nix)
    makeWrapper ${python}/bin/python $out/bin/personal-calendar-server \
      --add-flags $out/share/personal-calendar/tools/server.py
  '';

  preFixup = ''
    gappsWrapperArgs+=(
      --set PERSONAL_CALENDAR_ROOT $out/share/personal-calendar
      --set PERSONAL_CALENDAR_PYTHON ${python}/bin/python
      # the API server is the systemd user service personal-calendar-server, not a child of the app
      --set PERSONAL_CALENDAR_EXTERNAL_SERVER 1
      # stable path for the systemd sync timer (store paths change on every rebuild)
      --set PERSONAL_CALENDAR_SYNC /run/current-system/sw/bin/personal-calendar-sync
      # the tray's "Open" starts the window through the launcher script (glasshost)
      --set PERSONAL_CALENDAR_WINDOW $out/bin/personal-calendar
      --prefix LD_LIBRARY_PATH : ${lib.makeLibraryPath [ libayatana-appindicator ]}
      # WebKitGTK + NVIDIA on Wayland: avoid a blank window
      --set-default WEBKIT_DISABLE_DMABUF_RENDERER 1
    )
  '';

  # The window is NOT Tauri's (a transparent GTK 3 webview paints half a page here): `personal-calendar` runs the same
  # front end in glasshost (a transparent GTK 4 window, docs/glasshost.md). The Tauri binary becomes
  # `personal-calendar-core`: the tray, reminders and server watchdog, with no window (started at login with --minimized).
  postFixup = ''
    mv $out/bin/personal-calendar $out/bin/personal-calendar-core
    cp -r "$NIX_BUILD_TOP/$sourceRoot/dist" $out/share/personal-calendar/app
    cat > $out/bin/personal-calendar <<'SH'
    #!/bin/sh
    # the daemon (login autostart); anything else opens the window, at a place if asked:
    #   personal-calendar [--open TAB] [--task ID]     (ui-window open planner ..., doors.toml)
    case "$1" in
      --minimized) exec @out@/bin/personal-calendar-core "$@" ;;
    esac
    tab=""; task=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --open) tab="$2"; shift ;;
        --task) task="$2"; shift ;;
      esac
      shift
    done
    [ -n "$task" ] && [ -z "$tab" ] && tab=gantt
    start=""
    if [ -n "$tab" ] || [ -n "$task" ]; then
      t=null; [ -n "$tab" ] && t="\"$tab\""
      k=null; [ -n "$task" ] && k="\"$task\""
      start="{\"tab\":$t,\"task\":$k}"
    fi
    exec @glasshost@/bin/glasshost --bundle @out@/share/personal-calendar/app \
      --title planner --class personal-calendar --size 1400x900 --sock planner.sock \
      --start-cmd open_target --start-json --event open-at --start "$start"
    SH
    sed -i "s|@out@|$out|g; s|@glasshost@|${glasshost}|g; s/^    //" $out/bin/personal-calendar
    chmod +x $out/bin/personal-calendar
  '';

  meta = {
    description = "Personal Calendar: San Diego event calendars + personal events, in one tray app";
    mainProgram = "personal-calendar";
    platforms = lib.platforms.linux;
  };
}
