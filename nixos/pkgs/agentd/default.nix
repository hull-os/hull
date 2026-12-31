# agentd — the local agent's one gateway: every action it can take, checked against the policy compiled from the map.
#   agentd ls [--json]                 the catalogue: every command, MCP tool and app action, with tier and touches
#   agentd check TOOL [ARG…]           what the gate would decide (run / needs approval / refused); runs nothing
#   agentd call TOOL [ARG…]            run it through the gate (an MCP or app tool takes one JSON object)
#   agentd pending                     requests waiting for the owner's approval
#   agentd approve ID | deny ID        answer one (the owner's; Claude Code is denied `agentd approve`)
#   agentd sh 'COMMAND'                the shell tool: an allowlisted read-only pipeline runs, anything else asks
#   agentd history [-n N] [--json]     what ran through agentd, newest first, with its undo
#   agentd undo [ID | last]            put back what an action did (its declared undo, through the gate)
#   agentd mcp                         the catalogue as an MCP server over stdio, for any harness
#   agentd gate --harness claude|codex|gemini|opencode the PreToolUse hook of Claude Code, Codex, Gemini CLI and OpenCode
#                                      (harness-gate.nix; OpenCode's is opencode-gate.js, a plugin): reads the hook's
#                                      JSON, asks the person for an apply/pay command (Codex: refuses, pointing to
#                                      `agentd call`), refuses never-read paths and self-approval; runs nothing
#   agentd serve                       the daemon (systemd user service agentd; socket $XDG_RUNTIME_DIR/agentd.sock)
#   read/show run, do runs and is logged, apply/pay wait for the owner: a notification that stays (click → Approve /
#   Deny, dismiss = deny), first answer wins, none in 10 minutes = denied; never-read paths and undeclared tools are
#   refused. Audit: ~/.local/state/agentd/audit.jsonl.
#   Source and tests in this folder (python3 -m unittest test_agentd); the build runs the tests.
# tier: do
# tier read: ls, check, pending, history, gate
# see: docs/local-agent.md → agentd as built
{ lib, runCommand, makeWrapper, python3, git, nodejs }:

let
  neverRead = ../../../home/claude/never-read.toml;
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [ ./agentd.py ./test_agentd.py ./opencode-gate.js ];
  };
in
runCommand "agentd" { nativeBuildInputs = [ makeWrapper git nodejs ]; meta.mainProgram = "agentd"; } ''
  mkdir -p $out/lib/agentd $out/bin
  cp ${src}/agentd.py $out/lib/agentd/
  cp ${src}/opencode-gate.js $out/lib/agentd/
  ${python3}/bin/python3 -m py_compile $out/lib/agentd/agentd.py
  # the tests: a made-up map, fake commands and a fake MCP server (nothing real runs)
  # …and every pattern of the real never-read list (home/claude/never-read.toml: patterns and reasons, no secrets;
  # sysbuild exports it beside nixos/, and the tests skip it only if it's missing)
  mkdir -p "$TMPDIR/home" && cp ${src}/*.py ${src}/opencode-gate.js "$TMPDIR"/ && (cd "$TMPDIR" && HOME="$TMPDIR/home" XDG_RUNTIME_DIR="$TMPDIR" \
    ${lib.optionalString (builtins.pathExists neverRead) "AGENTD_NEVER_READ_TOML=${neverRead}"} \
    ${python3}/bin/python3 -m unittest -q test_agentd)
  makeWrapper ${python3}/bin/python3 $out/bin/agentd --add-flags "$out/lib/agentd/agentd.py"
''
