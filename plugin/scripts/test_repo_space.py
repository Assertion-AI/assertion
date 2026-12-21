"""Repo -> space mapping, offline: the repository id in real temp git repos, what the hooks send, and
`assertion.py space --map-repo/--unmap-repo/--show-repo` against a fake backend on 127.0.0.1.
Run: python3 plugin/scripts/test_repo_space.py"""
import json, os, secrets, shutil, subprocess, sys, tempfile, threading, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _repo  # noqa: E402

fails = 0
def check(name, cond, detail=""):
    global fails
    fails += not cond
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"))

# ---- 1. normalizing remote URLs ---------------------------------------------------------------
for url, want in [
    ("git@github.com:Acme/app.git", "Acme/app"),
    ("git@github.com:Acme/app", "Acme/app"),
    ("https://github.com/Acme/app.git", "Acme/app"),
    ("https://github.com/Acme/app/", "Acme/app"),
    ("https://user:tok@github.com/Acme/app.git", "Acme/app"),
    ("ssh://git@git.example.com:7999/acme/app.git", "acme/app"),
    ("ssh://git@git.example.com/acme/app.git", "acme/app"),
    ("https://git.example.com:8443/acme/app.git", "acme/app"),
    ("https://gitlab.com/group/sub/app.git", "sub/app"),
    ("file:///srv/git/acme/app.git", "acme/app"),
    ("/srv/git/acme/app.git", "acme/app"),
    ("", ""),
]:
    got = _repo.normalize_remote(url)
    check(f"normalize {url!r} -> {want!r}", got == want, got)

