# Hull

A desktop an AI agent can manage, as a NixOS system you run in a virtual machine.

You sign in to your own assistant (Claude Code, Codex, or a small model that runs on the machine), ask it to change the
computer in plain words, approve what it proposes, and see it applied. Every change is a named generation, so a bad
wish is undone with one command and nothing in the virtual machine can hurt your real computer.

Hull is built on NixOS under its own name (the NixOS trademark rules do not allow calling it NixOS). It is an early
release for people who want to try it and tell us what happened.

Home: <https://hull.kyser.ai> · Code: <https://github.com/hull-os>

## The idea

The product is a **contract**, not a chatbot:

- every command describes itself, with a **risk tier** (`read`, `show`, `do`, `apply`, `pay`), in a system map the agent reads;
- a check (`system-check`) fails when a command or the map drifts from what the code does;
- the rules are enforced **outside the model**: a gate decides by tier, and anything that rebuilds the system, leaves the
  machine or is hard to undo is shown to you and runs only after you approve;
- one shared task list (`planner`) is where you and the agent write down what is planned and done;
- every change is a commit built into a **generation**; `sysbuild rollback` goes back one.

This desktop is the reference implementation of that contract. Any assistant that can run commands can use it.

## What you need

- A computer with **virtualisation** and about **6 GB of memory to give the VM** (4 cores or more is better).
- **QEMU (virt-manager) on Linux** or **UTM on macOS**, with a virtio GPU (`virtio-vga`, 3D acceleration on if you
  have it). The desktop is Hyprland and needs a GPU; VirtualBox and VMware are not supported.
- About **15 GB** of free disk (the image file is about 13 GB). The virtual disk is 40 GB but sparse: it only takes what it uses.
- An account with an assistant, if you want one: Claude Code or Codex. Without one you still get the local assistant,
  which needs a model download (about 1.4 GB on a small machine) and is **slow without a graphics card**.

**Tested so far:** QEMU with KVM on Linux, UEFI, virtio. **Not tested yet:** UTM on macOS, other VM apps, Apple silicon.
The image is x86-64 only.

## Set it up

