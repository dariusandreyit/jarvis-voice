"""The brain: one long-lived Claude Code process that understands you.

It runs on your Claude subscription (the same login as Claude Code), keeps
the conversation in memory between turns, and reaches Jarvis's abilities as
in-process MCP tools.

Speed: Sonnet 5.5 at low effort, and the reply is streamed token by token, so
the first sentence is spoken while the rest is still being written. Your
turns jump ahead of background reports, and an interrupted turn stops at once.
"""

from __future__ import annotations

import asyncio
import itertools
import re
import time
import warnings
from pathlib import Path
from typing import Callable

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    StreamEvent,
    SystemMessage,
    TextBlock,
)

from .config import HOME

PERSONA = Path(__file__).with_name("persona.md")
SESSION_FILE = HOME / "brain_session.txt"
# Our allow-list deliberately pre-approves these; the callback catches the rest.
warnings.filterwarnings("ignore", message="can_use_tool will not be invoked")
READ_ONLY = ["Read", "Glob", "Grep", "WebSearch", "WebFetch"]

USER, EVENT = 0, 1                           # queue priorities: you first
_SENTENCE_END = re.compile(r"[.!?](?=\s)")


class Brain:
    def __init__(self, model: str, user_name: str, mcp_server, tool_names: list[str],
                 speak: Callable[[str], None], effort: str | None = "low"):
        self.model = model
        self.effort = effort
        self.user_name = user_name
        self.server = mcp_server
        self.tool_names = tool_names
        self.speak = speak
        self._client: ClaudeSDKClient | None = None
        self.session_id: str | None = None
        self.busy = False
        self.origin = "user"                 # who started the turn being processed
        self._seq = itertools.count()
        self._cancelled = False
        self.last_tag: str | None = None      # reply / brief / silent, for the last turn
        self.context_tokens = 0               # how much history each reply re-reads
        self.recent: list[str] = _load_recent()   # last few exchanges, carried into a fresh brain

    # ── keeping him light ──
    def note(self, who: str, text: str) -> None:
        """Remember an exchange line, so a fresh brain knows where we left off."""
        text = re.sub(r"\s+", " ", text).strip()
        if not text:
            return
        self.recent.append(f"{who}: {text[:400]}")
        self.recent = self.recent[-RECENT_LINES:]
        try:
            RECENT_FILE.write_text("\n".join(self.recent), encoding="utf-8")
        except OSError:
            pass

    def _needs_fresh(self) -> bool:
        """A long day of history (and old screenshots) slows every reply: start over
        once it's heavy, or on a new day. Memory and the last exchanges carry over."""
        if self.context_tokens > FRESH_AFTER_TOKENS:
            return True
        sid, day = _read_session()
        if sid and not day:
            return True                       # from before days were tracked
        return bool(day) and day != time.strftime("%Y-%m-%d")

    def _system_prompt(self) -> str:
        mem_file = HOME / "memory.md"
        memory = mem_file.read_text(encoding="utf-8").strip() if mem_file.exists() else "(nothing yet)"
        addr_file = HOME / "addressing.md"
        lines = addr_file.read_text(encoding="utf-8").splitlines()[-15:] if addr_file.exists() else []
        addressing = "\n".join(lines) or "(none yet)"
        about_file = HOME / "about-you.md"
        about = about_file.read_text(encoding="utf-8").strip() if about_file.exists() else ABOUT_DEFAULT
        learning = {"yes": "ON", "no": "OFF"}.get(
            getattr(self, "learning", lambda: "ask")(), "not decided yet (they'll be asked)")
        prompt = PERSONA.read_text(encoding="utf-8").replace("{about_you}", about) \
            .replace("{learning}", learning) \
            .replace("{user}", self.user_name) \
            .replace("{memory}", memory).replace("{addressing}", addressing)
        if self.recent:
            prompt += ("\n\n# Where you two left off (your last exchanges, most recent last)\n"
                       + "\n".join(self.recent))
        return prompt

    async def _gate(self, tool: str, inp: dict, ctx):
        if tool in READ_ONLY or tool in self.tool_names:
            return PermissionResultAllow()
        return PermissionResultDeny(
            message="Jarvis doesn't edit files or run commands itself. Send coding work to "
                    "Claude Code with send_to_claude.")

    async def connect(self, resume: bool = True) -> None:
        resume_id = None
        if resume and not self._needs_fresh():
            resume_id = _read_session()[0]
        if not resume_id:
            self.context_tokens = 0
            _write_session("", time.strftime("%Y-%m-%d"))   # a new brain starts today
        opts = ClaudeAgentOptions(
            max_buffer_size=32 * 1024 * 1024,   # screenshots and big replies
            model=self.model,
            effort=self.effort,
            system_prompt=self._system_prompt(),
            cwd=str(HOME),
            mcp_servers={"jarvis": self.server},
            strict_mcp_config=True,
            tools=READ_ONLY,
            allowed_tools=READ_ONLY + self.tool_names,
            can_use_tool=self._gate,
            setting_sources=[],              # not your CLAUDE.md/hooks: Jarvis is its own agent
            skills=[],
            resume=resume_id,
            max_turns=25,
            include_partial_messages=True,   # stream tokens so speech starts early
        )
        self._client = ClaudeSDKClient(opts)
        try:
            await self._client.connect()
        except Exception:
            if resume_id:                    # a stale session id: start fresh
                SESSION_FILE.unlink(missing_ok=True)
                return await self.connect(resume=False)
            raise

    async def start(self) -> None:
        """Run the worker that owns the SDK client (it must live in one task)."""
        self._queue: asyncio.PriorityQueue = asyncio.PriorityQueue()
        self._worker = asyncio.create_task(self._work())

    async def _work(self) -> None:
        while True:
            _prio, _n, item, fut = await self._queue.get()
            if item is None:                 # reset request
                SESSION_FILE.unlink(missing_ok=True)
                await self.close()
                try:
                    await self.connect(resume=False)
                    fut.set_result("")
                except Exception as e:
                    fut.set_exception(e)
                continue
            try:
                fut.set_result(await self._turn(item))
            except Exception as e:
                if not fut.done():
                    fut.set_exception(e)

    async def reset(self) -> None:
        self.recent = []                       # "fresh start": forget the chat too
        RECENT_FILE.unlink(missing_ok=True)
        fut = asyncio.get_running_loop().create_future()
        await self._queue.put((USER, next(self._seq), None, fut))
        await fut

    async def turn(self, text: str, origin: str = "user") -> str:
        """Send one message; the reply is spoken as it streams. Returns the full reply.

        origin is "user" for your spoken words and "event" for watcher reports;
        tools refuse to act during "event" turns, and your turns go first.
        """
        fut = asyncio.get_running_loop().create_future()
        prio = USER if origin == "user" else EVENT
        await self._queue.put((prio, next(self._seq), (text, origin), fut))
        return await fut

    def drop_queued_events(self) -> None:
        """Forget reports that haven't been spoken yet (you started talking)."""
        keep = []
        while not self._queue.empty():
            entry = self._queue.get_nowait()
            if entry[2] is not None and entry[2][1] == "event":
                entry[3].set_result("")
            else:
                keep.append(entry)
        for e in keep:
            self._queue.put_nowait(e)

    async def _turn(self, item) -> str:
        """One turn. If it crashes, reconnect and try once more, telling the brain
        what went wrong so it can take another route; if that fails too, explain."""
        text, origin = item
        reply, err = await self._attempt(text, origin)
        if err is None or self._cancelled:
            return reply
        print(f"[brain] error, retrying: {err!r}")
        await self.close()
        note = (f"(System note, not from the user: your previous attempt at this crashed with "
                f"{_plain_error(err)}. Continue the task a different way, avoiding what caused "
                f"it. If you can't, tell the user in one or two sentences what is blocking you "
                f"and ask what to do.)\n")
        reply2, err2 = await self._attempt(note + text, origin)
        if err2 is not None and not self._cancelled:
            print(f"[brain] error again: {err2!r}")
            await self.close()
            self.speak(f"I've hit a snag: {_plain_error(err2)}. Want me to try another way, "
                       "or leave it?")
        return " ".join(x for x in (reply, reply2) if x)

    async def _attempt(self, text: str, origin: str) -> tuple[str, Exception | None]:
        self.origin = origin
        if self._client is not None and self._needs_fresh():
            print(f"[brain] starting fresh ({self.context_tokens} tokens of history)")
            await self.close()
            _write_session("", "")
            self.context_tokens = 0
        if self._client is None:
            try:
                await self.connect()
            except Exception as e:
                return "", e
        self.busy = True
        self._cancelled = False
        self.last_tag = None
        spoken: list[str] = []
        buf = ""
        streamed_this_message = False
        tag_checked = False                  # has this text block's [reply]/[silent] been read?
        muted = False                        # [silent]: say nothing for this block

        def flush(final: bool = False) -> None:
            nonlocal buf, tag_checked, muted
            if not tag_checked:
                head = buf.lstrip()
                if head.startswith("[") and "]" not in head and len(head) < 16 and not final:
                    return                   # the tag is still arriving
                tag, buf = _strip_tag(buf)
                tag_checked = True
                if tag:
                    self.last_tag = tag
                    muted = tag == "silent"
            if muted:
                buf = ""
                return
            while True:
                m = _SENTENCE_END.search(buf)
                if not m:
                    break
                sentence, buf = buf[: m.end()].strip(), buf[m.end():]
                if sentence and not self._cancelled:
                    spoken.append(sentence)
                    self.speak(sentence)
            if final and buf.strip() and not self._cancelled:
                spoken.append(buf.strip())
                self.speak(buf.strip())
                buf = ""
            elif final:
                buf = ""

        try:
            await self._client.query(text)
            async for msg in self._client.receive_response():
                if isinstance(msg, StreamEvent):
                    if msg.parent_tool_use_id:
                        continue
                    ev = msg.event
                    t = ev.get("type")
                    if t == "message_start":
                        streamed_this_message = False
                    elif t == "content_block_start":
                        tag_checked, muted, buf = False, False, ""
                    elif t == "content_block_delta":
                        delta = ev.get("delta") or {}
                        if delta.get("type") == "text_delta":
                            streamed_this_message = True
                            buf += delta.get("text", "")
                            flush()
                    elif t in ("content_block_stop", "message_stop"):
                        flush(final=True)
                elif isinstance(msg, SystemMessage) and msg.subtype == "init":
                    sid = msg.data.get("session_id")
                    if sid:
                        self.session_id = sid
                        _write_session(sid)
                elif isinstance(msg, AssistantMessage):
                    if msg.parent_tool_use_id:
                        continue
                    u = msg.usage or {}
                    size = sum(int(u.get(k) or 0) for k in (
                        "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                    if size:
                        self.context_tokens = size
                    if msg.error:
                        self.speak(_error_line(msg.error))
                        continue
                    if not streamed_this_message:    # streaming was off or missed: speak whole
                        for b in msg.content:
                            if not isinstance(b, TextBlock):
                                continue
                            tag, said = _strip_tag(b.text)
                            if tag:
                                self.last_tag = tag
                            if tag != "silent" and said.strip() and not self._cancelled:
                                spoken.append(said.strip())
                                self.speak(said.strip())
                    flush(final=True)
                elif isinstance(msg, ResultMessage):
                    if msg.session_id:
                        self.session_id = msg.session_id
                        _write_session(msg.session_id)
        except Exception as e:
            return " ".join(spoken), e
        finally:
            self.busy = False
            if spoken and not self._cancelled:
                self.note("Jarvis", " ".join(spoken))
        return " ".join(spoken), None

    async def interrupt(self) -> None:
        """Stop the current turn (you talked over Jarvis, or said stop)."""
        if self._client and self.busy:
            self._cancelled = True
            try:
                await self._client.interrupt()
            except Exception:
                pass

    async def close(self) -> None:
        if self._client:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None


RECENT_FILE = HOME / "recent.txt"

# Used when the user hasn't written an about-you.md in Jarvis's folder.
ABOUT_DEFAULT = """# How {user} talks
- Spoken language is messy: ignore fillers (uh, um, you know), repeated words and restarts.
  After a self-correction only the last version counts.
- Plans are not commands. "I'll send that later" gets a word at most, never an action. Act
  on clear instructions and direct questions.
- Rhetorical questions, trailing off and thinking aloud need no reply.
- "Yeah", "alright", "go on" mean go ahead with what you just asked. Don't ask again.
- When corrected, say "got it" and fix it. No apology speech.
- "Thanks" followed by silence ends the conversation; don't prompt for more."""
RECENT_LINES = 16
FRESH_AFTER_TOKENS = 40_000              # a fresh brain is about 8k


def _load_recent() -> list[str]:
    try:
        return RECENT_FILE.read_text(encoding="utf-8").splitlines()[-RECENT_LINES:]
    except OSError:
        return []


def _read_session() -> tuple[str | None, str]:
    """(session id, the day that brain started) from brain_session.txt."""
    try:
        lines = SESSION_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None, ""
    sid = lines[0].strip() if lines else ""
    day = lines[1].strip() if len(lines) > 1 else ""
    return (sid or None), day


def _write_session(sid: str, day: str | None = None) -> None:
    if day is None:
        day = _read_session()[1] or time.strftime("%Y-%m-%d")
    try:
        SESSION_FILE.write_text(f"{sid}\n{day}\n", encoding="utf-8")
    except OSError:
        pass


def _error_line(err: str) -> str:
    return {
        "authentication_failed": "I'm not logged in to Claude. Run claude once in a terminal and log in.",
        "rate_limit": "We've hit the Claude usage limit for now.",
        "billing_error": "There's a billing problem with the Claude account.",
    }.get(err, "Claude returned an error.")


def _plain_error(err: Exception) -> str:
    """Say what went wrong in words a person understands."""
    msg = str(err)
    if "buffer size" in msg:
        return "a tool sent back more data than I can take in at once"
    if "timed out" in msg.lower() or isinstance(err, TimeoutError):
        return "something took too long to respond"
    if "not logged in" in msg.lower() or "auth" in msg.lower():
        return "I'm not logged in to Claude"
    if "rate" in msg.lower() and "limit" in msg.lower():
        return "we've hit the Claude usage limit"
    if "ProcessError" in type(err).__name__ or "exit code" in msg:
        return "my Claude connection dropped"
    return "an unexpected error (" + type(err).__name__ + ")"


_TAG = re.compile(r"^\s*\[(reply|brief|silent)\]\s*", re.IGNORECASE)


def _strip_tag(text: str) -> tuple[str | None, str]:
    """Split off the leading [reply] / [brief] / [silent] tag (never spoken)."""
    m = _TAG.match(text)
    if not m:
        return None, text
    return m.group(1).lower(), text[m.end():]