# ---- 2. repo id in real repositories ----------------------------------------------------------
T = os.path.realpath(tempfile.mkdtemp())
def git(cwd, *a):
    subprocess.run(["git", "-C", cwd, *a], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t"})
def repo(name, *remotes):
    d = os.path.join(T, name); os.makedirs(d); git(d, "init", "-q"); git(d, "commit", "-q", "--allow-empty", "-m", "i")
    for rname, url in remotes:
        git(d, "remote", "add", rname, url)
    return d

app = repo("app", ("origin", "git@github.com:Acme/app.git"))
os.makedirs(os.path.join(app, "src", "deep"))
git(app, "worktree", "add", "-q", os.path.join(T, "app-feature"), "-b", "feature")
os.makedirs(os.path.join(T, "app-feature", "pkg", "sub"))
local = repo("localonly")
git(local, "worktree", "add", "-q", os.path.join(T, "localonly-wt"), "-b", "x")
os.makedirs(os.path.join(T, "localonly-wt", "sub"))
ghe = repo("ghe-checkout", ("origin", "ssh://git@git.example.com:7999/acme/app.git"))
one = repo("one-remote", ("upstream", "https://github.com/Acme/app.git"))
two = repo("two-remotes", ("upstream", "https://github.com/Acme/app.git"), ("fork", "git@github.com:me/app.git"))
renamed = repo("my-copy", ("origin", "https://github.com/Acme/app"))
outside = os.path.join(T, "outside"); os.makedirs(outside)
# a bare repository with two worktrees and no remote (the common dir is bare.git, not .git)
_seed = repo("seed")
subprocess.run(["git", "clone", "-q", "--bare", _seed, os.path.join(T, "proj.git")], check=True, capture_output=True)
git(os.path.join(T, "proj.git"), "remote", "remove", "origin")
git(os.path.join(T, "proj.git"), "worktree", "add", "-q", os.path.join(T, "proj-main"), "HEAD")
git(os.path.join(T, "proj.git"), "worktree", "add", "-q", os.path.join(T, "proj-feature"), "-b", "f")
os.makedirs(os.path.join(T, "proj-feature", "lib"))

for label, cwd, want in [
    ("repo root", app, "Acme/app"),
    ("subdirectory", os.path.join(app, "src", "deep"), "Acme/app"),
    ("linked worktree (with remote)", os.path.join(T, "app-feature"), "Acme/app"),
    ("subdirectory of a linked worktree", os.path.join(T, "app-feature", "pkg", "sub"), "Acme/app"),
    ("no remote: main checkout name", local, "localonly"),
    ("no remote: linked worktree reads as the main checkout", os.path.join(T, "localonly-wt"), "localonly"),
    ("no remote: worktree subdirectory", os.path.join(T, "localonly-wt", "sub"), "localonly"),
    ("ssh:// with a port", ghe, "acme/app"),
    ("no origin, exactly one remote", one, "Acme/app"),
    ("no origin, two remotes: main checkout name", two, "two-remotes"),
    ("clone in a differently named folder", renamed, "Acme/app"),
    ("outside any repository", outside, ""),
    ("bare repo, no remote: first worktree reads as the bare repo's name", os.path.join(T, "proj-main"), "proj"),
    ("bare repo, no remote: second worktree reads the same", os.path.join(T, "proj-feature"), "proj"),
    ("bare repo, no remote: a worktree subfolder reads the same", os.path.join(T, "proj-feature", "lib"), "proj"),
    ("a directory that doesn't exist", os.path.join(T, "nope"), ""),
]:
    got = _repo.repo_id(cwd)
    check(f"repo id: {label} -> {want!r}", got == want, got)
with open(os.path.join(T, "app-feature", ".git")) as f:
    check("fixture: the linked worktree's .git is a file", f.read().startswith("gitdir:"))

# ---- 3. fake backend -------------------------------------------------------------------------
KEY = "sk-test-" + secrets.token_hex(8)
CALLS = []                         # (method, path, query, body, headers)
BIND = {}                          # repo -> (workspace, source)
EFF = [None]                       # the effective_space the fake delta reports
OLD_SERVER = [False]               # a memory server that predates binding sources
UNREACHABLE = set()                # spaces the user is no longer a member of
SPACES = {"default_for_new_sessions": "personal", "personal": "home_u1",
          "spaces": [{"workspace": "home_u1", "name": "home_u1", "member_count": 1, "is_owner": True},
                     {"workspace": "team-alpha", "name": "Team Alpha", "member_count": 3, "is_owner": False}]}
class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, obj):
        b = (json.dumps(obj) if not isinstance(obj, str) else obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def _handle(self, method):
        u = urllib.parse.urlparse(self.path); q = dict(urllib.parse.parse_qsl(u.query))
        n = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}") if n else None
        CALLS.append((method, u.path, q, body, {k.lower(): v for k, v in self.headers.items()}))
        if self.headers.get("x-api-key") != KEY: return self._send(401, {"error": "no key"})
        if u.path == "/memory/spaces": return self._send(200, SPACES)
        if u.path == "/me/project-binding":
            if method == "GET":
                ws, src = BIND.get(q.get("repo"), (None, None))
                out = {"project": q.get("repo"), "workspace": ws}
                if not OLD_SERVER[0]:
                    out.update(source=src, reachable=bool(ws) and ws not in UNREACHABLE,
                               starts_sessions=bool(ws) and src == "plugin_map" and ws not in UNREACHABLE)
                return self._send(200, out)
            ws = body.get("workspace")
            if ws and ws not in ("home_u1", "team-alpha"): return self._send(400, {"error": "You're not a member of that space."})
            src = body.get("source") if body.get("source") == "plugin_map" else None
            if ws: BIND[body["repo"]] = (ws, src)
            else: BIND.pop(body["repo"], None)
            out = {"ok": True, "project": body["repo"], "workspace": ws}
            if not OLD_SERVER[0]: out["source"] = src
            return self._send(200, out)
        if u.path == "/memory/working-set/delta":
            return self._send(200, {"changed": [], "n_turns_processed": 1, **({"effective_space": EFF[0]} if EFF[0] else {})})
        if u.path == "/memory/search": return self._send(200, {"results": []})
        if u.path == "/memory/working-set": return self._send(200, "## memory")
        if u.path == "/memory/recap": return self._send(200, "recap")
        if u.path == "/memory/update": return self._send(200, {"ok": True})
        if u.path.endswith("/tool") and (body or {}).get("name") == "use_space": return self._send(200, {"switched": True})
        self._send(404, {})
    def do_GET(self): self._handle("GET")
    def do_POST(self): self._handle("POST")
srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake); threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
HOME = tempfile.mkdtemp(); os.makedirs(os.path.join(HOME, "tmp"))
def env(**extra):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("ASSERTION_", "CONTEXT_TREE_", "CLAUDE_"))}
    e.update(HOME=HOME, ASSERTION_SERVER_URL=BASE, ASSERTION_API_KEY=KEY, TMPDIR=os.path.join(HOME, "tmp"))
    e.update(extra); return e
def script(name, payload=None, args=(), cwd=None):
    p = subprocess.run([sys.executable, os.path.join(HERE, name), *args], input=json.dumps(payload) if payload is not None else "",
                       env=env(), capture_output=True, text=True, timeout=60, cwd=cwd or HOME)
    return p.returncode, p.stdout, p.stderr
