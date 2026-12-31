# First boot of the release image: ~/system becomes a clone of the release repo shipped in the image, so the home links
# (modules/home-links.nix), the build service and `sysbuild update` have a repo. Off by default; hosts/vm.nix turns it on.
# The image builder puts the bare release repo at `source` (task: image builder); until it does, the unit fails loudly
# with "no release repo". Never touches a ~/system that exists. docs/iso.md → Updates → First boot.
{ config, lib, pkgs, ... }:

let
  cfg = config.hull.seedRepo;
  owner = config.hull.owner.name;
  repo = config.hull.homeLinks.repo;
  seed = pkgs.writeShellApplication {
    name = "hull-seed-repo";
    runtimeInputs = [ pkgs.git pkgs.coreutils ];
    text = builtins.readFile ./hull-seed-repo;
  };
in
{
  options.hull.seedRepo = {
    enable = lib.mkEnableOption "cloning the shipped release repo to the user's ~/system at first boot (release image only)";
    source = lib.mkOption { type = lib.types.str; default = "/etc/hull/upstream.git"; description = "The bare release repo in the image."; };
    upstreamUrl = lib.mkOption {
      type = lib.types.str; default = "";
      description = "Where `sysbuild update` fetches releases from; empty keeps the shipped repo (no updates until it is set).";
    };
  };

  config = lib.mkIf cfg.enable {
    systemd.services.hull-seed-repo = {
      description = "First boot: clone the release repo to ${repo}";
      wantedBy = [ "multi-user.target" ];
      after = [ "local-fs.target" ];
      unitConfig.ConditionPathExists = "!${repo}/.git";
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        User = owner;
        ExecStart = "${seed}/bin/hull-seed-repo ${cfg.source} ${repo} ${cfg.upstreamUrl}";
      };
    };
  };
}
