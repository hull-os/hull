# The tier gate and the never-read list for Claude Code, on every machine (this desktop and the release image;
# owner, 2026-12-29). docs/local-agent.md → Every harness.
#
# Claude Code runs its own shell, so agentd can't run its commands for it; instead agentd decides before each one:
# a PreToolUse hook (`agentd gate --harness claude`) on every shell command and MCP tool asks the person when the
# command's tier in the system map is apply or pay, and refuses never-read paths and approving an approval. Read, show
# and do are left to Claude Code's own settings. The never-read list also becomes Read()/Edit() deny rules (the file
# tools, without a hook's 0.2 s on every read). These are Claude Code's *managed* settings
# (/etc/claude-code/managed-settings.json): they apply to every session on the machine and a user's own settings can't
# turn them off. Codex gets the same hook as a *managed* hook (/etc/codex/requirements.toml): Codex runs those without
# the per-user trust step its own hooks need (trustStatus "managed"), and a user can't remove it. Codex's hook can
# refuse but not ask, so an apply/pay command is refused with how to run it through `agentd call`, which asks the person.
# Gemini CLI gets it as a hook in its system settings (/etc/gemini-cli/settings.json), refused the same way. OpenCode
# gets it as a plugin loaded from the environment (OPENCODE_CONFIG_CONTENT), refused the same way.
{ config, lib, pkgs, ... }:

let
  agentd = pkgs.callPackage ../pkgs/agentd { };
  neverRead = (builtins.fromTOML (builtins.readFile ../../home/claude/never-read.toml)).path;
  # as ui-map writes them (deny_rules): '**/x' is anchored at the root so it matches in every folder
  rule = p: if lib.hasPrefix "**/" p then "//${p}" else p;
  deny = lib.concatMap (it: [ "Read(${rule it.path})" "Edit(${rule it.path})" ]) neverRead;
  # Codex runs managed hooks from its managed folder
  geminiGate = pkgs.writeShellScript "agentd-gate-gemini" ''
    exec ${agentd}/bin/agentd gate --harness gemini
  '';
  codexGate = pkgs.writeShellScript "agentd-gate" ''
    exec ${agentd}/bin/agentd gate --harness codex
  '';
  # OpenCode's gate is a plugin (nixos/pkgs/agentd/opencode-gate.js) loaded through OPENCODE_CONFIG_CONTENT, which
  # OpenCode reads on top of the user's own opencode.json; the plugin's "tool.execute.before" hook throws on a deny.
  # OpenCode loads a configured plugin path only as a directory (a bare file is refused), so it is a directory with index.js.
  opencodeGate = pkgs.linkFarm "agentd-gate-opencode" [{
    name = "index.js";
    path = pkgs.writeText "agentd-gate-opencode.js"
      (builtins.replaceStrings [ "@AGENTD@" ] [ "${agentd}/bin/agentd" ] (builtins.readFile ../pkgs/agentd/opencode-gate.js));
  }];
in
{
  environment.etc."claude-code/managed-settings.json".text = builtins.toJSON {
    permissions.deny = deny ++ [ "Bash(agentd approve *)" "Bash(nixos-rebuild *)" "Bash(sudo nixos-rebuild *)" ];
    hooks.PreToolUse = [{
      matcher = "Bash|mcp__.*";
      hooks = [{ type = "command"; command = "${agentd}/bin/agentd gate --harness claude"; timeout = 10; }];
    }];
  };

  # Gemini CLI's system settings (/etc/gemini-cli/settings.json): hooks merge across layers, so the user's own settings
  # add to this gate and can't remove it. Its BeforeTool hook can refuse but not ask, like Codex's. Every tool, so the
  # never-read list also covers its file tools.
  environment.etc."gemini-cli/settings.json".text = builtins.toJSON {
    hooks.BeforeTool = [{
      matcher = ".*";
      hooks = [{ name = "agentd-gate"; type = "command"; command = "${geminiGate}"; timeout = 10000; }];
    }];
  };

  environment.variables.OPENCODE_CONFIG_CONTENT = builtins.toJSON { plugin = [ "${opencodeGate}" ]; };

  environment.etc."codex/hooks/agentd-gate".source = codexGate;
  environment.etc."codex/requirements.toml".text = ''
    # Managed by NixOS (nixos/modules/harness-gate.nix): the agentd gate before every tool call. docs/local-agent.md → Every harness.
    [hooks]
    managed_dir = "/etc/codex/hooks"

    [[hooks.PreToolUse]]
    matcher = ".*"

    [[hooks.PreToolUse.hooks]]
    type = "command"
    command = "/etc/codex/hooks/agentd-gate"
    timeout = 10
  '';
}