def calls(path): return [c for c in CALLS if c[1] == path]

SID = "0b7c2f4e-1111-4222-8333-944455556666"
# ---- 4. SessionStart names the session and the repo on its first read -----------------------
CALLS.clear()
rc, out, err = script("sessionstart_inject.py", {"session_id": SID, "cwd": os.path.join(T, "app-feature", "pkg"),
                                                  "source": "startup", "hook_event_name": "SessionStart"})
ws, rc_ = calls("/memory/working-set"), calls("/memory/recap")
check("SessionStart: /working-set names the session", ws and ws[0][2].get("session_id") == SID, CALLS)
check("SessionStart: /working-set names the repo (from the payload cwd, a worktree subfolder)", ws and ws[0][2].get("repo") == "Acme/app", CALLS)
check("SessionStart: /recap names the same session and repo", rc_ and rc_[0][2] == {"session_id": SID, "repo": "Acme/app"}, rc_)
check("SessionStart: the working set is read before the recap", CALLS.index(ws[0]) < CALLS.index(rc_[0]))
check("SessionStart: never sends the X-Assertion-Repo header", all("x-assertion-repo" not in c[4] for c in CALLS))
check("SessionStart: still injects the working set", json.loads(out)["hookSpecificOutput"]["additionalContext"].count("## memory") == 1, out)
CALLS.clear()
script("sessionstart_inject.py", {"session_id": "default", "cwd": outside, "source": "startup"})
check("SessionStart: no real session id, no repo -> no params (exactly as before)", calls("/memory/working-set")[0][2] == {}, CALLS)
CALLS.clear()
script("sessionstart_inject.py", {"session_id": SID, "cwd": outside, "source": "startup"})
check("SessionStart outside a repo: session only", calls("/memory/working-set")[0][2] == {"session_id": SID}, CALLS)
CALLS.clear()
script("sessionstart_inject.py", {"session_id": SID, "cwd": app, "source": "compact"})
check("SessionStart compact: the working-set read still names the session (follows the pin)",
      calls("/memory/working-set")[0][2].get("session_id") == SID and not calls("/memory/recap"), CALLS)
CALLS.clear()
rc, out, err = script("sessionstart_inject.py", {"conversation_id": "conv-12345678", "cursor_version": "1.7",
                                                  "workspace_roots": [app], "hook_event_name": "sessionStart"})
check("Cursor sessionStart: names its conversation and repo (workspace root)",
      calls("/memory/working-set")[0][2] == {"session_id": "conv-12345678", "repo": "Acme/app"}, CALLS)
check("Cursor sessionStart: output shape unchanged", "additional_context" in json.loads(out), out)

# ---- 5. per-prompt reads and capture carry the same session and repo -------------------------
SID = "1c8d3a5f-2222-4333-8444-a55566667777"     # a session SessionStart never saw (plugin turned on mid-session)
CALLS.clear()
rc, out, err = script("userpromptsubmit_delta.py", {"session_id": SID, "cwd": os.path.join(app, "src", "deep"),
                                                     "prompt": "how does login work", "hook_event_name": "UserPromptSubmit"})
d, s = calls("/memory/working-set/delta"), calls("/memory/search")
check("prompt: delta names session + repo", d and d[0][2].get("session_id") == SID and d[0][2].get("repo") == "Acme/app", CALLS)
check("prompt: search names session + repo", s and s[0][2].get("session_id") == SID and s[0][2].get("repo") == "Acme/app", CALLS)
check("prompt: first-prompt working-set fallback (no SessionStart ran) names session + repo",
      calls("/memory/working-set") and calls("/memory/working-set")[0][2] == {"session_id": SID, "repo": "Acme/app"}, CALLS)
check("prompt: never sends the X-Assertion-Repo header", all("x-assertion-repo" not in c[4] for c in CALLS))
CALLS.clear()
rc, out, err = script("hook_on_stop.py", {"session_id": SID, "cwd": os.path.join(T, "app-feature"),
                                          "last_assistant_message": "done", "hook_event_name": "Stop"})
u = calls("/memory/update")
check("Stop: capture names the same session and repo id", u and u[0][3].get("session_id") == SID and u[0][3].get("repo") == "Acme/app", CALLS)

