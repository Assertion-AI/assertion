#!/usr/bin/env python3
"""Assertion memory SessionStart hook → inject the working-set as session context.

Plugins don't auto-load a CLAUDE.md, so this hook fetches the project's working-set
from the backend and returns it as `additionalContext` — always fresh, no file on
disk. Stdlib-only; fail-open (any error → exit 0, no output, never blocks a session).

Env (you set the key; URL/workspace default to PROD and are overridable for dev):
  ASSERTION_API_KEY     your Assertion api_key  (fallback: CONTEXT_TREE_API_KEY)
  ASSERTION_SERVER_URL  backend base URL, default https://memory.assertion-ai.com (prod)
  ASSERTION_PATH_PREFIX optional, default "/memory"
  ASSERTION_WORKSPACE   optional workspace header, default "default"  (devs: dev-<name>)
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import urllib.parse
import urllib.request

import _creds
import _repo


def _mark_compaction(sid) -> None:
    """Append a wall-clock compaction ts to the session's marker file (read by the Stop hook → assist
    log cross-segment). Same epoch clock as node.updated_at, so the backend can tell which assisted
    facts predate the latest compaction. Separate file so the per-prompt state write can't clobber it.
    Best-effort."""
    if not sid:
        return
    try:
        safe = "".join(c for c in str(sid) if c.isalnum() or c in "-_")[:64] or "default"
        p = os.path.join(tempfile.gettempdir(), f"assertion_compaction_{safe}.json")
        try:
            comps = json.load(open(p)).get("compactions") or []
        except Exception:
            comps = []
        comps.append(int(time.time()))
        json.dump({"compactions": comps[-50:]}, open(p, "w"))
    except Exception:
        pass


SIGNED_OUT = "Assertion memory is off — run /assertion:login to turn it on."


def _note_session(payload: dict, **fields) -> None:
    """Merge flags into the session's state file, which the per-prompt hook reads. It is how that
    hook knows whether this hook ran and injected the working set: a plugin installed mid-session
    and turned on with /reload-plugins, or a sign-in after the session started, never reaches
    SessionStart, so the first prompt delivers what this hook would have. Best-effort."""
    if payload.get("cursor_version"):
        return
    try:
        s = payload.get("session_id") or payload.get("conversation_id") or "default"
        safe = "".join(c for c in str(s) if c.isalnum() or c in "-_")[:64] or "default"
        p = os.path.join(tempfile.gettempdir(), f"assertion_session_{safe}.json")
        try:
            st = json.load(open(p)) or {}
        except Exception:
            st = {}
        st.update(fields)
        json.dump(st, open(p, "w"))
    except Exception:
        pass


def _signed_out(payload: dict) -> None:
    """No key on this machine: say so where the user will see it, once per session start, instead
    of staying silent (the old behaviour, which left people unsure whether memory was working).
    Claude Code renders `systemMessage`; Cursor's sessionStart can only add context, so the
    assistant is asked to pass it on; Codex gets its own wording, since sign-in there is a skill."""
    if (payload.get("source") or "").lower() == "compact":
        return
    if payload.get("cursor_version"):
        sys.stdout.write(json.dumps({"additional_context": (
            "Assertion memory is installed but this computer is not signed in, so memory is off. "
            "In your first reply, tell the user once, in one short line: run /assertion-login to turn it on.")}))
        return
    if "/.codex/" in os.path.abspath(__file__).replace(os.sep, "/"):
        msg = "Assertion memory is off — ask Codex to \"sign in to Assertion\" (the assertion-login skill) to turn it on."
    else:
        msg = SIGNED_OUT
    sys.stdout.write(json.dumps({"systemMessage": msg}))


def _session_query(payload: dict) -> dict:
    """What names this session to the server on its reads: the session id (real ids only — never
    the 'default' fallback, which the server ignores anyway) and the repository it is working in.
    The first read that names a session pins it to a space, and the repository is how a repo the
    user mapped to a space starts there. Same keys and same id as the per-prompt hook."""
    q = {}
    sid = str(payload.get("session_id") or payload.get("conversation_id") or "")
    if len(sid) >= 8 and sid.lower() != "default":
        q["session_id"] = sid
    cwd = (payload.get("cwd") or (payload.get("workspace_roots") or [None])[0]
           or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    repo = _repo.repo_id(cwd)
    if repo:
        q["repo"] = repo
    return q


def main() -> int:
    try:
        payload = {}
        try:
            raw = sys.stdin.read()
            if raw:
                payload = json.loads(raw) or {}
        except Exception:
            payload = {}
        _note_session(payload, session_start_ran=True)

        base = _creds.server_url()
        key = _creds.api_key()
        if not base or not key:
            _signed_out(payload)
            return 0

        prefix = _creds.path_prefix()
        workspace = _creds.workspace()
        # The session's FIRST memory read: naming the session (and repo) here pins it before
        # anything is injected, so this working set comes from the space every later read and
        # capture of the session uses. An older server ignores both params (account default).
        sq = _session_query(payload)
        url = f"{base}{prefix}/working-set" + (("?" + urllib.parse.urlencode(sq)) if sq else "")

        req = urllib.request.Request(url, headers={"x-api-key": key, "X-Assertion-Workspace": workspace})
        with urllib.request.urlopen(req, timeout=10) as resp:
            text = resp.read().decode("utf-8", "replace").strip()

        if not text:
            return 0
        _note_session(payload, ws_injected=True)

        context = (
            "<persistent_project_memory>\n"
            "Shared, structured memory of this project's work, accumulated across "
            "sessions and teammates. Treat it as background you already know; cite "
            "node ids like [n0042] and use the memory tools to drill in.\n\n"
            + text
            + "\n</persistent_project_memory>"
        )
        # Cursor's sessionStart expects a top-level {"additional_context": ...}; Claude Code
        # and Codex expect the nested hookSpecificOutput shape. Detect Cursor ONLY by
        # `cursor_version` — it's in every Cursor hook payload and never in Claude/Codex, so this
        # can't false-positive and flip an existing agent into the wrong output shape.
        is_cursor = bool(payload.get("cursor_version"))
        if is_cursor:
            out = {"additional_context": context}
        else:
            out = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}
            # Visible recap → rendered to the USER via `systemMessage` (the working set above only
            # reaches the model's context, invisibly). systemMessage renders in the Claude Code
            # terminal; in the VS Code GUI it's a silent no-op (harmless). Skip on `compact`
            # (mid-work — don't interrupt); show on startup/resume/clear. Fail-open: any error
            # just omits the recap, never the (cache-warm) additionalContext above.
            src = (payload.get("source") or "").lower()
            if src == "compact":
                _mark_compaction(payload.get("session_id"))   # Claude Code / Codex compaction event
            if src in ("compact", "resume"):
                # Awareness pack: after a context reset, ask the next turn to RE-STATE the
                # session's space if it's a team space (the delta hook reads+clears the flag).
                try:
                    _s = payload.get("session_id") or payload.get("conversation_id") or "default"
                    _safe = "".join(c for c in str(_s) if c.isalnum() or c in "-_")[:64] or "default"
                    _sp = os.path.join(tempfile.gettempdir(), f"assertion_session_{_safe}.json")
                    try:
                        _st = json.load(open(_sp))
                    except Exception:
                        _st = {}
                    _st["restate_space"] = True
                    json.dump(_st, open(_sp, "w"))
                except Exception:
                    pass
            if src != "compact":
                try:
                    # Session pinning: the recap names the session too (and its repo), so on a
                    # server that predates the working-set pin this is still where the pin is made.
                    _sid_q = ("?" + urllib.parse.urlencode(sq)) if sq.get("session_id") else ""
                    rreq = urllib.request.Request(
                        f"{base}{prefix}/recap{_sid_q}",
                        headers={"x-api-key": key, "X-Assertion-Workspace": workspace})
                    with urllib.request.urlopen(rreq, timeout=10) as rresp:
                        recap = rresp.read().decode("utf-8", "replace").strip()
                    if recap:
                        out["systemMessage"] = recap
                except Exception:
                    pass
        sys.stdout.write(json.dumps(out))
    except Exception:
        return 0  # fail-open
    return 0


if __name__ == "__main__":
    sys.exit(main())
