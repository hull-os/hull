{ config, lib, pkgs, ... }:

let
  browse = pkgs.callPackage ../pkgs/browse { inherit fileop; glasshost = pkgs.callPackage ../pkgs/glasshost { }; };  # also the file-chooser portal (xdg.portal below)
  fileop = pkgs.callPackage ../pkgs/fileop { };  # file operations with undo, for Browse and agents (docs/fileop.md)
  cursors = pkgs.callPackage ../pkgs/cursors { };  # plain-dark / plain-light, on the system icon path
  sysbuild = pkgs.callPackage ../pkgs/sysbuild { };  # the build service's daemon (below)
in
{
  imports = [ ./local-planner-db.nix ./home-links.nix ./seed-system-repo ./firstboot.nix ./harness-gate.nix ];  # off here: the release image's planner database

  options.hull.owner = {
    name = lib.mkOption { type = lib.types.str; description = "The one person this desktop belongs to: their account runs the agent and the planner, and only they may use the build service."; };
    uid = lib.mkOption { type = lib.types.int; description = "Their numeric user id."; };
  };
  options.hull.webApps = lib.mkOption {
    type = lib.types.listOf lib.types.attrs;
    default = [ ];
    description = "Hosted web pages as their own desktop apps (pkgs/webapp): each { cls, name, url, comment, glass }.";
  };

  config = {


  # Networking
  networking.networkmanager.enable = true;



  security.sudo.wheelNeedsPassword = false;

  # planner's local API (127.0.0.1:8770) as its own service: the app, agents (`planner`) and Job Search use it whether
  # or not the app is open. Restarted on every rebuild by the activation script below, so it never serves old code.
  # Logs: journalctl --user -u personal-calendar-server. docs/apps.md → planner.
  systemd.user.services.personal-calendar-server = {
    unitConfig.ConditionUser = config.hull.owner.name;   # the owner's only: not the login screen's `greeter` user
    description = "planner local API (personal-calendar tools/server.py)";
    wantedBy = [ "default.target" ];
    serviceConfig = {
      ExecStart = "${pkgs.callPackage ../pkgs/personal-calendar { glasshost = pkgs.callPackage ../pkgs/glasshost { }; }}/bin/personal-calendar-server";
      Restart = "always";
      RestartSec = 5;
      KillMode = "process";  # a sync the server started finishes on its own
    };
  };
  # agentd-root: the agent's only way to root (docs/system-admin.md → agentd-root). Runs sys-partition, sys-format and
  # sys-service from the store, for the owner's agentd only (socket mode 600 + caller checks), dry run first.
  systemd.sockets.agentd-root = {
    description = "agentd-root socket (the owner's only)";
    wantedBy = [ "sockets.target" ];
    listenStreams = [ "/run/agentd-root.sock" ];
    socketConfig = { SocketUser = config.hull.owner.name; SocketGroup = "root"; SocketMode = "0600"; };
  };
  systemd.services.agentd-root = {
    description = "agentd-root: declared system-admin commands as root, for agentd";
    requires = [ "agentd-root.socket" ];
    serviceConfig = {
      ExecStart = "${pkgs.callPackage ../pkgs/agentd-root { }}/bin/agentd-root --owner-uid ${toString config.hull.owner.uid} --commands ${pkgs.callPackage ../pkgs/sysadmin { }}/bin";
      ProtectHome = true;
      PrivateTmp = true;
      NoNewPrivileges = true;
    };
  };

  # the local agent's gateway (docs/local-agent.md → agentd as built): every action it can take, gated by the map
  systemd.user.services.agentd = {
    unitConfig.ConditionUser = config.hull.owner.name;   # the owner's only: not the login screen's `greeter` user
    description = "agentd: the local agent's gateway (catalogue + policy from the system map)";
    wantedBy = [ "default.target" ];
    serviceConfig = {
      ExecStart = "${pkgs.callPackage ../pkgs/agentd { }}/bin/agentd serve";
      Restart = "always";
      RestartSec = 5;
    };
  };
  # the local agent (docs/local-agent.md → The agent service): conversations with Ollama, acting only through agentd
  systemd.user.services.agent = {
    unitConfig.ConditionUser = config.hull.owner.name;   # the owner's only: not the login screen's `greeter` user
    description = "agent: the local agent's conversations (model via Ollama, tools via agentd)";
    wantedBy = [ "default.target" ];
    after = [ "agentd.service" ];
    # what the commands it runs itself need (planner, handoff, usage are Python; handoff → claude-session → tmux, jq;
    # ui-notify): without python3 here `planner add` from Hand to Claude failed with "env: python3: not found"
    path = with pkgs; [ python3 bash coreutils gnugrep gnused jq tmux procps libnotify ];
    serviceConfig = {
      ExecStart = "${pkgs.callPackage ../pkgs/agent { }}/bin/agent serve";
      Restart = "always";
      RestartSec = 5;
    };
  };
  # the voice service (docs/ui-library.md → Voice): push-to-talk → whisper on the GPU, replies spoken sentence by sentence
  # (Kokoro kept loaded); the Assistant's Conversation mode talks to it on $XDG_RUNTIME_DIR/voice.sock
  systemd.user.services.ui-voiced = {
    unitConfig.ConditionUser = config.hull.owner.name;   # the owner's only: not the login screen's `greeter` user
    description = "ui-voiced: speech in (whisper) and out (Kokoro) for the Assistant";
    wantedBy = [ "default.target" ];
    after = [ "pipewire.service" ];
    path = with pkgs; [ python3 pipewire wireplumber whisper-cpp-vulkan ];
    serviceConfig = {
      ExecStart = "%h/.config/ui/components/ui-voiced serve";
      Restart = "always";
      RestartSec = 5;
    };
  };
  # the hand-off runner (docs/orchestration.md → 5): every 5 minutes, a task assigned to one model or account
  # (opencode:gemini-3.8-flash, claude:cli:ACCOUNT, …) whose scheduled start has come is handed to it (`handoff run`)
  systemd.user.services.handoff-runner = {
    unitConfig.ConditionUser = config.hull.owner.name;   # the owner's only: not the login screen's `greeter` user
    description = "handoff run: start tasks assigned to a model when their scheduled start comes";
    after = [ "agent.service" "personal-calendar-server.service" ];
    path = with pkgs; [ python3 bash coreutils gnugrep gnused jq tmux procps libnotify git hyprland wtype ];
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "%h/system/bin/handoff run";
      SuccessExitStatus = [ 1 ];   # 1 = a task had to wait or a delivery failed: said in its planner note
    };
  };
  systemd.user.timers.handoff-runner = {
    unitConfig.ConditionUser = config.hull.owner.name;   # the owner's only: not the login screen's `greeter` user
    description = "handoff run every 5 minutes";
    wantedBy = [ "timers.target" ];
    timerConfig = { OnBootSec = "3min"; OnUnitActiveSec = "5min"; };
  };
  # the message inbox's pass (docs/orchestration.md → Session registry, stage 4): every minute, a queued message whose
  # thread is idle again (or whose keys were lost) is delivered; with an empty inbox it reads nothing (`message deliver`)
  systemd.user.services.message-deliver = {
    unitConfig.ConditionUser = config.hull.owner.name;   # the owner's only: not the login screen's `greeter` user
    description = "message deliver: type queued messages into the threads that can take them";
    path = with pkgs; [ python3 bash coreutils gnugrep gnused jq tmux procps libnotify git hyprland wtype ];
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "%h/system/bin/message deliver";
    };
  };
  systemd.user.timers.message-deliver = {
    unitConfig.ConditionUser = config.hull.owner.name;   # the owner's only: not the login screen's `greeter` user
    description = "message deliver every minute";
    wantedBy = [ "timers.target" ];
    timerConfig = { OnBootSec = "2min"; OnUnitActiveSec = "1min"; };
  };
  system.userActivationScripts.personal-calendar-server = ''
    ${pkgs.systemd}/bin/systemctl --user daemon-reload || true
    ${pkgs.systemd}/bin/systemctl --user restart personal-calendar-server.service || true
  '';

  # Login: greetd with our own greeter (docs/greeter.md), the default since 2026-12-21. Since 2026-12-21 there is no
  # autologin: the greeter asks for the password at boot and after a log out. If the screen breaks, the greeter command
  # falls back to agreety (text login); Ctrl+Alt+F2 always works. The old SDDM setup stays as a boot-menu entry
  # ("sddm") in case the greeter ever fails on this hardware; it asks for the password too.
  services.greetd = let
    screenhost = pkgs.callPackage ../pkgs/screenhost { };
    greeter = pkgs.callPackage ../pkgs/greeter { inherit screenhost; user = config.hull.owner.name; };
  in {
    enable = true;
    settings = {
      default_session.command = "${greeter}/bin/greeter";  # runs as user greeter (the module creates it)
    };
  };
  specialisation.sddm.configuration = {
    services.greetd.enable = lib.mkForce false;
    services.displayManager.sddm.enable = true;
    services.displayManager.sddm.wayland.enable = true;
  };

  # Hyprland
  programs.hyprland = {
    enable = true;
    withUWSM = true;
    xwayland.enable = true;
  };

  services.displayManager.defaultSession = "hyprland-uwsm";

  # NVIDIA RTX 2080 SUPER
  nixpkgs.config.allowUnfree = true;

  # Run prebuilt Linux binaries that apps download themselves (e.g. Claude Desktop fetches its
  # own Claude Code binary). Without this NixOS refuses them: "Could not start dynamically
  # linked executable".
  programs.nix-ld.enable = true;


  # sysbuild (docs/system-service.md): one queue for builds, upgrades, rollbacks and cleanup. Only the owner's uid
  # may use its socket (checked by the daemon); `sysbuild` (~/system/bin) is the command. Builds ~/system's committed
  # HEAD. Not restarted by a switch (it may be the one switching): it restarts itself after a job if its code changed.
  systemd.services.sysbuildd = {
    description = "sysbuild: one queue for system builds, upgrades, rollbacks and cleanup";
    wantedBy = [ "multi-user.target" ];
    serviceConfig = {
      ExecStart = "${sysbuild}/bin/sysbuildd --socket /run/sysbuild/sysbuild.sock"
        + " --state /var/lib/sysbuild --status-file /run/sysbuild/status.json --owner ${config.hull.owner.name} --owner-uid ${toString config.hull.owner.uid} --executor nix";
      RuntimeDirectory = "sysbuild";
      RuntimeDirectoryMode = "0755";
      StateDirectory = "sysbuild";
      Restart = "always";
    };
    # nix, git + planner (as the owner), runuser; the watch: smartctl, notify-send; cleanup: cargo-sweep
    path = [ config.nix.package pkgs.git pkgs.util-linux pkgs.python3 pkgs.smartmontools pkgs.libnotify pkgs.cargo-sweep ];
    environment.SYSBUILD_OWNER = config.hull.owner.name;
    restartIfChanged = false;
  };
  # Weekly cleanup through the queue (never during a build): the rule is in nixos/pkgs/sysbuild/cleanup.py (newest 10
  # generations + one per day for 14 days + current/booted; days dropped under 15 % free). Replaces nix.gc (2026-12-13).
  systemd.services.sysbuild-cleanup = {
    description = "sysbuild: ask for the weekly cleanup";
    requires = [ "sysbuildd.service" ];
    after = [ "sysbuildd.service" ];
    serviceConfig = { Type = "oneshot"; ExecStart = "${sysbuild}/bin/sysbuild-tick cleanup"; };
  };
  systemd.timers.sysbuild-cleanup = {
    wantedBy = [ "timers.target" ];
    timerConfig = { OnCalendar = "weekly"; Persistent = true; RandomizedDelaySec = "1h"; };
  };

  # Bluetooth (Intel adapter on the Wi-Fi card). Pair/connect in Settings → Bluetooth & Devices (bar icon).

  # Compressed swap in RAM (no disk): under memory pressure, idle app memory is compressed (~3:1) instead of
  # something being killed. Costs nothing until used; 50% is a cap, not a reservation. Model files (Ollama)
  # are file-backed and never go here. See docs/nixos.md.
  zramSwap = { enable = true; memoryPercent = 50; };
  # Prefer compressing idle app memory over dropping disk cache (kernel docs: >100 for in-RAM swap);
  # read one page at a time from zram (readahead only helps disks).
  boot.kernel.sysctl = { "vm.swappiness" = 180; "vm.page-cluster" = 0; };

  # Local LLM (Ollama, localhost:11434) for the Application Harness pipeline (triage, drafts) and the local agent
  # (qwen3:8b; docs/local-agent.md). Vulkan measured 2026-12-17: ~60 tokens/s, the whole model on the GPU.
  # Vulkan build: prebuilt in the binary cache and runs on the GPU; ollama-cuda would compile CUDA from source.
  # Where the models live and their owner are per machine (the host file).
  services.ollama = {
    enable = true;
    package = pkgs.ollama-vulkan;
    # Smaller working memory, so qwen3:8b fits the 8 GB card beside the desktop (2026-12-23: 6.6 GB, a third of it
    # on the CPU, 7-10 tokens/s): flash attention, and the KV cache in 8 bits (1 GB -> ~0.5 GB at 8k context).
    environmentVariables = { OLLAMA_FLASH_ATTENTION = "1"; OLLAMA_KV_CACHE_TYPE = "q8_0"; };
  };

  hardware.bluetooth = {
    enable = true;
    powerOnBoot = true;
    # keep devices found by a scan for 5 min (default 30 s), so "Pair" in Settings still finds them
    settings.General.TemporaryTimeout = 300;
  };

  # Local LLM (Ollama, localhost:11434) for the Application Harness pipeline (triage, drafts) and the local agent
  # (qwen3:8b; docs/local-agent.md). Vulkan measured 2026-12-17: ~60 tokens/s, the whole model on the GPU.
  # Vulkan build: prebuilt in the binary cache and runs on the GPU; ollama-cuda would compile CUDA from source.

  # Audio
  services.pipewire = {
    enable = true;
    pulse.enable = true;
    alsa.enable = true;
  };
  security.rtkit.enable = true;

  # Desktop integration
  xdg.portal.enable = true;
  xdg.portal.extraPortals = [ pkgs.xdg-desktop-portal-hyprland browse ];
  # Route the Secret portal to gnome-keyring. Chrome gets its password-encryption key through it; without
  # this route Chrome can't save passwords or show synced ones (Local State: os_crypt.portal.prev_init_success=false).
  xdg.portal.config.hyprland = {
    default = [ "hyprland" "gtk" ];
    "org.freedesktop.impl.portal.Secret" = [ "gnome-keyring" ];
    # Apps' Open/Save dialogs are browse (`browse --portal`, docs/apps.md); gtk's dialog if browse can't start.
    "org.freedesktop.impl.portal.FileChooser" = [ "browse" "gtk" ];
  };

  # Folders open in browse (otherwise VS Code wins, its desktop entry claims inode/directory too).
  # Written to /etc/xdg/mimeapps.list; a folder entry in ~/.config/mimeapps.list would override it.
  xdg.mime.defaultApplications."inode/directory" = "browse.desktop";

  # Mount/eject without a password (udisksctl; browse's "Mount and open") and drive health (SMART) for browse's drive pages.
  services.udisks2.enable = true;

  # Development tools
  # ui-gtk-python: Python + GTK 4 + gtk4-layer-shell (+ WebKitGTK 6) for desktop popups and the top bar
  # (ui/apps/snip-preview, ui/apps/bar).
  # gtk4-layer-shell must load before libwayland-client, hence LD_PRELOAD.
  # app maps installed by packages (share/ui-map/<app>.json) appear under /run/current-system/sw/share/ui-map, where
  # ui-map merges them into the system map (docs/system-map.md → App maps)
  environment.pathsToLink = [ "/share/ui-map" ];

  environment.systemPackages = with pkgs; [
    cursors
    (writeShellScriptBin "ui-gtk-python" ''
      export GI_TYPELIB_PATH=${lib.makeSearchPath "lib/girepository-1.0" [ gtk4 gtk4-layer-shell glib.out pango.out gdk-pixbuf graphene harfbuzz gobject-introspection webkitgtk_6_0 libsoup_3 ]}''${GI_TYPELIB_PATH:+:$GI_TYPELIB_PATH}
      export LD_PRELOAD=${gtk4-layer-shell}/lib/libgtk4-layer-shell.so''${LD_PRELOAD:+:$LD_PRELOAD}
      exec ${python3.withPackages (p: [ p.pygobject3 ])}/bin/python3 "$@"
    '')
    fileop  # copy / move / trash with undo, one shared history (docs/fileop.md)
    smartmontools  # smartctl (ui-drives); smartd is services.smartd
    git
    gh
    fuzzel
    wtype
    wl-clipboard
    hyprsunset   # night light (Settings -> Display)
    mako
    libnotify
    grim
    slurp
    imv
    mpv
    playerctl
    tesseract
    wf-recorder
    (callPackage ../pkgs/sysadmin { })  # sys-disks, sys-mount, sys-service, sys-partition, sys-format; docs/system-admin.md
    (callPackage ../pkgs/agentd { })  # agentd: the local agent's gateway (CLI + MCP front); docs/local-agent.md
    (callPackage ../pkgs/agent { })  # agent: the local agent (conversations; agent ask / ls / show); docs/local-agent.md
    (callPackage ../pkgs/obs-mcp { })  # obs-mcp (Claude's OBS tools) + obs-ctl (bar record button); docs/obs.md
    (callPackage ../pkgs/webapp { apps = config.hull.webApps; })  # webapp: hosted pages as their own apps; docs/apps.md → Web apps
    (callPackage ../pkgs/screenhost { })  # screenhost: full-screen host for the login greeter and onboarding screens; docs/screenhost.md
    (callPackage ../pkgs/greeter { screenhost = callPackage ../pkgs/screenhost { }; user = config.hull.owner.name; })  # greeter bundle; its `wallpaper` command draws the chosen splash behind the desktop; docs/greeter.md
    whisper-cpp-vulkan  # GPU (Vulkan, prebuilt in the cache; CUDA would compile from source): ~0.2 s encode vs ~13 s on the CPU
    espeak-ng
    imagemagick
    claude-code  # the CLI behind the persistent thread (claude-session); was only ever a temporary `nix shell`
    (callPackage ../pkgs/personal-calendar { glasshost = callPackage ../pkgs/glasshost { }; })  # planner, built from ~/src/personal-calendar (see docs/apps.md)
    browse  # file explorer, built from ~/src/browse (see docs/apps.md)
    (callPackage ../pkgs/settings { glasshost = callPackage ../pkgs/glasshost { }; })  # settings app, built from ~/src/settings (see docs/settings-app.md)
    (callPackage ../pkgs/assistant { glasshost = callPackage ../pkgs/glasshost { }; })  # the local agent's chat window, built from ~/src/assistant (docs/local-agent.md)
    kitty
    waybar
    curl
    wget
    vim
    neovim
    tmux
    htop
    btop
    ripgrep
    fd
    jq
    tree
    unzip
    zip
    gcc
    gnumake
    pkg-config
    rustup
    mold         # fast linker for cargo dev builds (linker for dev builds: home/cargo/config.toml)
    nodejs
    python3
    uv
    libsecret    # secret-tool: the agentic browser keeps its vault key in gnome-keyring
    ffmpeg       # Remotion renders, audio staging, frames -> MP4
    go
    clang
    cmake
  ];

  # Fonts and icons
  fonts.packages = with pkgs; [
    inter                    # clean UI text
    lucide                   # bar icons (monochrome line set)
  ];
  fonts.fontconfig.defaultFonts.sansSerif = [ "Inter" ];

  # Custom Hyprland plugin: Chrome-style trapezoid tabs for window groups
  # (source in ../pkgs/hyprtabs; rebuilt automatically against the installed Hyprland)
  environment.etc."hypr/plugins/libhyprtabs.so".source =
    "${pkgs.callPackage ../pkgs/hyprtabs/default.nix { }}/lib/libhyprtabs.so";
  # hyprsnip: right-drag anywhere → selection box → copy / save menu (../pkgs/hyprsnip, ui/apps/snip)
  environment.etc."hypr/plugins/libhyprsnip.so".source =
    "${pkgs.callPackage ../pkgs/hyprsnip/default.nix { }}/lib/libhyprsnip.so";

  # Electron apps (VS Code, GitHub Desktop) run natively on Wayland
  environment.sessionVariables.NIXOS_OZONE_WL = "1";
  # Credential storage for GitHub Desktop / VS Code sign-in
  services.gnome.gnome-keyring.enable = true;
  services.dbus.packages = [ pkgs.gcr_4 ];  # password prompter (creating/unlocking keyrings)

  # ~/.local/bin on PATH (system-check, ui-build, ui-*, claude-session, …)
  environment.localBinInPath = true;

  # Python runtime for offline text-to-speech (Kokoro via ~/.local/share/ui-voice/venv).
  # Linked into /etc so it can't be garbage-collected out from under the venv.
  environment.etc."ui/voice-python".source =
    pkgs.python3.withPackages (p: [ p.onnxruntime p.soundfile p.numpy ]);

  # Enable flakes and modern Nix commands
  nix.settings.experimental-features = [ "nix-command" "flakes" ];

  # Keep the ~100 GB root partition from filling up (docs/storage.md).
  # Weekly: delete system versions older than 14 days, then garbage-collect the store.
  # old generations and garbage: sysbuild's weekly cleanup (systemd.services.sysbuild-cleanup above), not nix.gc
  # Deduplicate identical store files: new ones as they're added, plus a weekly pass over the rest.
  nix.settings.auto-optimise-store = true;
  # Keep what rebuilding the current system needs (build tools, the apps' npm/pnpm/cargo downloads) when cleaning up:
  # only what can never be needed again is deleted, so an app rebuild downloads just what changed. On a slow Wi-Fi
  # this is most of a build (2026-12-13: a cleanup had removed them; the next planner build fetched 447 paths and hung).
  # Costs disk (the build inputs of the generations kept; sysbuild's cleanup still drops old generations).
  nix.settings.keep-outputs = true;
  nix.settings.keep-derivations = true;
  nix.optimise = { automatic = true; dates = [ "weekly" ]; };
  # Claude Code scratchpads/temp: delete anything untouched for 3 days (checked daily by systemd-tmpfiles-clean).
  # (and /var/lib/ui: the theme the login screen follows, written by ui-build; the comment at the greetd specialisation)
  systemd.tmpfiles.rules = [ "e /tmp/claude-${toString config.hull.owner.uid} - - - 3d" "d /var/lib/ui 0755 ${config.hull.owner.name} users -" ];

  system.stateVersion = "26.11";
  };
}
