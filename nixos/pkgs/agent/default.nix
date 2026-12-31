# agent — the local agent: conversations with a model (Ollama on this machine, or Groq/Gemini), acting only through agentd
#   agent ask TEXT [-c ID] [-m MODEL]  one turn from the terminal: the reply, and its cards (results, changes, approvals);
#                              -m local | groq | gemini picks who answers (kept for the conversation; private output
#                              always goes to the local model; a cloud one at its limit hands over to the next)
#   agent backends             the models it can use, and whether each is ready (key file, not resting after a 429)
#   agent job ID accept|discard|claude  answer a coding job (the code tool's change, waiting as a diff): commit it onto
#                              the repo's branch (not pushed or built), throw it away, or keep its branch for Claude
#   agent ls                   the conversations, newest first
#   agent show ID              one conversation
#   agent eval [CASE…] [--group G] [--runs N]  the eval: real model and agentd, changes never run (docs/local-agent.md)
#   agent eval --picks                         tool picking only: sample requests against the live catalogue (no model)
#   agent serve                the service (systemd user service agent; socket $XDG_RUNTIME_DIR/agent.sock)
#   Replies carry cards (@chris/ui/agent) for the chat window. Tests run in the build.
#   Its code tool runs OpenCode (bundled here, not on PATH) headless in a git worktree of a project repo, with the
#   conversation's model and everything but reading and editing that worktree denied (agent_code.py).
# see: docs/local-agent.md
# tier: do
# tier read: ls, show, backends, eval
# touches: network
{ lib, runCommand, makeWrapper, python3, git, opencode }:

let
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [ ./agent.py ./agent_code.py ./agent_search.py ./agent_tasks.py ./test_agent_tasks.py ./agent_done.py ./test_agent_done.py ./agent_build.py ./test_agent_build.py ./agent_web.py ./test_agent_web.py ./agent_drives.py ./test_agent_drives.py ./agent_files.py ./test_agent_files.py ./agent_services.py ./test_agent_services.py ./agent_desk.py ./test_agent_desk.py ./agent_cards.py ./test_agent_cards.py ./test_agent_search.py ./ledger.py ./test_agent.py ./test_agent_code.py ./agent_eval.py ./agent_eval_cases.json ./agent_pick_cases.json ./agent_route_cases.json ./test_agent_eval.py ./test_catalogue.json ];
  };
in
runCommand "agent" { nativeBuildInputs = [ makeWrapper git ]; meta.mainProgram = "agent"; } ''
  mkdir -p $out/lib/agent $out/bin "$TMPDIR/home"
  cp ${src}/agent.py ${src}/agent_code.py ${src}/agent_search.py ${src}/agent_tasks.py ${src}/agent_done.py ${src}/agent_build.py ${src}/agent_web.py ${src}/agent_drives.py ${src}/agent_files.py ${src}/agent_services.py ${src}/agent_desk.py ${src}/agent_cards.py ${src}/ledger.py ${src}/agent_eval.py ${src}/agent_eval_cases.json ${src}/agent_pick_cases.json ${src}/agent_route_cases.json $out/lib/agent/
  cp ${src}/*.py ${src}/*.json "$TMPDIR"/ && (cd "$TMPDIR" && HOME="$TMPDIR/home" XDG_RUNTIME_DIR="$TMPDIR" ${python3}/bin/python3 -m unittest -q test_agent test_agent_code test_agent_eval test_agent_tasks test_agent_done test_agent_search test_agent_build test_agent_web test_agent_drives test_agent_files test_agent_services test_agent_desk test_agent_cards)
  makeWrapper ${python3}/bin/python3 $out/bin/agent --add-flags "$out/lib/agent/agent.py" \
    --prefix PATH : ${git}/bin --set AGENT_OPENCODE ${opencode}/bin/opencode
''
