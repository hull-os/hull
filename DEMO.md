# The two-minute demo

What it shows: you ask in plain words, the assistant says what it will do, you approve, it happens, and you can undo it.
Start with the welcome window's last step, or open the assistant from the top bar. Use any assistant: Claude Code,
Codex or the local one (the local one is slow without a graphics card; it is fine for the first and third asks).

## 1. A change that asks first (about 40 s)

Say: **"Make the top bar a bit taller."**

You should see: the assistant says it will edit the bar's settings and asks you to approve, because rebuilding is a
tier `apply` action. Approve. The bar grows. Say what a *generation* is: this change is now a numbered, named step the
machine can go back to.

## 2. A change that does not ask (about 20 s)

Say: **"Switch to a light theme in the evening."**

You should see: the theme changes at once, and the assistant says what it did and how to put it back. Changes that can
be put back run without asking; the ones that cannot, ask. That split is the point.

## 3. The shared planner (about 20 s)

Say: **"Open the planner and add a task for tomorrow."**

You should see: the planner opens with the new task. The planner is the one task list that you and the assistant both
read and write.

## 4. Undo (about 30 s)

Say: **"Show me everything you changed today, and undo the last change."**

You should see: a list of today's changes, and the last one reverted (the bar returns to its old height). If you want to
show the other way, open a terminal and run `sysbuild rollback`.

## If something goes wrong

- *"No model downloaded yet":* the local assistant needs a download (welcome window, step 1) or a signed-in Claude Code
  or Codex.
- *Nothing happens after you approve:* a rebuild takes a minute or two; the assistant shows when it is done.
- *The screen is black for a minute after boot:* the first boot sets up the system; wait for the login screen.
- Anything else: run `system-check` in a terminal and send us what it says.
