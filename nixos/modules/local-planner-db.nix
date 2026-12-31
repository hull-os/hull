# The planner on its own local Postgres: for the release image (host `vm`), never for the owner's desktop.
#
# Off by default. Nothing here is in effect unless a host sets `hull.localPlannerDatabase.enable = true`, so this
# machine's closure is unchanged and the planner keeps using its own hosted database, set in its data folder
# (docs/iso.md → Data and secrets). When on: a Postgres on a unix socket (no TCP), one role owning one database, and the
# planner service pointed at it by PC_DATABASE_URL, which the app reads before any connection file, so no file on the image can send
# it elsewhere. First start creates the schema (`personal-calendar-db init --no-sources` is idempotent: no event sources are added, so the owner's San Diego venues never reach a new user).
{ config, lib, pkgs, ... }:

let
  cfg = config.hull.localPlannerDatabase;
  planner = pkgs.callPackage ../pkgs/personal-calendar { glasshost = pkgs.callPackage ../pkgs/glasshost { }; };
in
{
  options.hull.localPlannerDatabase = {
    enable = lib.mkEnableOption "the planner on a local Postgres (release image only)";
    user = lib.mkOption {
      type = lib.types.str;
      description = "The user the planner service runs as; the database role has the same name (peer authentication).";
    };
    database = lib.mkOption { type = lib.types.str; default = "calendar"; };
  };

  config = lib.mkIf cfg.enable {
    services.postgresql = {
      enable = true;
      enableTCPIP = false;   # unix socket only
      ensureDatabases = [ cfg.database ];
      ensureUsers = [ { name = cfg.user; ensureDBOwnership = true; } ];
    };
    assertions = [{
      assertion = cfg.database == cfg.user;   # ensureDBOwnership needs the database named like its owner
      message = "hull.localPlannerDatabase: database and user must have the same name (ensureDBOwnership)";
    }];
    systemd.user.services.personal-calendar-server = {
      environment.PC_DATABASE_URL = "postgresql://${cfg.user}@/${cfg.database}?host=/run/postgresql";
      serviceConfig.ExecStartPre = "${planner}/bin/personal-calendar-db init --no-sources";   # the system's Postgres may still be starting: Restart=always retries
    };
  };
}
