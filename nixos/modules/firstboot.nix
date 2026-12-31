# First-boot onboarding's one privileged step: the user's password. The release image has no password until the user
# makes one on the first-boot screen (docs/iso.md → First boot). The screen (the greeter bundle, user `greeter`) writes
# one JSON line to /run/hull-firstboot.sock; a root helper sets the password and marks the machine onboarded. Until
# then the socket exists; after, it doesn't (it is stopped as soon as the flag appears) (so the login screen shows the normal login). Off by default (the owner's
# desktop has its password already); hosts/vm.nix turns it on.
{ config, lib, pkgs, ... }:

let
  cfg = config.hull.firstboot;
  owner = config.hull.owner.name;
  flag = "/var/lib/hull/onboarded";
  helper = pkgs.callPackage ../pkgs/firstboot { };
in
{
  options.hull.firstboot.enable = lib.mkEnableOption "first-boot onboarding: the user makes their own password on the first-boot screen";

  config = lib.mkIf cfg.enable {
    systemd.tmpfiles.rules = [ "d /var/lib/hull 0755 root root -" ];
    systemd.sockets.hull-firstboot = {
      description = "First-boot onboarding: set the user's password";
      wantedBy = [ "sockets.target" ];
      unitConfig.ConditionPathExists = "!${flag}";
      socketConfig = {
        ListenStream = "/run/hull-firstboot.sock";
        SocketMode = "0660";
        SocketUser = "root";
        SocketGroup = "greeter";
        Accept = true;
        RemoveOnStop = true;
        MaxConnections = 4;
      };
    };
    # once the helper has written the flag, stop listening (the socket file goes away, and the login screen is the normal login).
    # The short wait lets the helper's own reply reach the screen first: stopping the socket stops the request in flight.
    systemd.paths.hull-firstboot-done = {
      description = "First-boot onboarding: done once the machine is marked onboarded";
      wantedBy = [ "multi-user.target" ];
      pathConfig.PathExists = flag;
    };
    systemd.services.hull-firstboot-done = {
      description = "First-boot onboarding: stop listening";
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${pkgs.runtimeShell} -c '${pkgs.coreutils}/bin/sleep 3; ${config.systemd.package}/bin/systemctl stop hull-firstboot.socket hull-firstboot-done.path'";
      };
    };
    systemd.services."hull-firstboot@" = {
      description = "First-boot onboarding request";
      serviceConfig = {
        ExecStart = "${helper}/bin/hull-firstboot --user ${owner} --flag ${flag}";
        StandardInput = "socket";
        StandardOutput = "socket";
        TimeoutStartSec = 60;
        # the helper only runs chpasswd and writes the flag
        NoNewPrivileges = true;
        ProtectHome = true;
        PrivateTmp = true;
      };
    };
  };
}