# ---- 5b. the per-turn space line hands the memory tools the exact space id -------------------
def space_ctx(eff, sid):
    EFF[0] = eff
    rc, out, err = script("userpromptsubmit_delta.py", {"session_id": sid, "cwd": app, "prompt": "hi"})
    EFF[0] = None
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""
ctx = space_ctx({"workspace": "team-alpha", "personal": False, "name": "Team Alpha", "member_count": 3}, "2d9e4b6a-3333-4444-8555-b66677778888")
check("space line: team space names its id for the memory tools", 'team space "Team Alpha"' in ctx and 'pass workspace="team-alpha"' in ctx, ctx)
ctx = space_ctx({"workspace": "home_u1", "personal": True, "name": "home_u1", "member_count": 1}, "3e0f5c7b-4444-4555-8666-c77788889999")
check("space line: personal names 'personal' for the memory tools", "your personal tree" in ctx and 'pass workspace="personal"' in ctx, ctx)

# ---- 6. space --map-repo / --show-repo / --unmap-repo ----------------------------------------
def space(*args, cwd=None):
    return script("assertion.py", None, ("space", "--client", "claude-code", *args), cwd=cwd)
CALLS.clear()
rc, out, err = space("--show-repo", cwd=os.path.join(app, "src"))
check("show-repo: unmapped, says the default", rc == 0 and "Repository Acme/app is not mapped" in out and "your default space: personal." in out, out + err)
_saved = dict(SPACES); SPACES.pop("default_for_new_sessions", None); SPACES["active"] = "team-alpha"
rc, out, err = space("--show-repo", cwd=os.path.join(app, "src"))
check("show-repo: default chosen in Studio is named (older server: from active)",
      rc == 0 and "your default space: Team Alpha (team space, 3 members)." in out, out + err)
SPACES.clear(); SPACES.update(_saved)
rc, out, err = space("--map-repo", "Team Alpha", cwd=os.path.join(T, "app-feature"))
post = [c for c in calls("/me/project-binding") if c[0] == "POST"]
check("map-repo: posts the repo id and the space id", post and post[-1][3] == {"repo": "Acme/app", "workspace": "team-alpha", "source": "plugin_map"}, post)
check("map-repo: uses the api key, not the workspace header", post and post[-1][4].get("x-api-key") == KEY)
check("map-repo: says which repo, which space, and that it applies to NEW chats",
      rc == 0 and "Mapped repository Acme/app to the team space \"Team Alpha\"" in out and "New chats you start in this repository" in out
      and "This chat stays where it is" in out, out + err)
rc, out, err = space("--show-repo", "--repo-dir", app)
check("show-repo (--repo-dir, from elsewhere): mapped", rc == 0 and "is mapped to Team Alpha (team space, 3 members)" in out, out + err)
# The plain listing, inside a mapped repository, says where new chats in it start (the same lookup).
MAPPED_LINE = "New chats in this repo:    Team Alpha (team space, 3 members) (mapped for Acme/app)"
rc, out, err = space(cwd=os.path.join(app, "src"))
check("list in a mapped repo: says new chats here start in the mapped space", rc == 0 and MAPPED_LINE in out
      and "Default for new sessions:  personal" in out, out + err)
rc, out, err = space(cwd=outside)
check("list outside a repository: no repo line", rc == 0 and "New chats in this repo" not in out, out + err)
rc, out, err = script("assertion.py", None, ("space", "--client", "codex"), cwd=os.path.join(app, "src"))
check("list from Codex without --repo-dir (runs in its skill folder): no repo line", rc == 0 and "New chats in this repo" not in out, out + err)
rc, out, err = script("assertion.py", None, ("space", "--client", "codex", "--repo-dir", app), cwd=outside)
check("list from Codex with --repo-dir: the repo line", rc == 0 and MAPPED_LINE in out, out + err)
rc, out, err = space("--map-repo", "nope", cwd=app)
check("map-repo: unknown space -> nothing changed", rc == 1 and "No space called \"nope\"" in out and BIND == {"Acme/app": ("team-alpha", "plugin_map")}, out)
rc, out, err = space("--map-repo", "personal", cwd=app)
check("map-repo personal: maps to the user's own space", rc == 0 and BIND == {"Acme/app": ("home_u1", "plugin_map")} and "your personal space" in out, out)
rc, out, err = space("--unmap-repo", cwd=app)
check("unmap-repo: sends workspace null and says the default applies", rc == 0 and BIND == {}
      and [c for c in calls("/me/project-binding") if c[0] == "POST"][-1][3] == {"repo": "Acme/app", "workspace": None}
      and "no longer mapped" in out, out)
