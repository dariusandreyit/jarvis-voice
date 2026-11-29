"""Watch every Claude Code session on this PC: the desktop app's Code tab,
terminals, and the ones Jarvis starts.

Two sources, both plain files written by Claude Code itself:

* ``~/.claude/sessions/<pid>.json`` — the live roster. One file per running
  ``claude`` process, with ``status`` (busy / idle / waiting), ``waitingFor``,
  the session's ``name`` and its ``cwd``.
* ``~/.claude/projects/<encoded cwd>/<sessionId>.jsonl`` — the transcript, from
  which we read what Claude last said and what it is waiting on.

Everything here is read-only and failure tolerant: files are read while other
processes are writing them.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .config import CLAUDE_DIR
from .winproc import pid_alive

TAIL_BYTES = 400_000

WORKING = "working"
IDLE = "idle"
NEEDS_YOU = "needs you"
GONE = "gone"


def encode_cwd(cwd: str) -> str:
    """Claude Code's transcript folder name: every non-alphanumeric becomes '-'."""
    return re.sub(r"[^a-zA-Z0-9]", "-", cwd)


def transcript_path(cwd: str, session_id: str) -> Path | None:
    p = CLAUDE_DIR / "projects" / encode_cwd(cwd) / f"{session_id}.jsonl"
    if p.exists():
        return p
    hits = list((CLAUDE_DIR / "projects").glob(f"*/{session_id}.jsonl"))
    return hits[0] if hits else None


# ── transcript reading ──────────────────────────────────────────────────────

@dataclass
class Recap:
    exists: bool = False
    title: str | None = None
    last_prompt: str | None = None
    final_text: str = ""                 # Claude's text since the last prompt
    pending_tool: str | None = None      # a tool_use with no result yet
    pending_input: dict = field(default_factory=dict)
    recent_tools: list[str] = field(default_factory=list)


def _tail_objects(path: Path, nbytes: int = TAIL_BYTES) -> list[dict]:
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            if size > nbytes:
                f.seek(size - nbytes)
                f.readline()                 # drop the partial first line
            data = f.read()
    except OSError:
        return []
    out = []
    for line in data.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue                          # mid-write
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _is_real_prompt(obj: dict) -> str | None:
    """The text of a user turn a person (or Jarvis) typed, else None."""
    if obj.get("type") != "user" or obj.get("isSidechain") or obj.get("isMeta"):
        return None
    content = (obj.get("message") or {}).get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        text = " ".join(b.get("text", "") for b in content
                        if isinstance(b, dict) and b.get("type") == "text")
    else:
        return None
    text = text.strip()
    if not text or text.startswith("<command-") or text.startswith("<local-command"):
        return None
    return text


