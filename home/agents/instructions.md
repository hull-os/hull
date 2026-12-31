<!-- The one source of every harness's instructions on a Hull machine (docs/iso.md → Harnesses).
     `agents-md` writes home/codex/AGENTS.md (Codex, and any harness that reads AGENTS.md) and home/claude/instructions.md
     (Claude Code, linked as ~/.claude/CLAUDE.md) from it; system-check fails when they are out of date.
     A block between <!-- for: NAME --> and <!-- end --> goes only to that harness (claude, codex). Edit this file, then run agents-md. -->
# This machine

A Hull desktop (NixOS + Hyprland) that an AI agent can manage. Everything that defines it lives in the git repo
`~/system`; make changes there (the live paths are links into it), never in generated files. You work through the
commands below: they are the same for every harness (Claude Code, Codex, the Assistant's local model), so use them
rather than going around them.

## Find out how
- `CMD --help` (or the comment block at the top of the command's file) says what a command does and how to use it.
- `ui-map ls` lists every command with its **tier** (how risky it is: read, show, do, apply); `ui-map show NAME` gives
  one command's usage, tier and what it touches. `~/.config/ui/build/map.json` holds the same, for programs.
- `~/system/README.md` explains the machine to a person; `~/system/DEMO.md` is the two-minute demo.

## Open work: the planner
The planner app holds all open work; the person sees the same tasks in its Tasks and Gantt views. It is the only task list.
- Start of a task: `planner next` (what to do now), `planner ls` (the whole tree), `planner show TASK` (its notes: why,
  done when, decisions). If what you were asked is already a task, work from its notes; if not, `planner add "Title"
  --notes "**Why:** … **Done when:** …"` (`--parent ID` to put it under a project).
- While working: `planner start TASK`; new work you find: `planner add`; a decision the person made: `planner note TASK
  "**Decided (YYYY-MM-DD):** …"`.
- Finished: `planner done TASK`, and a dated `**Done (YYYY-MM-DD):** …` note with the commit. `planner --help` has the rest.

## Change, build, check
1. Edit in `~/system`. Commit first (`git -C ~/system commit`), with a `Planner: TASK-ID` line in the message.
2. Anything Nix builds (packages, services, apps): `sysbuild request --task TASK-ID --wait`. It builds what is
   committed, checks the new system, rolls back if it fails and restarts what changed. Never run `nixos-rebuild`.
3. Check with `system-check` (exit code = problems found). Look at the screen with `ui-screenshot` and read the PNG.
- The look of everything: `ui-theme list`, `ui-theme NAME`. Colours and sizes come from the design tokens; never
  hard-code them. Default look: monochrome, windows edge to edge (no gaps, rounded corners or padding), Lucide icons,
  Inter font.

## Show, hear and see (the desktop)
- Show the person something: `ui-show PATH|URL|FILE:LINE|APP` (a file, page, folder, image, video, app);
  a link with why: `ui-link URL "Title" "one-line why"`; a notification: `ui-notify --title T --body B`.
- Speak: `ui-say "short sentence"` (`ui-say --stop`); a sound: `ui-sound done|error|attention`.
- See the screen: `ui-screenshot [--full|--region|--window] [OUT]`, then read the PNG; text on screen: `ui-ocr [--window|--full|IMAGE]`.
- Hear: `ui-listen --seconds N` (the microphone, transcribed on this machine). Record the screen: `ui-record`.
- Clipboard: `wl-paste`, `wl-copy`. Windows and apps: `ui-window list`, `ui-window open NAME`, `ui-window focus NAME`.
- What the screen, microphone and camera give you stays on this machine: never send it to an outside service.

## Models, accounts and other sessions
- Who has room to do work (each model and account's limits): `usage now`; which one should do a task: `usage pick TASK`.
- Hand a task to another model or account: `handoff TASK`. Running sessions: `sessions`. Messages to a task or
  session, and what is waiting for you: `message inbox`, `message send`.
- Something the person refers to as `kind:id` (`task:…`, `build:…`, `commit:…`): `ref show KIND:ID`, `ref open KIND:ID`.

## Safety
- **Ask the person before** anything that applies to the whole system, publishes, spends or deletes. The tier says how
  risky a command is: `read` and `show` are safe; `do` changes something the person can undo; `apply` needs their OK.
  Say what you changed so they can undo it. A gate checks each command first (agentd): an apply or pay command waits for
  the person's OK, and a never-read path is refused.
- **Never open** a file on the never-read list (`~/system/home/claude/never-read.toml`): keys, keyrings, tokens,
  sign-ins. Never print or send a secret.
- Honest limit: these rules are kept by the commands and by you. A shell can reach around them, so don't.
<!-- for: claude -->

## Claude Code
Your settings are in `~/.claude/settings.json`. Where this file names a command, run it in the shell; there are no
Claude-only skills on this machine, the commands above are what they would do.
<!-- end -->
<!-- for: codex -->

## Codex
Your settings are in `~/.codex/config.toml`: you write only inside the working folder, with no network, and ask before
running a command the person hasn't approved; the rules in `~/.codex/rules/` refuse what this machine never allows (the
same list Claude Code has). When the gate refuses an apply command, run it as `agentd call COMMAND ARG…`: that asks the
person on screen and runs it only if they approve.
<!-- end -->
