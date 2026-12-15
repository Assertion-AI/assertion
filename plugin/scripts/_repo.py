#!/usr/bin/env python3
"""Which repository a directory belongs to: one id, used by every hook and by `assertion.py`.

The id is what the server keys a repo-to-space mapping on, so it must be the same wherever the user
happens to be inside the repository, and on every machine and every clone:

  1. the `origin` remote, as `owner/name` (the last two path parts of the URL: host, user, port,
     scheme and `.git` dropped), so `git@github.com:Acme/app.git`, `https://github.com/Acme/app`
     and `ssh://git@git.example.com:7999/acme/app.git` all read `Acme/app` / `acme/app`;
  2. no `origin` but exactly one remote: that remote, the same way;
  3. no usable remote: the main checkout's directory name, taken from git's COMMON dir, so a linked
     worktree (`git worktree add ../app-feature`) reads the same as the checkout it came from (for
     a bare repository `app.git` with worktrees: `app`);
  4. not in a repository (or git missing): "".

Subdirectories need nothing special: git answers for the repository that contains them. Stdlib-
only, never raises, each git call bounded so a hook can't hang on it.
"""
from __future__ import annotations

import os
import re
import subprocess

_TIMEOUT = 2


def _git(cwd: str, *args: str) -> str:
    try:
        p = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=_TIMEOUT)
        return p.stdout.strip() if p.returncode == 0 else ""
    except Exception:
        return ""


def normalize_remote(url: str) -> str:
    """`owner/name` from a git remote URL in any of its forms, or "" when it has no path."""
    u = (url or "").strip()
    if not u:
        return ""
    u = re.sub(r"^[a-z][a-z0-9+.-]*://", "", u, flags=re.I)  # scheme: ssh:// https:// git:// file://
    u = re.sub(r"^[^@/]+@", "", u)                            # user@
    if re.match(r"^[^/]+:(?!\d+/)", u):
        u = u.split(":", 1)[1]                                # scp form host:owner/name
    elif re.match(r"^[^/]+:\d+/", u) or "://" in (url or ""):
        u = u.split("/", 1)[1] if "/" in u else ""            # host[:port]/owner/name
    u = re.sub(r"(\.git)?/*$", "", u, flags=re.I)
    parts = [p for p in u.split("/") if p and p not in (".", "..")]
    return "/".join(parts[-2:])


def _remote_url(cwd: str) -> str:
    """origin's URL, else the only remote's URL, else ""."""
    lines = _git(cwd, "config", "--get-regexp", r"^remote\..*\.url$").splitlines()
    urls = {}
    for line in lines:
        key, _, val = line.partition(" ")
        name = key[len("remote."):-len(".url")]
        if name and val:
            urls.setdefault(name, val.strip())
    if "origin" in urls:
        return urls["origin"]
    if len(urls) == 1:
        return next(iter(urls.values()))
    return ""


def _checkout_name(cwd: str) -> str:
    """The repository's name from git's COMMON dir, which every linked worktree shares: the parent
    folder's name for an ordinary `<name>/.git`, else the common dir's own name minus `.git` (a bare
    repository `app.git` with worktrees, or a submodule under .git/modules/<name>). Falls back to the
    toplevel's name if git can't say."""
    common = _git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    common = common.splitlines()[-1] if common else ""  # git < 2.31 echoes the unknown flag first
    if common and not os.path.isabs(common):          # ...and answers relative to cwd
        common = os.path.normpath(os.path.join(cwd, common))
    common = (common or "").rstrip("/")
    if common:
        base = os.path.basename(common)
        if base == ".git":
            return os.path.basename(os.path.dirname(common))
        name = re.sub(r"\.git$", "", base, flags=re.I)
        if name:
            return name
    top = _git(cwd, "rev-parse", "--show-toplevel")
    return os.path.basename(top) if top else ""


def repo_id(cwd: str | None = None) -> str:
    """The repository id for `cwd` (default: the process's working directory), or ""."""
    try:
        cwd = cwd or os.getcwd()
        if not os.path.isdir(cwd):
            return ""
        if _git(cwd, "rev-parse", "--is-inside-work-tree") != "true":
            return ""
        rid = normalize_remote(_remote_url(cwd))
        return rid or _checkout_name(cwd)
    except Exception:
        return ""
