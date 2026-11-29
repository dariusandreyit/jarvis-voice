"""Claude Code sessions that Jarvis runs itself, through the Claude Agent SDK.

These are real Claude Code sessions (same engine, same login, your project's
CLAUDE.md and settings), but Jarvis holds the other end of the pipe, so:
* every message streams back to Jarvis as it happens,
* permission prompts and Claude's questions come to Jarvis, who asks you out
  loud and passes your spoken answer back,
* when Claude finishes, Jarvis gets the final answer to summarise.

The transcripts land in ~/.claude/projects like any other session, so you can
pick one up later in a terminal with `claude --resume <id>`.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ToolPermissionContext,
    ToolUseBlock,
)

from .sessions import describe_pending

# ask(kind, text, options) -> the user's spoken answer
AskFn = Callable[[str, str, list[str]], Awaitable[str]]
DoneFn = Callable[["JarvisSession", str, bool], Awaitable[None]]


_MODELS = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5",
           "haiku": "claude-haiku-5-5", "fable": "claude-fable-5-2"}
_EFFORTS = ("xhigh", "medium", "high", "low", "max")      # xhigh before high


def resolve_model(said: str | None) -> str | None:
    """'opus' / 'Sonnet 5.5' / a full id -> a model id; None keeps your default."""
    if not said:
        return None
    s = said.strip().lower()
    if s.startswith("claude-"):
        return s
    return next((v for k, v in _MODELS.items() if k in s), None)


def resolve_effort(said: str | None) -> str | None:
    """'low' / 'extra high' / 'maximum' -> an effort level; None keeps your default."""
    if not said:
        return None
    s = said.strip().lower().replace("extra high", "xhigh").replace("extra-high", "xhigh")
    s = s.replace("maximum", "max")
    return next((e for e in _EFFORTS if e in s), None)


@dataclass
class JarvisSession:
    name: str
    cwd: str
    permission_mode: str
    ask: AskFn
    on_done: DoneFn
    session_id: str | None = None
    model: str | None = None                 # None = your Claude Code default
    effort: str | None = None
    state: str = "idle"                      # idle / working / needs you
    last_text: str = ""
    last_prompt: str = ""
    tools_used: list[str] = field(default_factory=list)
    _client: ClaudeSDKClient | None = None

    async def _can_use_tool(self, tool: str, inp: dict, ctx: ToolPermissionContext):
        if tool == "AskUserQuestion":
            self.state = "needs you"
            answers = {}
            for q in inp.get("questions") or []:
                labels = [o.get("label", "") for o in (q.get("options") or [])]
                said = await self.ask("question", f"Claude asks: {q.get('question', '')}", labels)
                answers[q.get("question", "")] = _pick_option(said, labels)
            self.state = "working"
            return PermissionResultAllow(updated_input={**inp, "answers": answers})
        self.state = "needs you"
        what = ctx.title or describe_pending(tool, inp) or f"use {tool}"
        said = await self.ask("permission", f"In {self.name}, Claude wants {what}. Allow it?",
                              ["yes", "no"])
        self.state = "working"
        if said == "yes":
            return PermissionResultAllow()
        return PermissionResultDeny(message=f"The user said no. {said if said != 'no' else ''}".strip())

    def __post_init__(self):
        self._queue: asyncio.Queue = asyncio.Queue()
        self._worker = asyncio.create_task(self._work())

    def _options(self) -> ClaudeAgentOptions:
        return ClaudeAgentOptions(
            max_buffer_size=32 * 1024 * 1024,   # screenshots and big replies
            cwd=self.cwd,
            resume=self.session_id,
            permission_mode=self.permission_mode,
            can_use_tool=self._can_use_tool,
            setting_sources=["user", "project", "local"],   # behave like your normal Claude Code
            model=resolve_model(self.model),
            effort=resolve_effort(self.effort),
        )

    async def _work(self) -> None:
        """Owns the SDK client: one prompt at a time, each read to its result."""
        while True:
            prompt = await self._queue.get()
            if prompt is None:
                break
            try:
                if self._client is None:
                    self._client = ClaudeSDKClient(self._options())
                    await self._client.connect()
                self.last_prompt = prompt
                self.state = "working"
                self.tools_used = []
                await self._client.query(prompt)
                texts: list[str] = []
                async for msg in self._client.receive_response():
                    if isinstance(msg, SystemMessage) and msg.subtype == "init":
                        self.session_id = msg.data.get("session_id", self.session_id)
                    elif isinstance(msg, AssistantMessage):
                        if msg.parent_tool_use_id:
                            continue                 # a subagent's inner chatter
                        for blk in msg.content:
                            if isinstance(blk, TextBlock) and blk.text.strip():
                                texts.append(blk.text.strip())
                            elif isinstance(blk, ToolUseBlock):
                                self.tools_used.append(blk.name)
                    elif isinstance(msg, ResultMessage):
                        self.session_id = msg.session_id or self.session_id
                        final = msg.result or (texts[-1] if texts else "")
                        self.last_text = final
                        self.state = "idle"
                        await self.on_done(self, final, bool(msg.is_error))
            except Exception as e:
                self.state = "idle"
                await self._drop_client()
                await self.on_done(self, f"The session stopped with an error: {e}", True)

    async def send(self, prompt: str) -> None:
        """Queue a prompt. If Claude is mid-task it runs right after."""
        await self._queue.put(prompt)

    async def interrupt(self) -> None:
        if self._client and self.state != "idle":
            try:
                await self._client.interrupt()
            except Exception:
                pass

    async def _drop_client(self) -> None:
        if self._client:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None

    async def close(self) -> None:
        await self._queue.put(None)
        await self._drop_client()


def _pick_option(said: str, labels: list[str]) -> str:
    """Map a spoken answer to one of the option labels, or keep it as free text."""
    import re
    s = said.lower().strip()
    words = re.findall(r"[a-z0-9]+", s)
    ordinals = {"first": 0, "second": 1, "third": 2, "fourth": 3, "last": len(labels) - 1}
    numbers = {"one": 0, "1": 0, "two": 1, "2": 1, "three": 2, "3": 2, "four": 3, "4": 3}
    for w in words:
        if w in ordinals and 0 <= ordinals[w] < len(labels):
            return labels[ordinals[w]]
    for i, w in enumerate(words):
        if w in numbers and numbers[w] < len(labels) and \
                (len(words) <= 2 or (i and words[i - 1] in ("option", "number"))):
            return labels[numbers[w]]
    for lab in labels:
        if lab and lab.lower() in s:
            return lab
    for lab in labels:
        words = [w for w in lab.lower().split() if len(w) > 3]
        if words and any(w in s for w in words):
            return lab
    return said


class Runner:
    def __init__(self, ask: AskFn, on_done: DoneFn, permission_mode: str = "acceptEdits"):
        self.ask = ask
        self.on_done = on_done
        self.permission_mode = permission_mode
        self.sessions: dict[str, JarvisSession] = {}

    def get(self, name: str | None) -> JarvisSession | None:
        if not name:
            return None
        n = name.lower()
        for k, s in self.sessions.items():
            if n in k.lower() or k.lower() in n:
                return s
        return None

    async def start(self, project_path: str, prompt: str, name: str | None = None,
                    model: str | None = None, effort: str | None = None) -> JarvisSession:
        path = Path(project_path).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        base = name or path.name
        label, i = base, 2
        while label in self.sessions:
            label, i = f"{base} {i}", i + 1
        s = JarvisSession(name=label, cwd=str(path), permission_mode=self.permission_mode,
                          ask=self.ask, on_done=self.on_done, model=model, effort=effort)
        self.sessions[label] = s
        await s.send(prompt)
        return s

    async def close_all(self) -> None:
        for s in self.sessions.values():
            await s.close()
