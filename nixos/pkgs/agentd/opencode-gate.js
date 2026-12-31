// The tier gate and the never-read list for OpenCode (docs/local-agent.md → Every harness). OpenCode runs its own
// tools, so agentd decides before each one: this plugin asks `agentd gate --harness opencode` and throws when the answer
// is a deny (never-read, an approval, or a command whose tier needs the person: `agentd call` asks them instead).
// The NixOS build fills in @AGENTD@ (nixos/modules/harness-gate.nix) and sets OPENCODE_CONFIG_CONTENT to load it, so a
// user's own opencode.json can't drop it. A gate that fails to run refuses the tool (it never fails open).
import { spawnSync } from "node:child_process";

const AGENTD = "@AGENTD@";

export default {
  id: "agentd-gate",
  setup: async (ctx) => {
    ctx.tool.hook("execute.before", async (event) => {
      const r = spawnSync(AGENTD, ["gate", "--harness", "opencode"], {
        input: JSON.stringify({ tool_name: event.tool, tool_input: event.input || {}, cwd: process.cwd() }),
        encoding: "utf8",
        timeout: 10000,
      });
      if (r.error || r.status !== 0) {
        throw new Error("agentd gate could not run (" + (r.error ? r.error.message : "exit " + r.status) + "): refused");
      }
      const out = (r.stdout || "").trim();
      if (!out) return;   // left to OpenCode's own permissions
      let decision;
      try {
        decision = JSON.parse(out);
      } catch (e) {
        throw new Error("agentd gate sent an unreadable answer: refused");
      }
      if (decision.decision === "deny") throw new Error(decision.reason || "agentd gate: refused");
    });
    return {};
  },
};