1. Download the image (`.qcow2`) from the download page and check it (see [Check the download](#check-the-download)).
2. Create a VM in your VM app that boots from that disk: UEFI firmware, 4 CPU cores, 6 GB of memory, a virtio network
   card and a virtio GPU. To get a bigger disk than 40 GB, resize it before the first boot (UTM: select the VM, then
   Drive, Resize).
3. Start it. The first screen asks you to make a password for the user `hull`. Nothing is set until you do.
4. After you sign in, a welcome window walks you through four short steps, all of which you can skip:
   1. **Your computer:** what the VM has, and the best local model for it, with a download button. With no internet this
      step says so and you skip it; the desktop works without a model.
   2. **Your assistants:** Claude Code and Codex each have a **Sign in** button that opens their own login in a terminal
      window (a link and a code). Hull never sees your credentials.
   3. **Pick a look:** every theme of the desktop; a click switches the whole desktop.
   4. **Try asking it to…:** the demo (below).

About five minutes from boot to a working assistant, if you have an account and an internet connection.

## Try it (two minutes)

Open the assistant and ask, one at a time:

1. *"Make the top bar a bit taller."* It shows what it will change and asks. Approve.
2. *"Switch to a light theme in the evening."*
3. *"Open the planner and add a task for tomorrow."*
4. *"Show me everything you changed today, and undo the last change."*

The full script, with what you should see at each step, is [DEMO.md](DEMO.md).

## Safety, and its honest limits

What is enforced:

- Commands the assistant can run are listed with a tier. `read`, `show` and `do` run and say what they did; `apply`
  (rebuild, push, power off, accounts, anything hard to undo) is shown and **asks first**; `pay` asks every time with the
  amount. A command that is not in the list is refused.
- A **never-read list** of secret files (keys, tokens, password stores) is refused for every tool that takes a path.
- Your changes live in `nixos/local/`; updates never touch that folder, and a change that would collide is shown as a
  diff for you to approve, never merged silently.
- Nothing is sent to a service you did not sign in to. The local assistant keeps requests that touch the screen,
  microphone or secrets on the machine.

What is **not** guaranteed:

- Claude Code and Codex run their own shell. The gate checks each of their commands before it runs (a risky one asks
  you first; a secret file is refused), but a shell can still reach around it, for example with a script that does
  the same thing. It keeps the normal path safe and catches mistakes; it is not a sandbox.
- The virtual machine is the safety boundary for your own computer. Do not put things in it you would not give the
  assistant, and do not share folders with it.
- This is an early release. Expect rough edges, and tell us about them.

## Update, undo, and your own changes

- `system-check` tells you whether the system is healthy.
- `sysbuild rollback` goes back one generation; the boot menu lists the older ones.
- Your changes go in `nixos/local/` as commits on `main`. Updates come from the `upstream` remote of `~/system` and never
  touch that folder.

## Disk size

The image's virtual disk is 40 GB, but the file is sparse: it only takes the space it uses. On first boot Hull grows
its filesystem into the whole disk, and the first-run check uses the free space to pick a local model. If you make the
disk smaller, or your VM app shows a smaller one, you will be offered a smaller model. To make it bigger, resize the
disk in your VM app (UTM: select the VM, then Drive, Resize) before the first boot.

## Check the download

Each release is a git tag (`hull-0.1.0`) signed with an SSH key; the public half is in `nixos/hosts/allowed-signers` of
the release repository. To check that the source you are looking at is the release:

```
git -c gpg.format=ssh -c gpg.ssh.allowedSignersFile=nixos/hosts/allowed-signers tag -v hull-0.1.0
```

The image is built from that tag. **A published checksum for the image file is not defined yet**: it comes with the
first public release, together with the key's fingerprint on the download page. Until then a release is marked a test build.

## Source code

Every package in the image comes with its source, and the source for this release can always be fetched:

- **Hull's own code** (MIT): the release repository at <https://github.com/hull-os/hull>, at the tag you installed
  (`hull-0.1.0`). The companion repositories (the assistant, the greeter, the planner, the settings app, the brand, and
  others) are public under <https://github.com/hull-os>. The exact commit of each one this release is built from is
  listed in `nixos/pkgs/lib/pins.toml`, which is part of the release repository.
- **`browse`** (AGPL-3.0) is a fork of Xplorer by Justin Maximillian Kimlim (<https://github.com/kimlimjustin/xplorer>).
  Its repository keeps Xplorer's full history, authors and copyright notices.
- **Everything else** (the Linux kernel, the desktop programs, the libraries) comes from nixpkgs at the revision pinned in
  the release's `flake.lock`. For this release that is `1fbe61b5b2777efca71359c92e61e1a638760997`, which you can read at
  <https://github.com/NixOS/nixpkgs/tree/1fbe61b5b2777efca71359c92e61e1a638760997>. To fetch the source of one package,
  replace `linux` with its name:

  ```
  nix build --no-link --print-out-paths 'github:NixOS/nixpkgs/1fbe61b5b2777efca71359c92e61e1a638760997#linux.src'
  ```

Release tags and pinned commits stay on GitHub and are not rewritten. A release is not built unless every companion
repository has a pinned commit, so each release names the exact sources it was built from.

## Licence and warranty

MIT for Hull's own code; parts keep their own licences (the browser, `browse`, is AGPL). Provided as it is, with no
warranty. Terms and liability wording: **to be written before the public download.**

## Get help or tell us what happened

Open an issue at <https://github.com/hull-os/hull/issues>: what you did, what you expected, and what happened
(`system-check` output helps). Ideas and questions are welcome there too. News and the download: <https://hull.kyser.ai>.
