---
name: assertion-space
description: Show the user's Assertion memory spaces, switch this session to one, or map the current repository to a space so new sessions there start in it. Use when the user asks which memory space they are in, to list spaces, to switch spaces, or to make a repository always use a space.
---

Run exactly one command, from this skill's directory. To list spaces:

```
python3 ../../../scripts/assertion.py space --client codex --repo-dir "<the directory this session is working in>"
```

(`--repo-dir` lets the listing say when this session's repository is mapped to a space.)

To switch ("switch to X", "use the X space"), add the space name the user gave, in quotes, to
the end of that command (use `personal` for their own space). The user naming the space is the
confirmation; if they only hinted at a space, ask which one before switching.

To make NEW sessions started in this session's repository begin in a space ("map this repo to X",
"always use X in this repo"), add `--map-repo "X"` and `--repo-dir "<the directory this session is
working in>"` to that command, with X exactly as the user named it (in quotes, even if it has
spaces). For "unmap this repo" add `--unmap-repo`, and for "which space is this repo mapped to"
add `--show-repo` (both also with `--repo-dir`). If they asked to map without naming a space, ask
which one first. Mapping doesn't move this session; switching (above) does.

(The script is at `<this skill's directory>/../../../scripts/assertion.py`; use that absolute path
if you are running from somewhere else.) Show the user the output exactly as written. Don't add
to it, don't call the `use_space` or `list_spaces` tools, and don't run anything else.
