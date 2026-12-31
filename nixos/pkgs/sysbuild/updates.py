"""The release image's updates (docs/iso.md → Updates): the user's ~/system is a clone of the release repo; an update
is a signed tag of the channel merged into it. This module is the git part, with git passed in so tests run on scratch
repos and sysbuild runs it as the owner:  git(*args) → (returncode, stdout)

  resolve   the tag a channel points at (or the tag asked for)
  verify    git verifies the tag's signature against the allowed-signers file shipped in the image
  summary   what an update would bring (commits, changed files, the changelog's new lines): the approval shows this
  merge     merge the tag into main (a merge commit "update to hull X.Y.Z"); a conflict is aborted, nothing changes
  undo      put main back where it was (a failed build must leave the repo matching the running system)
"""

from __future__ import annotations

import re

TAG = re.compile(r"^hull-(\d+)\.(\d+)\.(\d+)(-[a-z0-9.]+)?$")
CHANNELS = ("stable", "testing")
SIGNERS = "/etc/hull/allowed-signers"
CHANGELOG = "CHANGELOG.md"


class UpdateError(Exception):
    pass


def _version(tag: str):
    m = TAG.match(tag)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4) is None, m.group(4) or "") if m else None


def remote_ref(channel: str) -> str:
    if channel not in CHANNELS:
        raise UpdateError(f"channel must be one of {', '.join(CHANNELS)}")
    return f"refs/remotes/upstream/channel/{channel}"


def fetch(git) -> None:
    rc, out = git("remote", "get-url", "upstream")
    if rc != 0:
        raise UpdateError("no `upstream` remote: this repo isn't a clone of the release repo")
    rc, out = git("fetch", "--quiet", "--tags", "--prune", "upstream")
    if rc != 0:
        raise UpdateError(f"couldn't fetch the release repo: {out.strip()[-300:] or 'no answer'}")


def resolve(git, channel: str = "stable", tag: str | None = None) -> str:
    """The tag to update to: the one asked for, or the newest hull-X.Y.Z tag at the tip of the channel."""
    if tag is not None:
        if not TAG.match(tag):
            raise UpdateError(f"{tag!r} isn't a release tag (hull-X.Y.Z)")
        rc, _ = git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
        if rc != 0:
            raise UpdateError(f"no tag {tag} (fetched from the release repo?)")
        return tag
    ref = remote_ref(channel)
    rc, _ = git("rev-parse", "--verify", "--quiet", ref)
    if rc != 0:
        raise UpdateError(f"the release repo has no channel {channel}")
    rc, out = git("tag", "--points-at", ref, "--list", "hull-*")
    tags = sorted((t for t in out.split() if _version(t)), key=_version)
    if not tags:
        raise UpdateError(f"the {channel} channel's newest commit has no release tag; nothing to update to")
    return tags[-1]


def verify(git, tag: str, signers: str = SIGNERS) -> None:
    rc, out = git("-c", "gpg.format=ssh", "-c", f"gpg.ssh.allowedSignersFile={signers}", "tag", "-v", tag)
    if rc != 0:
        raise UpdateError(f"{tag}: the signature doesn't check out ({out.strip().splitlines()[-1][:200] if out.strip() else 'unsigned'}); not merged")


def installed(git) -> str | None:
    """The newest release tag in the running ~/system's history (what this machine is on)."""
    rc, out = git("tag", "--merged", "HEAD", "--list", "hull-*")   # (describe would pick the nearest, not the newest)
    tags = [t for t in out.split() if _version(t)] if rc == 0 else []
    return max(tags, key=_version) if tags else None


def latest_remote(git, channel: str = "stable") -> str | None:
    """The newest release tag at the tip of the channel, asked of the release repo with `git ls-remote`: nothing is
    downloaded or stored, and nothing is sent but what git itself sends (no identifier, no list of what's installed)."""
    rc, out = git("-c", "credential.helper=", "ls-remote", "upstream", f"refs/heads/channel/{channel}", "refs/tags/hull-*")
    if rc != 0:
        raise UpdateError(f"couldn't reach the release repo: {out.strip()[-200:] or 'no answer'}")
    tip, plain, peeled = None, {}, {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref == f"refs/heads/channel/{channel}":
            tip = sha
        elif ref.startswith("refs/tags/"):
            name = ref[len("refs/tags/"):]
            (peeled if name.endswith("^{}") else plain)[name.removesuffix("^{}")] = sha
    if tip is None:
        raise UpdateError(f"the release repo has no channel {channel}")
    at_tip = [t for t in plain if TAG.match(t) and peeled.get(t, plain[t]) == tip]   # annotated tags: the peeled commit
    return max(at_tip, key=_version) if at_tip else None


def check(git, channel: str = "stable") -> dict:
    """{'installed', 'latest', 'available'}: is there a newer release on the channel than the one this machine is on?"""
    have, new = installed(git), latest_remote(git, channel)
    return {"channel": channel, "installed": have, "latest": new,
            "available": bool(new and (have is None or _version(new) > _version(have)))}


def state(git, tag: str) -> str:
    """'current' (the tag is already in main), 'ahead' (an update), or 'diverged' (never happens for a clean clone)."""
    rc, _ = git("merge-base", "--is-ancestor", f"refs/tags/{tag}^{{commit}}", "HEAD")
    return "current" if rc == 0 else "ahead"


def summary(git, tag: str) -> dict:
    t = f"refs/tags/{tag}^{{commit}}"
    _, log = git("log", "--format=%h %s", f"HEAD..{t}")
    _, stat = git("diff", "--stat", f"HEAD...{t}")
    _, chg = git("diff", f"HEAD...{t}", "--", CHANGELOG)
    added = [l[1:] for l in chg.splitlines() if l.startswith("+") and not l.startswith("+++")]
    _, msg = git("tag", "-l", "--format=%(contents)", tag)
    _, touched = git("diff", "--name-only", f"HEAD...{t}")
    return {"tag": tag, "commits": log.strip().splitlines(), "stat": stat.strip(), "changelog": "\n".join(added).strip(),
            "message": msg.strip(), "touches_local": [f for f in touched.split() if f.startswith("nixos/local/")]}


def merge(git, tag: str) -> dict:
    """{'status': 'merged', 'before': sha} or {'status': 'conflict', 'files': [...], 'before': sha} (aborted, nothing
    changed). Needs a clean tree."""
    rc, dirty = git("status", "--porcelain", "--untracked-files=no")
    if dirty.strip():
        raise UpdateError("~/system has uncommitted changes; commit them first (the agent does), then update")
    _, before = git("rev-parse", "HEAD")
    before = before.strip()
    ident = []
    if git("config", "user.email")[1].strip() == "":
        ident = ["-c", "user.name=Hull updater", "-c", "user.email=updater@hull.invalid"]
    rc, out = git(*ident, "merge", "--no-ff", "-m", f"update to {tag.replace('hull-', 'hull ')}", f"refs/tags/{tag}")
    if rc == 0:
        return {"status": "merged", "before": before}
    _, files = git("diff", "--name-only", "--diff-filter=U")
    git("merge", "--abort")
    if git("rev-parse", "HEAD")[1].strip() != before:   # an abort that didn't restore: don't go on
        git("reset", "--hard", before)
    return {"status": "conflict", "before": before, "files": files.split(), "detail": out.strip()[-300:]}


def undo(git, before: str) -> None:
    rc, out = git("reset", "--hard", before)
    if rc != 0:
        raise UpdateError(f"couldn't put ~/system back at {before[:7]}: {out.strip()[-200:]}")