rc, out, err = space("--map-repo", "team-alpha", cwd=outside)
check("map-repo outside a repository: refuses, nothing sent", rc == 1 and "not inside a git repository" in out
      and BIND == {}, out)
# a binding share_project wrote (no source) is not a mapping for new chats
BIND["Acme/app"] = ("project_1a2b3c4d_shared", None)
rc, out, err = space("--show-repo", cwd=app)
check("show-repo with a non-plugin binding: not mapped, default applies, the link is explained without assuming a share",
      rc == 0 and "Repository Acme/app is not mapped" in out and "your default space: personal." in out
      and "from a shared project, or a mapping saved before an update" in out and "--map-repo <space>" in out
      and "project_1a2b3c4d_shared" not in out, out + err)
# F8: unmap leaves a non-plugin binding alone
CALLS.clear()
rc, out, err = space("--unmap-repo", cwd=app)
check("unmap-repo with only a non-plugin binding: says there's no mapping, leaves the record, posts nothing",
      rc == 0 and "has no mapping to remove" in out and "left as it is" in out
      and BIND == {"Acme/app": ("project_1a2b3c4d_shared", None)}
      and not [c for c in calls("/me/project-binding") if c[0] == "POST"], out + err)
# F8: map over a non-plugin binding says it replaced it
rc, out, err = space("--map-repo", "team-alpha", cwd=app)
check("map-repo over a non-plugin binding: maps and says it replaced the shared-project link",
      rc == 0 and BIND == {"Acme/app": ("team-alpha", "plugin_map")} and "This replaced the repository's shared-project link" in out, out + err)
rc, out, err = space("--map-repo", "personal", cwd=app)
check("map-repo over the user's own mapping: no 'replaced' line", rc == 0 and "replaced" not in out, out)
# F1: mapped, but the user is no longer a member of the space
BIND["Acme/app"] = ("team-alpha", "plugin_map"); UNREACHABLE.add("team-alpha")
rc, out, err = space("--show-repo", cwd=app)
check("show-repo, mapped but no longer a member: says so and that new chats use the default",
      rc == 0 and "is mapped to Team Alpha" in out and "you're no longer a member of that space" in out
      and "your default space: personal." in out and "begin in that space" not in out, out + err)
UNREACHABLE.clear()
rc, out, err = space("--unmap-repo", cwd=app)
check("unmap-repo with the user's own mapping: removed", rc == 0 and BIND == {} and "no longer mapped" in out, out)
# F9: a multi-word space name, typed with or without quotes
rc, out, err = space("--map-repo", "Team", "Alpha", cwd=app)
check("map-repo Team Alpha (unquoted words): maps to the team space", rc == 0 and BIND == {"Acme/app": ("team-alpha", "plugin_map")}, out + err)
BIND.clear()
_cmd = open(os.path.join(HERE, "..", "commands", "space.md")).read().split("!`", 1)[1].split("`", 1)[0]
for typed in ('--map-repo "Team Alpha"', "--map-repo Team Alpha"):
    BIND.clear()
    line = (_cmd.replace("${CLAUDE_PLUGIN_ROOT}", os.path.dirname(HERE)).replace("${CLAUDE_SESSION_ID}", SID)
                .replace("$ARGUMENTS", typed))          # Claude Code substitutes $ARGUMENTS as text
    p = subprocess.run(["bash", "-c", line], env=env(), cwd=app, capture_output=True, text=True, timeout=60)
    check(f"/assertion:space {typed}: the command line maps to the team space",
          p.returncode == 0 and BIND == {"Acme/app": ("team-alpha", "plugin_map")}, p.stdout + p.stderr)
BIND.clear()
# a memory server that predates binding sources: the mapping is saved but can't start chats yet
OLD_SERVER[0] = True
rc, out, err = space("--map-repo", "Team Alpha", cwd=app)
check("map-repo on an older server: saved, but says new chats still use the default",
      rc == 0 and "Mapped repository Acme/app" in out and "doesn't start chats from a mapping yet" in out
      and "New chats you start in this repository" not in out, out + err)
rc, out, err = space("--show-repo", cwd=app)
check("show-repo on an older server: mapping saved but not used for new chats until the server update",
      rc == 0 and "has a mapping saved to Team Alpha" in out and "doesn't use mappings for new chats yet" in out
      and "begin in that space" not in out, out + err)
