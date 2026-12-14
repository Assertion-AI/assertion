---
description: Show your memory spaces, switch THIS session to one, or map this repository to a space for new sessions
argument-hint: "[space name | --map-repo <space> | --unmap-repo | --show-repo, or blank to list]"
allowed-tools: Bash(python3:*)
disable-model-invocation: true
---

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/assertion.py" space --client claude-code --session "${CLAUDE_SESSION_ID}" $ARGUMENTS`

`--map-repo <space>` makes NEW sessions started in this repository (any subfolder or worktree of
it) begin in that space; `--unmap-repo` removes that; `--show-repo` shows it. They don't move this
session (naming a space does).

The command above has already run; its output is the complete result, and naming the space was
my confirmation. Show me that output exactly as written, then stop. Don't add to it, don't call
`use_space` or `list_spaces`, and don't run any other command.
