# The release image (a VM): the generic desktop for a generic user, the planner on its own local Postgres, and nothing
# of the owner's (no personal apps, drives, keys or accounts). docs/iso.md.
{ config, lib, pkgs, modulesPath, ... }:

{
  # The disk drivers a VM presents (virtio blk/net/gpu, the guest agent): without them the initrd can't find the root disk
  # on QEMU/UTM (found booting the first image, 2026-12-23).
  # (the same list holds the user's layer, docs/iso.md → Updates: present in a release, never changed by an update)
  imports = [ (modulesPath + "/profiles/qemu-guest.nix") ]
    ++ lib.optional (builtins.pathExists ../local/default.nix) ../local/default.nix;

  hull.owner = { name = "hull"; uid = 1000; };
  hull.homeLinks.designSystem = builtins.fetchGit (import ../pkgs/lib/sources.nix).design-system;   # the tokens ui-build renders
  hull.firstboot.enable = true;   # no password until the user makes one on the first-boot screen
  hull.seedRepo.enable = true;   # first boot: ~/system is a clone of the release repo shipped in the image
  hull.homeLinks.enable = true;
  hull.homeLinks.gemini = true;   # Gemini CLI: the same (task e1d45bd9)
  hull.homeLinks.codex = true;   # Codex is one of the harnesses a user can pick in onboarding (docs/iso.md → Harnesses)   # the commands in bin/ and the desktop config, linked from ~/system
  hull.localPlannerDatabase = { enable = true; user = "hull"; database = "hull"; };

  # The same build service as the owner's desktop (queue, checks, switch, rollback, cleanup), building the flake's `vm`
  # host: there is no channel on the image, nixpkgs comes from flake.lock (nixos/pkgs/sysbuild/builder.py → ENGINE).
  systemd.services.sysbuildd.path = [ pkgs.openssh ];   # `sysbuild update` checks the release tag's ssh signature
  systemd.services.sysbuildd.environment = { SYSBUILD_ENGINE = "flake"; SYSBUILD_HOST = "vm"; };

  # A web browser: signing in to Claude Code or Codex opens a link, and the image has no other browser. Chromium, the same
  # engine the agentic browser drives (AB_CHROMIUM). It is the default for web links, so `claude auth login` opens its sign-in
  # page by itself. Saved sign-ins need the keyring unlocked at login: PAM does it with the password made at first boot.
  # Policy (/etc/chromium/policies/managed) keeps first run quiet: open a new tab, not "Continue where you left off", no
  # sign-in or default-browser prompts, no reporting. The flags drop the first-run page and the crash-restore bar.
  environment.systemPackages = [ (pkgs.chromium.override { commandLineArgs = "--no-first-run --no-default-browser-check --disable-session-crashed-bubble"; }) ];
  programs.chromium = {
    enable = true;
    extraOpts = {
      RestoreOnStartup = 5;                 # 5 = open the new tab page
      BrowserSignin = 0;
      SyncDisabled = true;
      DefaultBrowserSettingEnabled = false;
      PromotionalTabsEnabled = false;
      MetricsReportingEnabled = false;
      HideWebStoreIcon = true;
    };
  };
  xdg.mime.defaultApplications = lib.genAttrs [ "text/html" "x-scheme-handler/http" "x-scheme-handler/https" "x-scheme-handler/about" ] (_: "chromium-browser.desktop");
  security.pam.services.greetd.enableGnomeKeyring = true;

  networking.hostName = "hull";
  time.timeZone = lib.mkDefault "UTC";   # onboarding asks
  i18n.defaultLocale = "en_US.UTF-8";

  users.users.hull = {
    isNormalUser = true;
    extraGroups = [ "wheel" "networkmanager" "video" "render" ];
    linger = true;
  };

  # Only the test VM (`nix build .#nixosConfigurations.vm.config.system.build.vm`, docs/iso.md → Testing): it shares the
  # host's store, so nothing big is built; a known password and an autologin console let a test run commands. The shipped
  # image has neither (first-boot onboarding sets the password).
  virtualisation.vmVariant = {
    virtualisation = { memorySize = 6144; cores = 4; diskSize = 16384; };
    users.users.hull.initialPassword = "hull-test";
    security.sudo.wheelNeedsPassword = false;
    services.getty.autologinUser = "hull";
    # The test host shares a folder with the release repo at /tmp/shared (docs/iso.md → Testing); the image has its own.
    hull.seedRepo.source = "/tmp/shared/upstream.git";
  };

  # The key releases are signed with: `sysbuild update` merges only tags that verify against it (docs/iso.md → Updates).
  # It ships here, so a key change itself arrives as a signed update.
  environment.etc."hull/allowed-signers".source = ./allowed-signers;

  nixpkgs.hostPlatform = "x86_64-linux";
  boot.loader.systemd-boot.enable = true;
  boot.loader.efi.canTouchEfiVariables = true;
  fileSystems."/" = { device = "/dev/disk/by-label/nixos"; fsType = "ext4"; };   # replaced by the image builder
  fileSystems."/boot" = { device = "/dev/disk/by-label/ESP"; fsType = "vfat"; };
  hardware.graphics.enable = true;   # virtio-gpu + virgl (docs/iso.md → Supported VM)

  system.stateVersion = "26.11";
}