def recap_from(objs: list[dict]) -> Recap:
    r = Recap(exists=bool(objs))
    last_prompt_idx = -1
    for i, o in enumerate(objs):
        t = o.get("type")
        if t == "custom-title" and o.get("customTitle"):
            r.title = str(o["customTitle"])
        p = _is_real_prompt(o)
        if p is not None:
            r.last_prompt = p
            last_prompt_idx = i
    texts: list[str] = []
    open_tools: dict[str, tuple[str, dict]] = {}
    for o in objs[last_prompt_idx + 1:]:
        if o.get("isSidechain"):
            continue
        content = (o.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        if o.get("type") == "assistant":
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and b.get("text", "").strip():
                    texts.append(b["text"].strip())
                elif b.get("type") == "tool_use":
                    name = str(b.get("name", ""))
                    r.recent_tools.append(name)
                    open_tools[str(b.get("id"))] = (name, b.get("input") or {})
        elif o.get("type") == "user":
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    open_tools.pop(str(b.get("tool_use_id")), None)
    # The final answer is the text after the last tool call, if there is any;
    # otherwise everything said this turn.
    r.final_text = texts[-1] if texts else ""
    if open_tools:
        name, inp = list(open_tools.values())[-1]
        r.pending_tool, r.pending_input = name, inp if isinstance(inp, dict) else {}
    r.recent_tools = r.recent_tools[-8:]
    return r


def read_recap(cwd: str, session_id: str) -> Recap:
    p = transcript_path(cwd, session_id)
    if not p:
        return Recap()
    return recap_from(_tail_objects(p))


_URL_RE = re.compile(r"\S+://\S+")


def looks_like_question(text: str | None) -> bool:
    if not text:
        return False
    cleaned = _URL_RE.sub(" ", text).rstrip()
    if cleaned.endswith("?"):
        return True
    return any(l.rstrip().endswith("?") for l in cleaned.splitlines()[-6:])


def describe_pending(tool: str | None, inp: dict) -> str | None:
    """A short, speakable description of what Claude is waiting on."""
    if not tool:
        return None
    if tool == "AskUserQuestion":
        qs = inp.get("questions") or []
        parts = []
        for q in qs[:3]:
            opts = [o.get("label", "") for o in (q.get("options") or [])]
            parts.append(f"{q.get('question', '')} Options: {', '.join(opts)}." if opts
                         else str(q.get("question", "")))
        return " ".join(parts) or "a question"
    if tool == "ExitPlanMode":
        return "approval of its plan"
    if tool == "Bash":
        return f"permission to run: {str(inp.get('command', ''))[:160]}"
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        return f"permission to edit {Path(str(inp.get('file_path', 'a file'))).name}"
    return f"permission to use {tool}"


# ── the roster ──────────────────────────────────────────────────────────────

@dataclass
class Session:
    session_id: str
    pid: int
    cwd: str
    name: str
    status: str | None
    waiting_for: str | None
    entrypoint: str
    kind: str
    updated: float
    alive: bool = True

    @property
    def project(self) -> str:
        return Path(self.cwd).name or self.cwd

    @property
    def origin(self) -> str:
        if self.entrypoint == "claude-desktop":
            return "desktop app"
        if self.entrypoint.startswith("sdk"):
            return "jarvis"
        return "terminal"

    @property
    def state(self) -> str:
        if not self.alive:
            return GONE
        if self.waiting_for or self.status == "waiting":
            return NEEDS_YOU
        if self.status == "busy":
            return WORKING
        return IDLE


def read_roster() -> list[Session]:
    out = []
    folder = CLAUDE_DIR / "sessions"
    for f in folder.glob("*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            s = Session(
                session_id=str(d["sessionId"]), pid=int(d["pid"]), cwd=str(d["cwd"]),
                name=str(d.get("name") or Path(str(d["cwd"])).name),
                status=d.get("status"), waiting_for=d.get("waitingFor"),
                entrypoint=str(d.get("entrypoint", "cli")), kind=str(d.get("kind", "")),
                updated=float(d.get("statusUpdatedAt") or d.get("updatedAt") or 0) / 1000,
            )
        except (OSError, ValueError, KeyError, TypeError):
            continue
        s.alive = pid_alive(s.pid)
        if s.alive:
            out.append(s)
    # One conversation can have several processes; keep the freshest.
    best: dict[str, Session] = {}
    for s in out:
        if s.session_id not in best or s.updated > best[s.session_id].updated:
            best[s.session_id] = s
    return sorted(best.values(), key=lambda s: -s.updated)


def find_session(sessions: list[Session], ref: str) -> Session | None:
    """Match a spoken reference against session names and project folders."""
    ref = ref.lower().strip()
    if not ref:
        return None
    for s in sessions:
        if s.session_id == ref or s.session_id.startswith(ref):
            return s
    words = set(re.findall(r"[a-z0-9]+", ref)) - {"the", "session", "project", "my", "in", "a"}
    scored = []
    for s in sessions:
        hay = f"{s.name} {s.project}".lower()
        if ref in hay:
            scored.append((100, s))
            continue
        hw = set(re.findall(r"[a-z0-9]+", hay))
        n = len(words & hw)
        if n:
            scored.append((n, s))
    scored.sort(key=lambda t: (-t[0], -t[1].updated))
    return scored[0][1] if scored else None


# ── the watcher ─────────────────────────────────────────────────────────────

@dataclass
class SessionEvent:
    kind: str            # "finished" | "question" | "needs_you"
    session: Session
    recap: Recap
    detail: str | None = None


class SessionWatcher:
    """Polls the roster and reports transitions worth saying out loud."""

    def __init__(self, on_event: Callable[[SessionEvent], None], interval: float = 1.0):
        self.on_event = on_event
        self.interval = interval
        self.ignore: set[str] = set()          # session ids Jarvis reports itself
        self.ignore_cwds: set[str] = set()
        self._last: dict[str, str] = {}
        self._idle_since: dict[str, float] = {}
        self._stop = threading.Event()
        self.snapshot: list[Session] = []

    def _ignored(self, s: Session) -> bool:
        return s.session_id in self.ignore or \
            any(s.cwd.lower().rstrip("\\/") == c.lower().rstrip("\\/") for c in self.ignore_cwds)

    def poll_once(self) -> None:
        now = time.time()
        sessions = read_roster()
        self.snapshot = sessions
        seen = set()
        for s in sessions:
            seen.add(s.session_id)
            prev = self._last.get(s.session_id)
            cur = s.state
            if prev is None:
                self._last[s.session_id] = cur      # first sight: no announcement
                continue
            if self._ignored(s):
                self._last[s.session_id] = cur
                continue
            if cur == NEEDS_YOU and prev != NEEDS_YOU:
                rc = read_recap(s.cwd, s.session_id)
                detail = describe_pending(rc.pending_tool, rc.pending_input) or s.waiting_for
                self.on_event(SessionEvent("needs_you", s, rc, detail))
                self._last[s.session_id] = cur
            elif cur == IDLE and prev == WORKING:
                # Debounce: idle must hold for one more poll before we call it done.
                since = self._idle_since.setdefault(s.session_id, now)
                if now - since >= self.interval * 1.5:
                    self._idle_since.pop(s.session_id, None)
                    rc = read_recap(s.cwd, s.session_id)
                    if rc.pending_tool in ("AskUserQuestion", "ExitPlanMode") or \
                            looks_like_question(rc.final_text):
                        detail = describe_pending(rc.pending_tool, rc.pending_input)
                        self.on_event(SessionEvent("question", s, rc, detail))
                    else:
                        self.on_event(SessionEvent("finished", s, rc))
                    self._last[s.session_id] = cur
            else:
                self._idle_since.pop(s.session_id, None)
                self._last[s.session_id] = cur
        for sid in list(self._last):
            if sid not in seen:
                self._last.pop(sid, None)

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as e:                 # never let the watcher die
                print(f"[watch] {e}")
            self._stop.wait(self.interval)

    def start(self) -> None:
        threading.Thread(target=self.run, daemon=True, name="session-watch").start()

    def stop(self) -> None:
        self._stop.set()