rc, out, err = space("--unmap-repo", cwd=app)
check("unmap-repo on an older server: removes nothing and says why", rc == 1 and "nothing was removed" in out
      and BIND.get("Acme/app", (None,))[0] == "team-alpha", out + err)
OLD_SERVER[0] = False; BIND.clear()
rc, out, err = space("--map-repo", "x", "--unmap-repo", cwd=app)
check("map-repo and unmap-repo together: refused by the parser", rc != 0)

# ---- 6b. the hints name each client's own way to act -----------------------------------------
# Claude Code and Cursor: their slash command, unchanged. Codex has no slash command, only the
# assertion-space skill, so its hints are requests in words that the skill maps to the command.
HOW = {
    "claude-code": dict(
        map_it="Map it: /assertion:space --map-repo <space>. Remove the mapping: /assertion:space --unmap-repo.",
        move='This chat stays where it is; to move it now: /assertion:space "Team Alpha". Undo: /assertion:space --unmap-repo.',
        other="Run /assertion:space --map-repo <space> to choose a space for new chats.",
        listing="Switch this session: /assertion:space <name>. Back to your own: /assertion:space personal.",
        undo_switch="Undo: /assertion:space personal",
        undo_old="Undo: /assertion:space --unmap-repo."),
    "cursor": dict(
        map_it="Map it: /assertion-space --map-repo <space>. Remove the mapping: /assertion-space --unmap-repo.",
        move='This chat stays where it is; to move it now: /assertion-space "Team Alpha". Undo: /assertion-space --unmap-repo.',
        other="Run /assertion-space --map-repo <space> to choose a space for new chats.",
        listing="Switch this session: /assertion-space <name>. Back to your own: /assertion-space personal.",
        undo_switch="Undo: /assertion-space personal",
        undo_old="Undo: /assertion-space --unmap-repo."),
    "codex": dict(
        map_it='Map it: ask Codex to "map this repo to <space>" (assertion-space skill). Remove the mapping: ask Codex to "unmap this repo".',
        move='This chat stays where it is; to move it now: ask Codex to switch to "Team Alpha". Undo: ask Codex to "unmap this repo".',
        other='To choose a space for new chats, ask Codex to "map this repo to <space>" (assertion-space skill).',
        listing='Switch this session: ask Codex to "switch to <name>" (assertion-space skill). Back to your own: ask Codex to "switch to personal".',
        undo_switch='Undo: ask Codex to "switch to personal"',
        undo_old='Undo: ask Codex to "unmap this repo".'),
}
for client, want in HOW.items():
    def sp(*args):
        return script("assertion.py", None, ("space", "--client", client, *args), cwd=app)
    BIND.clear()
    outs = {}
    outs["map_it"] = sp("--show-repo")[1]
    outs["move"] = sp("--map-repo", "Team Alpha")[1]
    BIND["Acme/app"] = ("project_1a2b3c4d_shared", None)
    outs["other"] = sp("--show-repo")[1]
    BIND.clear()
    outs["listing"] = sp()[1]
    outs["undo_switch"] = sp("team-alpha")[1]
    OLD_SERVER[0] = True
    outs["undo_old"] = sp("--map-repo", "Team Alpha")[1]
    OLD_SERVER[0] = False; BIND.clear()
    for k, line in want.items():
        check(f"hint ({client}, {k}): {line}", line in outs[k].splitlines() or any(line in l for l in outs[k].splitlines()), outs[k])
    allout = "\n".join(outs.values())
    if client == "codex":
        check("hint (codex): never 'the assertion-space skill <args>' or a slash command",
              "the assertion-space skill" not in allout and "/assertion" not in allout and "--map-repo" not in allout
              and "--unmap-repo" not in allout, allout)
# the Codex skill tells the model how to turn those requests into the command
_skill = open(os.path.join(HERE, "..", "codex", "skills", "assertion-space", "SKILL.md")).read()
check("codex skill: 'map this repo to X' -> --map-repo, 'unmap this repo' -> --unmap-repo, 'switch to X' -> the name",
      "map this repo to" in _skill and "unmap this repo" in _skill and "switch to" in _skill
      and '--map-repo "X"' in _skill and "--unmap-repo" in _skill and "--show-repo" in _skill, _skill)

shutil.rmtree(T, ignore_errors=True); shutil.rmtree(HOME, ignore_errors=True)
print("ALL PASS" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
