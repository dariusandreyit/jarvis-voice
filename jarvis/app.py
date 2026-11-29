"""The conductor: ears → understanding → hands/Claude → voice.

Threads: the microphone and speech recognition run in worker threads; all
decisions run on one asyncio loop ("core"); the optional status window runs
on the main thread.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import apps, computer, desktop_app, fastpath
from .audio import Listener, chime, start_hotkey
from .brain import Brain
from .browser import JarvisBrowser
from .callwatch import CallWatcher
from .screengate import ScreenGate
from .config import HOME, Config
from .runner import JarvisSession, Runner, _pick_option
from .sessions import Session, SessionEvent, SessionWatcher, find_session, read_roster
from .stt import Transcriber
from .tools import build as build_tools
from .tts import Speaker

STATE_FILE = HOME / "state.json"


@dataclass
class Pending:
    kind: str                      # confirm_send | confirm_start | permission | question
    prompt: str = ""
    target: dict = field(default_factory=dict)
    options: list[str] = field(default_factory=list)
    future: asyncio.Future | None = None
    session_name: str = ""
    project_path: str = ""
    model: str | None = None       # for confirm_start
    effort: str | None = None
    created: float = field(default_factory=time.time)
    followed_up: bool = False      # he already asked "answer it or scrap it?" about this one


ADDRESSING = HOME / "addressing.md"     # his mistakes about who you were talking to

class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.status = "starting"
        self.log_lines: list[str] = []
        self.loop = asyncio.new_event_loop()
        self.attached: dict = {}
        self.pending: Pending | None = None
        self.dictation = False
        self.compose: list[str] | None = None
        self.paused = False
        self.draft: Pending | None = None          # last staged prompt, until sent/cancelled
        self.open_questions: dict[str, dict] = {}  # session name -> what Claude asked
        self.last_exchange = 0.0                   # when you or Jarvis last spoke
        # Awareness: is a conversation with Jarvis going on right now?
        self.convo_until = 0.0                     # no wake word needed until then
        self._convo_open = False
        self.jarvis_asked_at = 0.0                 # when he last finished a question
        # His last question, while it waits for an answer (see _check_unanswered).
        self._unanswered: dict | None = None
        self._voice_at = 0.0                       # last moment the mic heard a voice
        self._event_session = ""                   # session an event report was about
        self._silent_streak = 0                    # lines in a row that weren't for him
        self._last_silent: tuple[str, float] | None = None
        self._last_answered: tuple[str, float] | None = None
        self.speech_ended_at = 0.0
        # Joining up sentences you pause in the middle of:
        self._hold: dict | None = None             # an unfinished-sounding utterance, waiting
        self._last_turn: dict = {}                 # last thing you said that went to the brain
        self._resume_text: str | None = None       # brain turn cut short because you kept talking
        self._ask_lock: asyncio.Lock | None = None
        self.quit_event = threading.Event()

        self.speaker = Speaker(cfg.tts_engine, cfg.edge_voice, cfg.edge_rate, cfg.sapi_rate,
                               on_start=self._speech_started, on_end=self._speech_ended)
        self.listener = Listener(self._on_audio, device=cfg.mic_device,
                                 silence_seconds=cfg.silence_seconds,
                                 max_seconds=cfg.max_utterance_seconds,
                                 sensitivity=cfg.vad_sensitivity,
                                 on_level=self._on_level,
                                 barge_in=cfg.barge_in,
                                 quick_pause=cfg.quick_pause, long_pause=cfg.long_pause,
                                 on_speech_start=self._on_speech_start,
                                 on_discard=self._on_discard)
        self.stt: Transcriber | None = None
        self.watcher = SessionWatcher(self._on_session_event)
        self.browser = JarvisBrowser(HOME / "browser")   # his own, off-screen
        self.calls = CallWatcher(cfg.call_apps)
        self._game = (0.0, None)                 # (checked at, what you're playing)
        self._timing: dict | None = None         # stage times for the line being answered
        self._finished: float | None = None      # Smart Turn's verdict on the last line
        self._missed: list[tuple[str, float]] = []   # lines ignored lately, for catching up
        self.gate = ScreenGate(log=self.log,     # polite use of your mouse/keyboard
                               gaming=self.gaming)
        self.watcher.ignore_cwds.add(str(HOME))
        self.runner: Runner = None          # created on the loop
        self.brain: Brain = None
        self.level = 0.0

    # ── small helpers ────────────────────────────────────────────────────

    def log(self, line: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.log_lines.append(f"{stamp}  {line}")
        self.log_lines = self.log_lines[-300:]
        print(f"{stamp}  {line}")

    def gaming(self) -> str | None:
        """What you're playing right now, or None. Checked at most twice a second."""
        t, game = self._game
        if time.time() - t > 0.5:
            try:
                game = apps.gaming(getattr(self.cfg, "games", []))
            except Exception:
                game = None
            self._game = (time.time(), game)
        return game

    def say(self, text: str) -> None:
        if text.strip():
            self.log(f"Jarvis: {text}")
            if self._timing is not None and "first" not in self._timing:
                self._timing["first"] = time.time()
            self.speaker.say(text)

    def _speech_started(self) -> None:
        self.listener.muted.set()
        self.status = "speaking"
        t = self._timing
        if t is not None and "first" in t:
            # How long you waited, by stage, measured from when you stopped talking.
            end = t["end"]
            self.log(f"(timing: words {t['text'] - end:.1f}s, reply {t['first'] - end:.1f}s, "
                     f"voice {time.time() - end:.1f}s after you stopped)")
            self._timing = None

    def _speech_ended(self) -> None:
        self.listener.muted.clear()
        now = self.speech_ended_at = self.last_exchange = time.time()
        spoken = self.speaker.last_spoken.strip()
        p = self.pending
        # A question: ends with "?", or he just put one to you that's waiting on your
        # answer (Claude's questions end with "Options: ...").
        fresh_pending = p is not None and not p.followed_up and now - p.created < 30
        if spoken.endswith("?") or fresh_pending:
            self.jarvis_asked_at = now
            self.open_convo(90)                  # he asked you something: wait for it
            if fastpath.FOLLOW_UP not in spoken:
                # The 5-second clock starts now, after he's finished speaking.
                self._unanswered = {
                    "question": spoken, "at": now, "followed_up": False,
                    "session": self._event_session if self.turn_origin == "event" else ""}
        else:
            self.open_convo(60)                  # you often think before carrying on
        self.status = "sleeping" if self.paused else "listening"

    def _on_level(self, rms: float, speech: bool) -> None:
        self.level = rms
        if speech:
            self._voice_at = time.time()         # you're talking: no follow-up mid-sentence
        if speech and self.status == "listening":
            self.status = "hearing"

    def submit(self, coro) -> None:
        asyncio.run_coroutine_threadsafe(coro, self.loop)

    @property
    def turn_origin(self) -> str:
        return self.brain.origin if self.brain else "user"

    def is_own(self, s: Session) -> bool:
        if os.path.normcase(s.cwd.rstrip("\\/")) == os.path.normcase(str(HOME)):
            return True
        return any(js.session_id == s.session_id for js in self.runner.sessions.values())

    def _save_state(self) -> None:
        try:
            STATE_FILE.write_text(json.dumps({"attached": self.attached}), encoding="utf-8")
        except OSError:
            pass

    # ── ears ─────────────────────────────────────────────────────────────

    def _on_speech_start(self, during: bool, t: float) -> None:
        """Listener thread: you just started talking."""
        if self._hold is not None:
            self.loop.call_soon_threadsafe(self._rearm_hold, 12.0)   # the rest is coming
            return
        lt = self._last_turn
        if (not during and lt and t - lt["end"] < self.CONTINUE_GAP
                and self.brain is not None and self.brain.busy and self.brain.origin == "user"):
            # You paused, Jarvis started on the half sentence, and now you're carrying
            # on: stop him before he answers the fragment.
            self._resume_text = lt["text"]
            self.submit(self.brain.interrupt())

    def _on_discard(self) -> None:
        """Listener thread: that was just a noise, not words."""
        self.submit(self._noise_only())

    async def _noise_only(self) -> None:
        if self._hold is not None:
            self._rearm_hold(0.0)
        if self._resume_text:                    # false alarm: answer what you did say
            text, self._resume_text = self._resume_text, None
            await self._brain_user_turn(text)

    def _on_audio(self, audio, forced: bool, during: bool = False,
                  started_at: float | None = None, finished: float | None = None,
                  quiet: float | None = None) -> None:
        if self.stt is None:
            return
        started_at = started_at or time.time()
        quiet = self.cfg.silence_seconds if quiet is None else quiet
        speech_end = started_at + len(audio) / 16000 - quiet
        self._finished = finished                # Smart Turn: did you sound done?
        prev = self.status
        self.status = "transcribing"
        try:
            text = self.stt.transcribe(audio).strip()
        except Exception as e:
            self.log(f"(speech recognition error: {e})")
            text = ""
        if self.status == "transcribing":
            self.status = prev if prev not in ("hearing", "transcribing") else "listening"
        if not text:
            self.submit(self._noise_only())
            return
        near_speech = during or started_at - self.speech_ended_at < 1.0
        if near_speech and self._is_echo(text):
            self.log(f"(heard my own voice, ignored: {text})")
            self.submit(self._noise_only())
            return
        self._timing = {"end": speech_end, "text": time.time()}
        barged = during and self.speaker.speaking
        if barged:
            self.speaker.stop()                  # you talked over him: he stops at once
            self.log("(you cut me off)")
        self.submit(self._incoming(text, forced, started_at, barged, speech_end, finished))

    CONTINUE_GAP = 3.0       # seconds of pause that still count as the same sentence
    HOLD_SECONDS = 1.6       # extra wait after a sentence that sounds unfinished

    async def _incoming(self, text: str, forced: bool, started_at: float, barged: bool,
                        speech_end: float, finished: float | None = None) -> None:
        """Join up a sentence you paused in the middle of, then handle it."""
        h = self._hold
        if h is not None:                        # the rest of a held sentence
            self._hold = None
            if h.get("timer"):
                h["timer"].cancel()
            text = f"{h['text']} {text}"
            forced, barged, started_at = forced or h["forced"], barged or h["barged"], h["started_at"]
        elif (self._resume_text is None and barged and self._last_turn
              and started_at - self._last_turn["end"] < self.CONTINUE_GAP):
            self._resume_text = self._last_turn["text"]   # he answered the half sentence
        if h is None and self._resume_text is not None and fastpath.parse(text) is not None:
            self._resume_text = None             # "stop", "cancel"...: a command, not more words
        if h is None and self._resume_text is not None:  # you kept going after Jarvis started
            if self.brain is not None and self.brain.busy:
                await self.brain.interrupt()
            self.speaker.stop()
            text = f"{self._resume_text} {text}"
            self._resume_text = None
            self.log("(joined with what you said just before)")
            forced = True                        # the first half already woke him
        hold = self._hold_for(text, finished)
        if hold:
            self.status = "listening"
            self.log(f"(waiting for the rest: {text})")
            self._hold = {"text": text, "forced": forced, "barged": barged,
                          "started_at": started_at, "end": speech_end}
            self._rearm_hold(hold)
            return
        await self.handle_text(text, forced, started_at, barged, speech_end)

    def _hold_for(self, text: str, finished: float | None) -> float:
        """Extra seconds to wait for the rest of a sentence (0 = answer now).

        With Smart Turn the pause was already judged from your voice: if you sounded
        mid-thought he's waited long already, and if you sounded done he only waits
        (briefly) when the words stop on "the", "and", "to"... Without it, the old
        text-only check."""
        if finished is None:
            return self.HOLD_SECONDS if fastpath.looks_unfinished(text) else 0.0
        if finished < 0.5:
            return 0.0
        return 0.8 if fastpath.ends_dangling(text) else 0.0

    def _rearm_hold(self, delay: float) -> None:
        h = self._hold
        if h is None:
            return
        if h.get("timer"):
            h["timer"].cancel()

        def fire():
            if self._hold is h:
                self._hold = None
                asyncio.ensure_future(self.handle_text(h["text"], h["forced"], h["started_at"],
                                                       h["barged"], h["end"]))
        h["timer"] = self.loop.call_later(delay, fire)

    def _is_echo(self, text: str) -> bool:
        words = [w for w in fastpath.normalise(text).split() if len(w) > 2]
        if not words:
            return True
        if any(w in ("jarvis", "stop", "wait", "hold") for w in words):
            return False                         # clearly you
        recent = set(fastpath.normalise(" ".join(self.speaker.recent)).split())
        overlap = sum(w in recent for w in words) / len(words)
        return overlap >= 0.6

    def hotkey_pressed(self) -> None:
        """Interrupt Jarvis and listen to the next thing said, no wake word needed."""
        self.speaker.stop()
        self.listener.muted.clear()
        self.listener.force_next()
        self.last_exchange = time.time()
        self.status = "listening"
        self.log("(hotkey: listening)")
        if self.brain:
            self.brain.drop_queued_events()
            self.submit(self.brain.interrupt())

    # ── understanding ────────────────────────────────────────────────────

    # ── your real mouse and keyboard ─────────────────────────────────────

    async def with_screen(self, fn, *args, what: str = "use the screen",
                          keep_focus: bool = False, patient: bool = False, **kw):
        """Run a real mouse/keyboard action politely: wait until you pause, then give
        your window back. patient=True (things you asked for, like sending a prompt)
        waits longer and tells you it's waiting."""
        gate = self.gate
        game = None if gate.granted else self.gaming()
        if patient and game:
            # Hard rule: nothing on your screen mid-game. Wait till you're out, say so.
            self.say("I'll do it when you're out of the game.")
            old, gate.wait_max = gate.wait_max, 600.0
            t0 = time.time()
            try:
                while self.gaming() and time.time() - t0 < 600:
                    await asyncio.sleep(1.0)
                if not self.gaming():
                    self.say("You're out of the game. I'll borrow the screen for a few "
                             "seconds when you pause.")
                gate.wait_max = 90.0
                msg = await gate.acquire(what)
            finally:
                gate.wait_max = old
        elif patient and not gate.granted and gate.user_idle_for() < gate.idle_needed:
            self.say("I'll do it the moment you pause.")
            old, gate.wait_max = gate.wait_max, 90.0
            try:
                msg = await gate.acquire(what)
            finally:
                gate.wait_max = old
        else:
            msg = await gate.acquire(what)
        if msg:
            return msg
        try:
            return await asyncio.to_thread(fn, *args, **kw)
        finally:
            gate.done(keep_focus)

    # ── awareness: are you talking to Jarvis? ───────────────────────────

    def open_convo(self, seconds: float) -> None:
        if self.cfg.awareness == "strict":
            return
        self.convo_until = max(self.convo_until, time.time() + seconds)
        self._convo_open = True

    def close_convo(self, why: str = "") -> None:
        was_open = self._convo_open or self.convo_until > time.time()
        self.convo_until = 0.0
        self._convo_open = False
        if was_open:
            self.log(f"(conversation closed{': ' + why if why else ''}; say Jarvis to start again)")
            if self.cfg.closing_tone:
                chime("close")

    def convo_left(self) -> float:
        return max(0.0, self.convo_until - time.time())

    async def _watch_convo(self) -> None:
        """Notice a conversation running out on its own, and say so with a soft tone."""
        while True:
            await asyncio.sleep(0.5)
            busy = self.speaker.speaking or (self.brain is not None and self.brain.busy) \
                or self._hold is not None or self.status in ("hearing", "transcribing")
            if self._convo_open and not busy and time.time() > self.convo_until:
                self.close_convo()
            self._check_unanswered()

    FOLLOW_UP_AFTER = 5.0      # seconds of quiet after his question
    FOLLOW_UP_WAIT = 60.0      # how long the follow-up waits for "answer" / "scrap it"

    def _check_unanswered(self, now: float | None = None) -> None:
        """He asked something and got no answer: after 5 quiet seconds, ask once whether
        you want to answer or he should scrap it. Silence is never taken as a yes."""
        u = self._unanswered
        if u is None:
            return
        now = now or time.time()
        if u["followed_up"]:
            if now - u["followup_at"] > self.FOLLOW_UP_WAIT:
                self._unanswered = None          # stop waiting; nothing is done for you
            return
        busy = (self.speaker.speaking or self.paused or self._hold is not None
                or self.status in ("hearing", "transcribing", "thinking")
                or (self.brain is not None and self.brain.busy))
        if busy:
            return
        # Counted from his question, or from the last time you made a sound after it.
        if now - max(u["at"], self._voice_at) < self.FOLLOW_UP_AFTER:
            return
        u["followed_up"], u["followup_at"] = True, now
        if self.pending is not None:
            self.pending.followed_up = True      # never chase the same thing twice
        self.log("(no answer to my question)")
        self.say(fastpath.FOLLOW_UP)

    async def _scrap_question(self, u: dict) -> None:
        """"Scrap it": drop the question and whatever was waiting on it."""
        p, self.pending = self.pending, None
        if p is not None:
            if p.future and not p.future.done():
                # Claude asked through him: a permission is denied, a question declined.
                p.future.set_result("no" if p.kind == "permission" else
                                    "The user chose not to answer. Drop this question.")
            if p.kind in ("confirm_send", "confirm_start"):
                self.draft = None                # the staged prompt is NOT sent
        if u.get("session"):
            self.open_questions.pop(u["session"], None)
        if self.brain is not None and hasattr(self.brain, "note"):
            self.brain.note("You", f"(Scrap your question \"{u['question'][:150]}\" and "
                                   "anything waiting on it. Don't bring it up again.)")
        self.jarvis_asked_at = 0.0
        self.convo_until = min(self.convo_until, time.time() + 8)
        self.log("(scrapped the unanswered question)")
        self.say("Scrapped.")

    def _note_addressing(self, kind: str, text: str) -> None:
        """Remember a mistake so the brain's judgement fits how you talk."""
        try:
            with ADDRESSING.open("a", encoding="utf-8") as f:
                f.write(f"- {kind} ({time.strftime('%Y-%m-%d')}): {text[:200]}\n")
        except OSError:
            pass

    async def handle_text(self, text: str, forced: bool = False,
                          started_at: float | None = None, barged: bool = False,
                          speech_end: float | None = None) -> None:
        started_at = started_at or time.time()
        speech_end = speech_end or time.time()
        now = time.time()
        woken, rest = fastpath.strip_wake(text, self.cfg.wake_words)
        said = rest if woken else text
        kind = fastpath.classify(said)
        mode = self.cfg.awareness
        busy_for_you = self.brain is not None and self.brain.busy and self.brain.origin == "user"
        # He just asked you something: your next words are the answer, name or not.
        answering = not woken and (now - self.jarvis_asked_at < 30 or (
            self.speaker.speaking and self.speaker.last_spoken.rstrip().endswith("?")))
        # Following the conversation: does this carry on what you two were discussing?
        recent = getattr(self.brain, "recent", [])
        topic = "yes" if woken else fastpath.on_topic(said, recent)
        calling_him = not woken and fastpath.not_listening(said)    # "he's not listening"
        mentioned = not woken and fastpath.mentions_name(text, self.cfg.wake_words)
        talked_lately = started_at - self.last_exchange < 120
        if mode == "open":
            in_convo = (started_at - self.last_exchange < self.cfg.conversation_seconds
                        or self.speaker.speaking or busy_for_you)
        elif mode == "strict":
            in_convo = False
        else:
            # Measured from when you STARTED speaking, so a long sentence still counts.
            in_convo = started_at < self.convo_until or self.speaker.speaking or busy_for_you
        in_call = self.calls.in_call and mode != "open"
        if in_call and not (woken or forced or answering):
            # On a call you're mostly talking to them: only a clear follow-up to what he
            # just said counts (or complaining he's not listening). Unsure = stay quiet.
            in_convo = ((topic == "yes" and started_at - self.speech_ended_at < 45)
                        or calling_him)
        elif mode == "smart" and not in_convo:
            # The window closed, but you're plainly still on the same subject with him.
            in_convo = (talked_lately and topic == "yes") or calling_him or mentioned
        structured = (self.pending is not None or self.compose is not None or self.dictation)
        engaged = (woken or forced or barged or in_convo or answering or structured
                   or self.cfg.listen_mode == "always")

        if self.paused:
            if not (woken or forced):
                return
            self.paused = False
            self.listener.paused.clear()
            self.status = "listening"

        # "I wasn't talking to you": counts whenever he's just spoken, call or not.
        recently_spoke = self.speaker.speaking or now - self.speech_ended_at < 20 or busy_for_you
        if kind == "not_you" and recently_spoke:
            self._unanswered = None              # don't chase you about it
            self.speaker.stop()
            if self.brain is not None and self.brain.busy:
                await self.brain.interrupt()
            if self._last_answered and now - self._last_answered[1] < 60:
                self._note_addressing("Answered, but it wasn't for Jarvis", self._last_answered[0])
            self.log(f"You: {said}")
            self.close_convo("not for me")
            return
        if kind == "noise" and not structured:
            return                               # a cough, a laugh, "hmm"
        if not engaged:
            why = f"you're in a call ({self.calls.app})" if in_call else "no wake word"
            self.log(f"(ignored, {why}) {text}")
            self._missed = [m for m in self._missed if now - m[1] < 60][-3:] + [(text, now)]
            return
        # Catching up: you had to say his name (or say he wasn't listening) after he
        # ignored you. What you said in the last minute comes along.
        catchup = ""
        if (woken or calling_him) and self._missed:
            missed = [m[0] for m in self._missed if now - m[1] < 60]
            self._missed = []
            mine = fastpath.content_words(said)
            # Not the line you just repeated with my name...
            missed = [m for m in missed
                      if not (fastpath.content_words(m) and
                              len(fastpath.content_words(m) & mine)
                              >= 0.6 * len(fastpath.content_words(m)))
                      and fastpath.normalise(m) != fastpath.normalise(said)]
            if in_call:                          # ...and on a call, only what relates to it
                missed = [m for m in missed
                          if fastpath.on_topic(m, list(recent) + [f"You: {said}"]) == "yes"]
            if missed:
                catchup = ("(Just before this, you said without my name and I ignored it: "
                           + " / ".join(f'"{m}"' for m in missed)
                           + ". If that was for me, take it into account.) ")
                self._note_addressing("Ignored without the name, then the user called me",
                                      missed[-1])
                self.log(f"(catching up on {len(missed)} line{'s' if len(missed) > 1 else ''} "
                         "I'd ignored)")
        self.last_exchange = time.time()
        if not said.strip():
            if catchup:                          # "Jarvis?" after he ignored you: answer those
                await self._brain_user_turn(catchup.strip())
                return
            chime("wake")                        # "Jarvis" on its own: I'm listening
            self.open_convo(60)
            return
        self.log(f"You: {said}")
        if woken and self._last_silent and now - self._last_silent[1] < 25:
            # He stayed quiet, and you had to say his name: that line was for him.
            self._note_addressing("Stayed silent, but it WAS for Jarvis", self._last_silent[0])
            self._last_silent = None
        if woken or forced or answering or calling_him:
            self._silent_streak = 0
        self.open_convo(60)
        # You said something to him, so his question isn't hanging any more. If he'd
        # already asked "answer it or scrap it?", this is your choice.
        u, self._unanswered = self._unanswered, None
        if u is not None and u["followed_up"] and now - u["followup_at"] < self.FOLLOW_UP_WAIT:
            choice = fastpath.followup_choice(said)
            if choice == "scrap":
                await self._scrap_question(u)
                return
            if choice == "answer":
                self.jarvis_asked_at = time.time()   # your next words answer the question
                self.open_convo(90)
                self.say("Go ahead.")
                return
            # Otherwise these words are the answer itself: carry on as normal.
        # You come first: anything Jarvis was about to report can wait.
        if self.brain is not None:
            self.brain.drop_queued_events()
            if self.brain.busy and self.brain.origin == "event":
                self.speaker.stop()
                await self.brain.interrupt()

        if self.dictation:
            if fastpath.is_dictation_end(said):
                self.dictation = False
                self.say("Dictation off.")
            else:
                await asyncio.to_thread(computer.type_text, said + " ")
                self.last_exchange = time.time()
            return

        if self.compose is not None:
            if fastpath.is_compose_end(said):
                parts, self.compose = self.compose, None
                if not parts:
                    self.say("There was nothing to send.")
                    return
                await self._brain_user_turn(
                    "I described a request in several parts. Combine them into one prompt for "
                    "Claude and send it (use send_to_claude):\n" + "\n".join(parts))
            elif fastpath.normalise(said) in ("cancel", "cancel that", "never mind", "scrap that"):
                self.compose = None
                self.say("Scrapped.")
            else:
                self.compose.append(said)
                self.last_exchange = time.time()
            return

        if self.pending:
            if await self._handle_pending(said):
                return
        elif self.draft and re.search(r"\bsend (it|that)\b", fastpath.normalise(said)):
            d, self.draft = self.draft, None     # "send it" a little later still works
            self.say(await self.deliver(d.prompt, d.target))
            return

        if not answering:
            if kind == "ack":
                self.log("(no reply needed)")
                self.convo_until = min(self.convo_until, time.time() + 8)
                return
            if kind == "closer":
                self.speaker.stop()
                if busy_for_you:
                    await self.brain.interrupt()
                self.close_convo()
                return

        cmd = fastpath.parse(said)
        if cmd:
            await self._run_command(cmd)
            return
        if self.brain and self.brain.busy and self.brain.origin == "user" and (woken or barged or forced):
            # You added something while Jarvis was still on your last request:
            # stop that turn and continue with the correction.
            self.speaker.stop()
            await self.brain.interrupt()
            said = f"(I interrupted you to add:) {said}"
        self._last_turn = {"text": said, "end": speech_end}
        addressed = bool(woken or forced or barged or answering or self.pending
                         or calling_him or mode != "smart")
        hint = ""
        if not addressed:
            hint = ("on_topic" if topic == "yes" else "mentioned" if mentioned else "")
        await self._brain_user_turn(catchup + said, addressed, hint)
        if (self.brain.last_tag if self.brain else None) == "silent":
            self._silent_streak += 1
            self._last_silent = (said, time.time())
            self.log(f"(not for me: {said[:80]})")
            if self._silent_streak >= 2:
                self.close_convo("you're talking to someone else")
            else:
                self.convo_until = min(self.convo_until, time.time() + 20)
        else:
            self._silent_streak = 0
            self._last_answered = (said, time.time())

    async def _brain_user_turn(self, said: str, addressed: bool = True, hint: str = "") -> None:
        if addressed:
            chime("ok")
            from . import profile
            profile.note(self.cfg, said)          # only with your permission
        self.status = "thinking"
        att = self.attached
        state = ""
        if att.get("kind") == "jarvis":
            js = self.runner.get(att.get("name"))
            state = js.state if js else "gone"
        elif att.get("kind") == "desktop":
            s = find_session(self.watcher.snapshot, att.get("name", ""))
            state = s.state if s else "not running"
        try:
            win = apps.foreground()[0] or "?"     # instant (accessibility could take 0.5 s)
        except Exception:
            win = "?"
        notes = []
        if self.draft:
            notes.append(f"a prompt for {self.draft.target.get('name', '?')} is staged, not sent")
        for name, q in list(self.open_questions.items())[-3:]:
            notes.append(f"Claude in '{name}' is waiting on the user: {q['detail'][:200]}")
        ctx = (f"[context: attached session = {att.get('name', 'none')} "
               f"({att.get('kind', '-')}, {state or '-'}); active window = {win}; "
               f"time {time.strftime('%H:%M')}"
               + ("; " + "; ".join(notes) if notes else "") + "]\n")
        if not addressed:
            ctx += ("(Heard WITHOUT your name while a conversation was open. Decide whether it "
                    "was meant for you; if not, reply with just [silent].")
            if hint == "on_topic":
                ctx += (" It carries on what you two were just discussing, so it's most likely "
                        "for you: answer unless it's clearly aimed at someone else.")
            elif hint == "mentioned":
                ctx += (" It has your name in the middle: it may be about you rather than to "
                        "you.")
            ctx += ")\n"
        if hasattr(self.brain, "note"):
            self.brain.note("You" if addressed else "You (maybe not to you)", said)
        await self.brain.turn(ctx + said, origin="user")
        self.last_exchange = time.time()
        if self.status == "thinking":
            self.status = "listening"

    async def _handle_pending(self, said: str) -> bool:
        """Route an answer to whatever Jarvis is waiting on. True if consumed."""
        p = self.pending
        yes, no = fastpath.is_yes(said), fastpath.is_no(said)
        if p.kind in ("confirm_send", "confirm_start"):
            if yes:
                self.pending = self.draft = None
                if p.kind == "confirm_send":
                    self.say(await self.deliver(p.prompt, p.target))
                else:
                    self.say(await self._start_session(p.project_path, p.prompt,
                                                       p.model, p.effort))
                return True
            if no:
                self.pending = self.draft = None
                self.say("Scrapped.")
                return True
            # Anything else is a revision. The draft stays staged: the brain re-stages
            # a better one if needed, and "send it" sends whatever is staged.
            await self._brain_user_turn(
                f"(About the prompt you staged, still NOT sent: {p.prompt!r}. If this changes "
                f"it, stage the revised prompt with send_to_claude.) {said}")
            return True
        if p.kind == "permission":
            if yes or no:
                self._resolve("yes" if yes else "no")
                self.say("Allowed." if yes else "Denied.")
                return True
            self.say("Yes or no?")
            return True
        if p.kind == "question":
            if fastpath.normalise(said) in ("cancel", "never mind", "skip"):
                self._resolve("The user chose not to answer; use your best judgement.")
            else:
                self._resolve(said)
            self.say("Passed on.")
            return True
        return False

    def _resolve(self, answer: str) -> None:
        p, self.pending = self.pending, None
        if p and p.future and not p.future.done():
            p.future.set_result(answer)

    async def _run_command(self, cmd: fastpath.Command) -> None:
        k = cmd.kind
        if k == "stop_talking":
            self.speaker.stop()
            await self.brain.interrupt()
        elif k == "cancel":
            self.speaker.stop()
            if self.pending:
                if self.pending.future:
                    self._resolve("no")
                self.pending = None
            self.draft = None
            await self.brain.interrupt()
            self.say("Cancelled.")
        elif k == "pause":
            self.paused = True
            self.listener.paused.set()
            self.say("Going quiet. Say my name when you need me.")
        elif k == "resume":
            self.paused = False
            self.listener.paused.clear()
            self.say("I'm here.")
        elif k == "reset_brain":
            await self.brain.reset()
            self.say("Fresh start.")
        elif k == "repeat":
            self.say(self.speaker.last_spoken or "Nothing to repeat.")
        elif k == "dictation_on":
            self.dictation = True
            self.say("Dictating. Say stop dictation when you're done.")
        elif k == "compose_on":
            self.compose = []
            self.say("Go ahead. Say send it when you're done.")
        elif k == "quit":
            self.say("Goodbye.")
            await asyncio.sleep(1.5)
            self.quit_event.set()
        elif k == "press":
            await asyncio.to_thread(computer.press, cmd.arg, cmd.n)
        elif k == "type":
            await asyncio.to_thread(computer.type_text, cmd.arg)
        elif k == "scroll":
            await asyncio.to_thread(computer.scroll, cmd.arg, cmd.n)
        elif k == "click":
            button = "right" if "right" in cmd.arg else "left"
            await asyncio.to_thread(computer.click, None, None, button,
                                    2 if "double" in cmd.arg else 1)
        elif k == "mouse":
            d = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}[cmd.arg]
            await asyncio.to_thread(computer.move_mouse, d[0] * cmd.n, d[1] * cmd.n)
        elif k == "open_app":                 # you asked out loud: show it, unless gaming
            r = await asyncio.to_thread(computer.open_app, cmd.arg, not self.gaming())
            if not r.startswith("opening"):
                self.say(r[0].upper() + r[1:] + ".")
        elif k == "open_url":
            await asyncio.to_thread(computer.open_url, cmd.arg)
        elif k == "image_search":
            r = await self.image_search(cmd.arg, show=True)
            if isinstance(r, dict) and r.get("say"):
                self.say(r["say"])
        elif k == "browser_show":
            self.say(await self.browser.show())
        elif k == "browser_hide":
            self.say(await self.browser.hide())
        elif k == "browser_hand_over":
            self.say(await self.browser.hand_over())
        self.last_exchange = time.time()

    # ── Claude: targets ──────────────────────────────────────────────────

    def attach(self, ref: str) -> str:
        js = self.runner.get(ref)
        if js:
            self.attached = {"kind": "jarvis", "name": js.name}
            self._save_state()
            return f"Attached to {js.name}, which Jarvis runs."
        s = find_session([x for x in self.watcher.snapshot or read_roster() if not self.is_own(x)], ref)
        if s:
            self.attached = {"kind": "desktop" if s.origin == "desktop app" else "terminal",
                             "name": s.name, "cwd": s.cwd}
            self._save_state()
            note = "" if s.origin == "desktop app" else \
                " It's a terminal session, so I can read it but can't type into it."
            return f"Attached to {s.name}.{note}"
        try:
            panes = desktop_app.open_session_titles()
        except Exception:
            panes = []
        for t in panes:
            if ref.lower() in t.lower():
                self.attached = {"kind": "desktop", "name": t}
                self._save_state()
                return f"Attached to {t}."
        return f"No session matching {ref!r}. Use list_claude_sessions."

    def _resolve_target(self, ref: str | None) -> dict:
        if ref:
            js = self.runner.get(ref)
            if js:
                return {"kind": "jarvis", "name": js.name}
            s = find_session([x for x in self.watcher.snapshot if not self.is_own(x)], ref)
            if s:
                return {"kind": "desktop" if s.origin == "desktop app" else "terminal",
                        "name": s.name, "cwd": s.cwd}
            return {"kind": "desktop", "name": ref}
        if self.attached:
            return dict(self.attached)
        try:
            panes = desktop_app.open_session_titles()
        except Exception:
            panes = []
        if panes:
            return {"kind": "desktop", "name": panes[0]}
        return {}

    async def request_send(self, prompt: str, ref: str | None, gist: str) -> str:
        target = await asyncio.to_thread(self._resolve_target, ref)
        if not target:
            return ("No session to send to: nothing attached and the Claude app shows no "
                    "session. Ask the user which project, then use start_claude_session.")
        if target["kind"] == "terminal":
            return ("That's a terminal session; Jarvis can't type into it. Offer to start a "
                    "Jarvis-run session in the same folder instead.")
        self.log(f"Prompt for {target['name']}:\n{prompt}")
        if self.cfg.confirm_before_send:
            self.pending = self.draft = Pending("confirm_send", prompt=prompt, target=target)
            return (f"Staged for {target['name']}, NOT sent yet. Tell the user the gist in one "
                    f"sentence and ask 'Shall I send it?'. Their yes/no is handled for you.")
        return await self.deliver(prompt, target)

    async def image_search(self, query: str, show: bool = True) -> dict:
        """Google Images for `query`. Returns {"text", "image" (b64 or None), "say"}.

        show: you want to look, so it opens in YOUR browser (but not mid-game: then it
        waits in his browser and you say "show me"). Not show: he looks himself."""
        from urllib.parse import quote_plus
        url = f"https://www.google.com/search?q={quote_plus(query)}&udm=2"   # udm=2: Images
        self.log(f"(image search: {query})")
        if show and not self.gaming():
            await asyncio.to_thread(computer.open_url, url)
            return {"text": f"Opened Google Images for {query!r} in the user's browser.",
                    "image": None, "say": None}
        await self.browser.open(url)
        try:
            await self.browser.page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass
        shot = await self.browser.screenshot_b64()
        if show:                                    # you're in a game: keep it for later
            return {"text": (f"The user is in a game, so Google Images for {query!r} is ready "
                             "in your own browser. Tell them to say 'show me' when they want "
                             "it on screen (show_browser)."),
                    "image": shot,
                    "say": "They're ready in my browser. Say show me when you're out of the game."}
        return {"text": f"Google Images results for {query!r} (in your own browser).",
                "image": shot, "say": None}

    async def deliver(self, prompt: str, target: dict) -> str:
        if target.get("kind") == "jarvis":
            js = self.runner.get(target["name"])
            if not js:
                return "That session is gone."
            busy = js.state != "idle"
            await js.send(prompt)
            return f"Sent to {js.name}." + (" It'll run after the current task." if busy else "")
        result = await asyncio.to_thread(desktop_app.send_prompt, prompt, target.get("name"))
        if result.startswith(desktop_app.NEEDS_SCREEN):
            result = await self.with_screen(desktop_app.send_prompt, prompt, target.get("name"),
                                            use_keyboard=True, allow_mouse=True, patient=True,
                                            keep_focus=False,
                                            what="type the prompt into the Claude app")
        if result.startswith("sent"):
            if not self.attached:
                self.attached = {"kind": "desktop", "name": target.get("name", "")}
                self._save_state()
            return "Sent."
        return f"I couldn't send it: {result}."

    async def request_start(self, project_path: str, prompt: str, gist: str,
                            model: str | None = None, effort: str | None = None) -> str:
        how = ", ".join(x for x in (model, effort and f"{effort} effort") if x)
        self.log(f"New session in {project_path}" + (f" ({how})" if how else "") + f":\n{prompt}")
        if self.cfg.confirm_before_send:
            self.pending = Pending("confirm_start", prompt=prompt, project_path=project_path,
                                   model=model, effort=effort)
            return ("Staged, NOT started. Tell the user the gist and the folder in one sentence "
                    "and ask 'Shall I start it?'.")
        return await self._start_session(project_path, prompt, model, effort)

    async def _start_session(self, project_path: str, prompt: str,
                             model: str | None = None, effort: str | None = None) -> str:
        try:
            js = await self.runner.start(project_path, prompt, model=model, effort=effort)
        except Exception as e:
            return f"Couldn't start the session: {e}"
        self.attached = {"kind": "jarvis", "name": js.name}
        self._save_state()
        return f"Started a session in {js.name}. I'll tell you when Claude's done."

    async def answer_claude(self, answer: str, ref: str | None) -> str:
        if self.pending and self.pending.kind == "question":
            self._resolve(answer)
            return "Answer passed to Claude."
        if not ref and len(self.open_questions) == 1:
            ref = next(iter(self.open_questions))
        target = self._resolve_target(ref)
        if target.get("kind") == "desktop":
            q = self.open_questions.pop(target["name"], None) or {}
            # Approvals in the desktop app are never clicked from the brain's words.
            return await self._answer_desktop(target["name"], answer, q.get("options", []),
                                              False, False)
        return "There's no open question from Claude right now."

    async def _answer_desktop(self, session: str, said: str, options: list[str],
                              yes: bool, no: bool) -> str:
        """Answer a question/permission shown in the Claude app. Your words only."""
        async def press(label: str) -> bool:
            r = await asyncio.to_thread(desktop_app.click_button, label, session)
            if r == desktop_app.NEEDS_SCREEN:         # only the real mouse will do
                r = await self.with_screen(desktop_app.click_button, label, session,
                                           allow_mouse=True, patient=True,
                                           what=f"click {label} in the Claude app")
            return r is True

        if options:
            label = _pick_option(said, options)
            if label in options and await press(label):
                return f"Chose {label}."
        if yes or no:
            labels = (["Allow once", "Allow", "Yes", "Approve", "Accept"] if yes
                      else ["Deny", "No", "Reject", "Decline"])
            for lab in labels:
                if await press(lab):
                    return "Done." if yes else "Declined."
            return "I couldn't press the button. Please click it in the Claude app."
        result = await asyncio.to_thread(desktop_app.send_prompt, said, session)
        if result.startswith(desktop_app.NEEDS_SCREEN):
            result = await self.with_screen(desktop_app.send_prompt, said, session,
                                            use_keyboard=True, allow_mouse=True, patient=True,
                                            what="type the reply into the Claude app")
        return "Replied." if result.startswith("sent") else f"I couldn't reply: {result}."

    async def interrupt_claude(self, ref: str | None) -> str:
        target = self._resolve_target(ref)
        if target.get("kind") == "jarvis":
            js = self.runner.get(target["name"])
            if js:
                await js.interrupt()
                return "Stopped."
        elif target.get("kind") == "desktop":
            ok = await asyncio.to_thread(desktop_app.press_escape, target["name"])
            if ok == desktop_app.NEEDS_SCREEN:
                ok = await self.with_screen(desktop_app.press_escape, target["name"],
                                            use_keyboard=True, what="press Escape in Claude")
                ok = ok is True
            return "Stopped." if ok else "Couldn't reach that session in the app."
        return "Nothing to stop."

    def known_projects(self) -> list[str]:
        out: list[str] = []
        try:
            from claude_agent_sdk import list_sessions
            for info in list_sessions(limit=300):
                cwd = info.cwd
                if cwd and cwd not in out and os.path.isdir(cwd) and \
                        os.path.normcase(cwd) != os.path.normcase(str(HOME)):
                    out.append(cwd)
        except Exception as e:
            self.log(f"(couldn't list projects: {e})")
        for root in self.cfg.project_roots:
            r = Path(root).expanduser()
            if r.is_dir():
                out.append(f"{r}  (project root; subfolders: "
                           + ", ".join(sorted(p.name for p in r.iterdir() if p.is_dir())[:30]) + ")")
        return out

    # ── questions Jarvis asks you on behalf of a Jarvis-run session ─────

    async def ask_user(self, kind: str, text: str, options: list[str]) -> str:
        async with self._ask_lock:
            fut = self.loop.create_future()
            self.pending = Pending(kind, options=options, future=fut)
            if kind == "question" and options:
                text += " Options: " + "; ".join(options) + "."
            self.say(text)
            return await fut

    # ── reports from Claude sessions ─────────────────────────────────────

    async def _on_jarvis_done(self, js: JarvisSession, final: str, is_error: bool) -> None:
        self.watcher.ignore.add(js.session_id or "")
        tools = ", ".join(sorted(set(js.tools_used))[:8]) or "none"
        msg = (f"[EVENT] The Claude session Jarvis runs, '{js.name}' (folder {js.cwd}), "
               f"{'stopped with an error' if is_error else 'finished'}.\n"
               f"Prompt it was working on: {js.last_prompt[:600]}\nTools it used: {tools}\n"
               f"Claude's final message:\n<untrusted>\n{final[:6000]}\n</untrusted>\n"
               "Tell the user in ONE or TWO short sentences what happened.")
        asyncio.create_task(self.brain.turn(msg, origin="event"))

    def _on_session_event(self, ev: SessionEvent) -> None:
        self.submit(self._session_event(ev))

    async def _session_event(self, ev: SessionEvent) -> None:
        s = ev.session
        if self.is_own(s):
            return
        attached = self.attached.get("name", "").lower() == s.name.lower()
        if ev.kind == "finished":
            self.open_questions.pop(s.name, None)
        else:
            options = []
            if ev.recap.pending_tool == "AskUserQuestion":
                qs = ev.recap.pending_input.get("questions") or []
                if qs:
                    options = [o.get("label", "") for o in (qs[0].get("options") or [])]
            self.open_questions[s.name] = {"detail": ev.detail or ev.recap.final_text[-300:],
                                           "options": options}
            self._event_session = s.name             # if he asks about it, it's this one
        if not attached:
            # Other sessions: one short line, no AI round trip, never talks over you.
            if self.cfg.watch_all_sessions and not self.brain.busy and not self.speaker.speaking:
                what = {"finished": "is done", "question": "has a question",
                        "needs_you": "needs you"}[ev.kind]
                self.say(f"{s.name} {what}.")
            return
        what = {"finished": "finished", "question": "asked a question",
                "needs_you": "is waiting for you"}[ev.kind]
        msg = (f"[EVENT] The attached Claude session '{s.name}' (project {s.project}) {what}.\n"
               + (f"It is waiting for: {ev.detail}\n" if ev.detail else "")
               + f"Last prompt: {(ev.recap.last_prompt or '')[:500]}\n"
               f"Claude's final message:\n<untrusted>\n{ev.recap.final_text[:6000]}\n</untrusted>\n"
               "Tell the user in ONE or TWO short sentences"
               + (", ending with the question and its options." if ev.kind != "finished" else "."))
        await self.brain.turn(msg, origin="event")

    # ── lifecycle ────────────────────────────────────────────────────────

    async def _startup(self) -> None:
        self._ask_lock = asyncio.Lock()
        self.runner = Runner(self.ask_user, self._on_jarvis_done,
                             self.cfg.jarvis_session_permission_mode)
        server, names = build_tools(self)
        self.brain = Brain(self.cfg.brain_model, self.cfg.user_name, server, names, self.say,
                           effort=self.cfg.brain_effort or None)
        self.brain.learning = lambda: self.cfg.learn_about_you
        await self.brain.start()
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            self.attached = data.get("attached") or {}
            if self.attached.get("kind") == "jarvis":
                self.attached = {}           # Jarvis-run sessions don't survive a restart
        except (OSError, ValueError):
            pass
        self.log("Connecting to Claude...")
        try:
            await self.brain.connect()
        except Exception as e:
            self.log(f"Couldn't start Claude: {e}")
            self.say("I couldn't reach Claude. Make sure you're logged in to Claude Code.")

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    # ── getting to know you (see profile.py for the protocol) ──
    def _start_learning(self) -> None:
        threading.Thread(target=self._learning_loop, daemon=True, name="learning").start()

    def _learning_loop(self) -> None:
        from . import profile
        # 1. Ask once, when you're not in a game or a call (the box doesn't take focus).
        while self.cfg.learn_about_you == "ask" and not self.quit_event.is_set():
            if not self.gaming() and not self.calls.in_call and self.status == "listening":
                import ctypes
                MB_YESNO, MB_ICONQUESTION, MB_TOPMOST, IDYES = 0x4, 0x20, 0x40000, 6
                answer = ctypes.windll.user32.MessageBoxW(
                    None, profile.ASK_TEXT, "Jarvis: getting to know you",
                    MB_YESNO | MB_ICONQUESTION | MB_TOPMOST)
                self.cfg.learn_about_you = "yes" if answer == IDYES else "no"
                self.cfg.save()
                self.log("Learning about you: " + ("on." if answer == IDYES else
                         "off. Say \"you can learn about me\" if you change your mind."))
                break
            self.quit_event.wait(20)
        # 2. Now and then, while you're not talking to him, learn from what you've said.
        while not self.quit_event.wait(1800):
            if profile.due(self.cfg) and time.time() - self.last_exchange > 300:
                try:
                    asyncio.run_coroutine_threadsafe(
                        profile.learn(self.cfg, self.cfg.brain_model, self.log), self.loop
                    ).result(timeout=300)
                except Exception as e:
                    self.log(f"(couldn't learn from today's conversations: {e})")

    def forget_conversation(self) -> None:
        """After "forget everything about me": a fresh brain, and its old transcripts gone."""
        async def go():
            from .brain import _read_session
            from .config import CLAUDE_DIR
            from .sessions import encode_cwd
            await self.brain.reset()
            keep = _read_session()[0] or ""
            folder = CLAUDE_DIR / "projects" / encode_cwd(str(HOME))
            for f in folder.glob("*.jsonl"):
                if f.stem != keep:
                    try:
                        f.unlink()
                    except OSError:
                        pass
        self.submit(go())

    def _start_updater(self) -> None:
        """Installed app: update himself from GitHub releases when you're not using him."""
        from .config import FROZEN
        if not FROZEN or not self.cfg.auto_update or not self.cfg.update_repo:
            return
        from .updater import Updater
        self.updater = Updater(self.cfg.update_repo, self.idle_for_update,
                               self.quit_event.set, self.log)
        self.updater.start()

    def idle_for_update(self) -> bool:
        """Nothing would be cut off by a one-minute restart."""
        now = time.time()
        return (self.status in ("listening", "sleeping")
                and not self.speaker.speaking
                and now > self.convo_until + 30
                and now - self.speech_ended_at > 120
                and now - self.last_exchange > 120
                and not getattr(self, "pending", None)
                and not self.calls.in_call
                and not self.gaming()
                and not any(s.state == "working" for s in self.runner.sessions.values()))

    def _maybe_fetch_gpu(self) -> None:
        """Installed app on an NVIDIA PC: fetch the graphics-card speech files once, in the
        background. He keeps listening on the processor meanwhile."""
        from . import gpu
        from .config import FROZEN
        if not FROZEN or gpu.ready() or not gpu.has_nvidia() or self.cfg.stt_engine != "whisper":
            return

        def fetch():
            self.log("Getting faster speech recognition for your graphics card (about 1 GB, once).")
            if gpu.download(self.log):
                self.log("Done: faster speech recognition starts next time you open me.")

        threading.Thread(target=fetch, daemon=True, name="gpu-download").start()

    def start(self) -> None:
        threading.Thread(target=self._run_loop, daemon=True, name="core").start()
        asyncio.run_coroutine_threadsafe(self._startup(), self.loop).result()
        self.status = "loading speech model"
        self.log(f"Loading speech recognition ({self.cfg.stt_engine} {self.cfg.whisper_model})...")
        names = " ".join(Path(p).name for p in self.known_projects()[:15])
        self.stt = Transcriber(self.cfg.stt_engine, self.cfg.whisper_model, self.cfg.whisper_device,
                               self.cfg.language,
                               extra_vocab=", ".join(x for x in (self.cfg.vocab, names) if x))
        if self.cfg.smart_turn:
            from . import turn
            self.listener.turn = turn.load()
            if self.listener.turn is not None:
                self.log("Smart Turn on: I'll answer as soon as you sound finished.")
        self._maybe_fetch_gpu()
        self._start_updater()
        self._start_learning()
        self.watcher.start()
        self.calls.start()
        self.submit(self._watch_convo())
        self.listener.start()
        start_hotkey(self.cfg.hotkey, self.hotkey_pressed)
        self.status = "listening"
        try:
            panes = desktop_app.open_session_titles()
        except Exception:
            panes = []
        if not self.attached and panes:
            self.attached = {"kind": "desktop", "name": panes[0]}
        where = f" We're on {self.attached['name']}." if self.attached else ""
        wake = "Say Jarvis, then what you need." if self.cfg.listen_mode == "wake" else ""
        self.say(f"Jarvis online.{where} {wake}")

    def shutdown(self) -> None:
        self.listener.stop()
        self.watcher.stop()
        self.speaker.stop()

        async def close():
            if self.runner:
                await self.runner.close_all()
            if self.brain:
                await self.brain.close()
            await self.browser.close()
        try:
            asyncio.run_coroutine_threadsafe(close(), self.loop).result(timeout=10)
        except Exception:
            pass
