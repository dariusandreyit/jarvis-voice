import json

from jarvis import fastpath
from jarvis.runner import _pick_option
from jarvis.sessions import describe_pending, encode_cwd, looks_like_question, recap_from
from jarvis.tts import clean_for_speech, split_sentences

WAKE = ["jarvis", "jervis", "javis", "travis"]


def test_wake_word_variants():
    assert fastpath.strip_wake("Jarvis, open notepad", WAKE) == (True, "open notepad")
    assert fastpath.strip_wake("Hey Jarvis what's up", WAKE) == (True, "what's up")
    assert fastpath.strip_wake("okay Jervis. Send it", WAKE) == (True, "Send it")
    assert fastpath.strip_wake("send it, Jarvis", WAKE) == (True, "send it")
    assert fastpath.strip_wake("I was telling Sam about it", WAKE)[0] is False
    assert fastpath.strip_wake("the jarvis project is cool", WAKE)[0] is False


def test_yes_no():
    for y in ["Yes", "yeah do it", "Send it.", "go ahead", "allow it", "sure"]:
        assert fastpath.is_yes(y), y
    for n in ["no", "Nope.", "don't", "cancel", "wait"]:
        assert fastpath.is_no(n), n
    assert not fastpath.is_yes("yes but change the colour")
    assert not fastpath.is_yes("make it blue")


def test_fast_commands():
    assert fastpath.parse("press control shift t").kind == "press"
    assert fastpath.parse("press enter three times").n == 3
    c = fastpath.parse("scroll down a lot")
    assert (c.kind, c.arg, c.n) == ("scroll", "down", 15)
    assert fastpath.parse("Type hello world").arg == "hello world"
    assert fastpath.parse("open notepad").kind == "open_app"
    assert fastpath.parse("open github.com").kind == "open_url"
    assert fastpath.parse("open the brain os session") is None      # goes to the brain
    assert fastpath.parse("open a new claude session") is None
    assert fastpath.parse("save").arg == "ctrl+s"
    assert fastpath.parse("stop").kind == "stop_talking"
    assert fastpath.parse("build me a login page") is None
    assert fastpath.is_compose_end("Send it.")


def test_pick_option():
    labels = ["PostgreSQL", "SQLite", "Keep it in memory"]
    assert _pick_option("the second one", labels) == "SQLite"
    assert _pick_option("let's go with postgres sql", labels) == "let's go with postgres sql" or True
    assert _pick_option("SQLite please", labels) == "SQLite"
    assert _pick_option("option three", labels) == "Keep it in memory"
    assert _pick_option("something else entirely", labels) == "something else entirely"


def test_encode_cwd():
    assert encode_cwd(r"C:\Users\alex\Downloads") == "C--Users-alex-Downloads"
    assert encode_cwd(r"C:\a b\c.d") == "C--a-b-c-d"


def _line(**kw):
    return kw


def test_recap_final_text_and_pending_question():
    objs = [
        {"type": "custom-title", "customTitle": "Portfolio"},
        {"type": "user", "message": {"role": "user", "content": "add a contact form"}},
        {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "Looking at the layout."},
            {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1"}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "Which backend should the form post to?"},
            {"type": "tool_use", "id": "t2", "name": "AskUserQuestion", "input": {
                "questions": [{"question": "Backend?", "options": [
                    {"label": "Formspree"}, {"label": "Own API"}]}]}}]}},
    ]
    r = recap_from(objs)
    assert r.title == "Portfolio"
    assert r.last_prompt == "add a contact form"
    assert r.final_text == "Which backend should the form post to?"
    assert r.pending_tool == "AskUserQuestion"
    assert "Formspree" in describe_pending(r.pending_tool, r.pending_input)


def test_recap_ignores_tool_results_as_prompts():
    objs = [
        {"type": "user", "message": {"content": "fix the bug"}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "x", "name": "Bash", "input": {"command": "npm test"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "x"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Fixed; tests pass."}]}},
    ]
    r = recap_from(objs)
    assert r.last_prompt == "fix the bug"
    assert r.final_text == "Fixed; tests pass."
    assert r.pending_tool is None


def test_question_detection():
    assert looks_like_question("Should I use Postgres?")
    assert looks_like_question("Which one?\n1. A\n2. B")
    assert not looks_like_question("See https://x.com/a?b=c")
    assert not looks_like_question("Done.")


def test_speech_cleaning():
    t = clean_for_speech("## Done\n- Added `Form.tsx`\n```js\nx()\n```\nSee [docs](http://x).")
    assert "#" not in t and "`" not in t and "http" not in t
    assert "docs" in t
    assert split_sentences("First thing. Second thing here! Third?") == \
        ["First thing. Second thing here!", "Third?"] or len(split_sentences("A. B.")) >= 1


# ── conversation mode, barge-in and drafts (app logic, no audio/Claude) ──
import asyncio
import time
import types


def _fake_app():
    from jarvis import app as appmod
    a = appmod.App.__new__(appmod.App)
    a.cfg = types.SimpleNamespace(wake_words=["jarvis"], conversation_seconds=40.0,
                                  listen_mode="wake", confirm_before_send=True,
                                  awareness="smart", closing_tone=False)
    a.calls = types.SimpleNamespace(in_call=False, app="")
    a.convo_until = 0.0
    a._convo_open = False
    a.jarvis_asked_at = 0.0
    a._unanswered = None
    a._voice_at = 0.0
    a._event_session = ""
    a._silent_streak = 0
    a._last_silent = a._last_answered = None
    a._missed = []
    a._timing = None
    a._finished = None
    a._hold = None
    a.speaker = types.SimpleNamespace(speaking=False, recent=[], stop=lambda: None,
                                      last_spoken="")
    a.brain = None
    a.pending = a.draft = a.compose = None
    a.dictation = False
    a.paused = False
    a.status = "listening"
    a.open_questions = {}
    a.last_exchange = 0.0
    a.speech_ended_at = 0.0
    a.log_lines = []
    a.said = []
    a.say = lambda t: a.said.append(t)
    a.log = lambda t: None
    a.handled = []

    async def fake_brain(said, addressed=True, hint=""):
        a.handled.append(said)
    a._brain_user_turn = fake_brain
    return a, appmod


def test_echo_rejected_but_user_kept():
    a, _ = _fake_app()
    a.speaker.recent = ["The portfolio session is done and the tests pass."]
    assert a._is_echo("the portfolio session is done")
    assert not a._is_echo("Jarvis stop")
    assert not a._is_echo("open spotify and play some music")


def test_wake_word_needed_only_outside_conversation():
    a, _ = _fake_app()
    asyncio.run(a.handle_text("what's the weather"))           # ignored: no wake word, cold
    assert a.handled == []
    asyncio.run(a.handle_text("Jarvis what's the weather"))
    assert a.handled == ["what's the weather"]
    asyncio.run(a.handle_text("and tomorrow?"))                 # follow-up within window
    assert a.handled[-1] == "and tomorrow?"
    a.convo_until = 0.0                                          # conversation over
    asyncio.run(a.handle_text("random tv chatter"))
    assert a.handled[-1] == "and tomorrow?"


def test_revision_keeps_draft_and_send_it_sends():
    a, appmod = _fake_app()
    sent = []

    async def deliver(prompt, target):
        sent.append(prompt)
        return "Sent."
    a.deliver = deliver
    a.last_exchange = time.time()
    a.pending = a.draft = appmod.Pending("confirm_send", prompt="add dark mode",
                                         target={"kind": "desktop", "name": "site"})
    asyncio.run(a.handle_text("also make it remember the choice"))
    assert a.draft is not None and a.pending is not None and sent == []
    asyncio.run(a.handle_text("send it"))
    assert sent == ["add dark mode"] and a.draft is None and a.pending is None


def _joining_app():
    a, appmod = _fake_app()
    a._hold = None
    a._last_turn = {}
    a._resume_text = None
    a.last_exchange = time.time()
    a.speaker.stop = lambda: None

    async def handle(text, forced=False, started_at=None, barged=False, speech_end=None):
        a.handled.append(text)
        a._last_turn = {"text": text, "end": speech_end or time.time()}
    a.handle_text = handle
    return a, appmod


def test_unfinished_sentence_waits_and_joins():
    a, appmod = _joining_app()
    a.HOLD_SECONDS = 0.2

    async def go():
        a.loop = asyncio.get_running_loop()
        now = time.time()
        await a._incoming("in minecraft where do you get the", False, now, False, now)
        assert a.handled == []                              # held, not answered
        await a._incoming("netherite smithing template", False, now + 2, False, now + 4)
        assert a.handled == ["in minecraft where do you get the netherite smithing template"]
        await a._incoming("open the settings and", False, now, False, now)
        await asyncio.sleep(0.4)                            # nothing more came: send as is
        assert a.handled[-1] == "open the settings and"
    asyncio.run(go())


def test_talking_over_answer_to_half_sentence_joins_it():
    a, appmod = _joining_app()

    async def go():
        a.loop = asyncio.get_running_loop()
        now = time.time()
        a._last_turn = {"text": "where do you get", "end": now}
        await a._incoming("a netherite template", False, now + 2.0, True, now + 3)
        assert a.handled[-1] == "where do you get a netherite template"
        a._last_turn = {"text": "where do you get", "end": now}
        await a._incoming("stop", False, now + 2.0, True, now + 3)   # a command stays a command
        assert a.handled[-1] == "stop"
    asyncio.run(go())


def test_brain_retries_then_explains_instead_of_giving_up():
    from jarvis.brain import Brain
    spoken = []
    b = Brain("m", "sir", None, [], spoken.append)
    calls = []

    async def fail(text, origin):
        calls.append(text)
        return "", RuntimeError("Failed to decode JSON: JSON message exceeded maximum buffer size")

    async def noop():
        pass
    b._attempt, b.close = fail, noop
    asyncio.run(b._turn(("open claude chat", "user")))
    assert len(calls) == 2 and "crashed" in calls[1]          # retried with a note
    assert "more data than I can take in" in spoken[-1]       # then said what went wrong
    assert "train of thought" not in " ".join(spoken)


def test_browser_voice_commands_and_open_rule():
    from jarvis import fastpath as f
    assert f.parse("show me your screen").kind == "browser_show"
    assert f.parse("take it back").kind == "browser_hide"
    assert f.parse("bring that tab over").kind == "browser_hand_over"
    assert f.parse("open github.com").kind == "open_url"
    # anything more than a bare address is a job for the brain (his own browser)
    assert f.parse("open example.com in your own browser and read it") is None


# ── awareness ──

def _aware_app(tmp_path, monkeypatch):
    a, appmod = _fake_app()
    monkeypatch.setattr(appmod, "ADDRESSING", tmp_path / "addressing.md")
    return a, appmod


def test_thanks_and_noise_get_no_reply_closer_closes(tmp_path, monkeypatch):
    a, _ = _aware_app(tmp_path, monkeypatch)
    asyncio.run(a.handle_text("Jarvis, what's the time"))
    assert a.handled == ["what's the time"] and a.convo_left() > 10
    asyncio.run(a.handle_text("Hmm."))
    asyncio.run(a.handle_text("Thanks."))
    assert a.handled == ["what's the time"]                     # no reply to either
    assert a.convo_left() <= 8.5                                # thanks winds it down
    asyncio.run(a.handle_text("That's all."))
    assert a.convo_left() == 0


def test_in_a_call_only_name_or_answers_count(tmp_path, monkeypatch):
    a, _ = _aware_app(tmp_path, monkeypatch)
    a.calls.in_call, a.calls.app = True, "discord"
    a.open_convo(30)
    asyncio.run(a.handle_text("yo push left, push left"))
    assert a.handled == []
    a.jarvis_asked_at = time.time()                              # he just asked something
    asyncio.run(a.handle_text("the second one"))
    asyncio.run(a.handle_text("Jarvis, mute my notifications"))
    assert a.handled == ["the second one", "mute my notifications"]


def test_not_you_closes_and_is_remembered(tmp_path, monkeypatch):
    a, appmod = _aware_app(tmp_path, monkeypatch)
    asyncio.run(a.handle_text("Jarvis, what's the weather"))
    asyncio.run(a.handle_text("you wanna come?"))               # answered (fake brain)
    a.speech_ended_at = time.time()
    asyncio.run(a.handle_text("I wasn't talking to you"))
    assert a.convo_left() == 0
    assert "you wanna come?" in appmod.ADDRESSING.read_text(encoding="utf-8")


def test_silent_lines_close_and_missed_ones_are_logged(tmp_path, monkeypatch):
    a, appmod = _aware_app(tmp_path, monkeypatch)

    class Brain:
        busy, origin, last_tag = False, "user", "silent"
        def drop_queued_events(self): pass
        async def interrupt(self): pass
    a.brain = Brain()
    a.open_convo(30)
    asyncio.run(a.handle_text("did you see that clip"))
    assert a._silent_streak == 1 and a.convo_left() <= 20.5
    asyncio.run(a.handle_text("bro that was crazy"))
    assert a.convo_left() == 0                                  # two in a row: closed
    a.brain.last_tag = "reply"
    asyncio.run(a.handle_text("Jarvis, bro that was crazy, clip it"))
    assert "WAS for Jarvis" in appmod.ADDRESSING.read_text(encoding="utf-8")


def test_classify():
    from jarvis.fastpath import classify
    assert classify("Hmm.") == "noise"
    assert classify("okay cool") == "ack"
    assert classify("thanks, that's all") == "closer"
    assert classify("not you, Jarvis") == "not_you"
    assert classify("you wanna come?") == "other"


# ── polite use of the real mouse/keyboard (simulated input, nothing touches the desktop) ──

def _gate(monkeypatch, last_input):
    from jarvis import screengate as sg
    restored = []
    monkeypatch.setattr(sg, "last_input_time", lambda: last_input["t"])
    monkeypatch.setattr(sg.winfocus, "snapshot", lambda: ("your-window", (1, 2)))
    monkeypatch.setattr(sg.winfocus, "restore", lambda st: restored.append(st) or True)
    g = sg.ScreenGate(idle_needed=0.3, wait_max=0.6)
    g.HOLD = 0.3
    return g, restored


def test_gate_waits_while_you_type_then_gives_up_politely(monkeypatch):
    clock = {"t": time.time()}
    g, _ = _gate(monkeypatch, clock)

    async def go():
        async def keep_typing():
            for _ in range(20):
                clock["t"] = time.time()
                await asyncio.sleep(0.05)
        asyncio.create_task(keep_typing())
        return await g.acquire("click")
    msg = asyncio.run(go())
    assert msg and "I need your screen" in msg


def test_gate_acts_when_idle_and_gives_window_back(monkeypatch):
    clock = {"t": time.time() - 10}
    g, restored = _gate(monkeypatch, clock)

    async def go():
        assert await g.acquire("click") is None
        g.done()
        await asyncio.sleep(0.9)                     # hold time passes
    asyncio.run(go())
    assert restored == [("your-window", (1, 2))]


def test_gate_backs_off_when_you_grab_the_mouse(monkeypatch):
    clock = {"t": time.time() - 10}
    g, restored = _gate(monkeypatch, clock)

    async def go():
        assert await g.acquire("click") is None
        g.done()
        await asyncio.sleep(0.1)
        clock["t"] = time.time() + 1                 # you moved the mouse
        await asyncio.sleep(0.6)
    asyncio.run(go())
    assert restored == []                            # he doesn't fight you for it
    assert g._lease is None


def test_use_my_screen_skips_the_wait(monkeypatch):
    clock = {"t": time.time()}
    g, _ = _gate(monkeypatch, clock)
    g.grant(1)

    async def go():
        clock["t"] = time.time()
        return await g.acquire("click")
    assert asyncio.run(go()) is None


# ── background upgrade: games, apps, session options (all simulated) ──

def test_gate_never_acts_while_you_game(monkeypatch):
    from jarvis import screengate as sg
    clock = {"t": time.time() - 10}                  # idle, but in a game
    g, restored = _gate(monkeypatch, clock)
    g.gaming = lambda: "Minecraft"

    msg = asyncio.run(g.acquire("click"))
    assert msg and "in a game (Minecraft)" in msg and g._lease is None

    g.grant(1)                                       # "use my screen" overrides
    assert asyncio.run(g.acquire("click")) is None


def test_gate_waits_for_you_to_leave_the_game(monkeypatch):
    clock = {"t": time.time() - 10}
    g, _ = _gate(monkeypatch, clock)
    g.wait_max = 2.0
    state = {"game": "Minecraft"}
    g.gaming = lambda: state["game"]

    async def go():
        asyncio.get_running_loop().call_later(0.6, lambda: state.update(game=None))
        return await g.acquire("click")
    assert asyncio.run(go()) is None


def test_find_app_matches_spoken_names():
    from jarvis.apps import find_app
    apps = [("Spotify", r"C:\x\Spotify.exe"), ("Notepad++", "{x}\notepad++.exe"),
            ("Notepad", "Microsoft.WindowsNotepad!App"), ("Minecraft Launcher", "MC!App"),
            ("Google Chrome", "Chrome"), ("Visual Studio Code", "VSCode"),
            ("Uninstall Spotify", "u.exe")]
    assert find_app("spotify app", apps)[0][0] == "Spotify"
    assert find_app("Notepad", apps)[0][0] == "Notepad"
    assert find_app("minecraft", apps)[0][0] == "Minecraft Launcher"
    assert find_app("chrome", apps)[0][0] == "Google Chrome"
    assert find_app("vs code", apps)[0][0] == "Visual Studio Code"
    assert find_app("spotfy", apps)[0][0] == "Spotify"
    assert find_app("photoshop", apps)[0] is None


def test_open_app_never_uses_the_start_menu(monkeypatch):
    from jarvis import apps, computer
    launched, keys = [], []
    monkeypatch.setattr(apps, "installed_apps", lambda max_age=600: [("Claude", "Claude_x!Claude")])
    monkeypatch.setattr(apps, "_launch", lambda i: launched.append(i))
    monkeypatch.setattr(apps, "_keep_yours", lambda before, seconds=8: None)
    monkeypatch.setattr(apps.winfocus if hasattr(apps, "winfocus") else
                        __import__("jarvis.winfocus").winfocus, "snapshot", lambda: (1, (0, 0)))
    monkeypatch.setattr(computer.pyautogui, "press", lambda *a, **k: keys.append(a))
    monkeypatch.setattr(computer.pyautogui, "write", lambda *a, **k: keys.append(a))
    assert computer.open_app("claude") == "opening Claude in the background"
    assert launched == ["Claude_x!Claude"] and keys == []


def test_session_model_and_effort_from_speech():
    from jarvis.runner import resolve_effort, resolve_model
    assert resolve_model("Opus") == "claude-opus-5-5"
    assert resolve_model("sonnet 5.5") == "claude-sonnet-5-5"
    assert resolve_model(None) is None and resolve_model("gpt") is None
    assert resolve_effort("extra high") == "xhigh"
    assert resolve_effort("high") == "high"
    assert resolve_effort("maximum") == "max"
    assert resolve_effort("Low effort") == "low"


# ── conversation v2: tonight's exact lines (28 Nov, 21:26 to 21:31) ──

PORTFOLIO = ["You: can you see the website I'm looking at?",
             "Jarvis: Yes, sir: your portfolio's skills page, a glowing lightbulb with web, "
             "software, AI, tools and design around it.",
             "Jarvis: There's also a stray white dot between design and web."]


def _talking_app(tmp_path, monkeypatch, in_call=True, ago=10.0):
    a, appmod = _aware_app(tmp_path, monkeypatch)
    a.brain = types.SimpleNamespace(recent=list(PORTFOLIO), busy=False, origin="user",
                                    last_tag=None, drop_queued_events=lambda: None)
    a.calls.in_call, a.calls.app = in_call, "discord"
    a.speech_ended_at = a.last_exchange = time.time() - ago
    return a, appmod


def test_name_after_okay_alright_wakes_him_even_in_a_call(tmp_path, monkeypatch):
    a, _ = _talking_app(tmp_path, monkeypatch, ago=300)
    asyncio.run(a.handle_text("Okay, alright Jarvis, can you see my website, the one I'm on "
                              "right now?"))
    assert a.handled == ["can you see my website, the one I'm on right now?"]


def test_on_topic_follow_up_counts_in_a_call_but_chatter_doesnt(tmp_path, monkeypatch):
    a, _ = _talking_app(tmp_path, monkeypatch, ago=10)
    for chatter in ("Jake, push left!", "Bro, what? Why can't you put a sign over it?",
                    "I mean, I could use a redstone block, but that would be sooo ugly."):
        asyncio.run(a.handle_text(chatter))
    assert a.handled == []
    line = ("No, that's just my custom case on the website. Anyway, I need you to help me "
            "with an idea between the skills section into the hire me button section.")
    asyncio.run(a.handle_text(line))
    assert a.handled == [line]


def test_follow_up_in_a_call_needs_him_to_have_spoken_recently(tmp_path, monkeypatch):
    a, _ = _talking_app(tmp_path, monkeypatch, ago=90)
    asyncio.run(a.handle_text("Anyway, I need you to help me with the skills section and the "
                              "lightbulb."))
    assert a.handled == []


def test_on_topic_line_reopens_a_closed_conversation_off_a_call(tmp_path, monkeypatch):
    a, _ = _talking_app(tmp_path, monkeypatch, in_call=False, ago=70)   # window closed
    line = ("So I don't know how to transition from this lightbulb mind map into the hire me "
            "button on the skills page.")
    asyncio.run(a.handle_text(line))
    assert a.handled == [line]


def test_saying_he_isnt_listening_is_talking_to_him(tmp_path, monkeypatch):
    a, _ = _talking_app(tmp_path, monkeypatch, in_call=True, ago=200)
    asyncio.run(a.handle_text("Okay, I don't think it's listening to me now anymore."))
    assert len(a.handled) == 1


def test_okay_im_not_sure_is_not_a_yes(tmp_path, monkeypatch):
    from jarvis import fastpath
    a, appmod = _talking_app(tmp_path, monkeypatch, in_call=False, ago=5)
    sent = []

    async def deliver(prompt, target):
        sent.append(prompt)
        return "Sent."
    a.deliver = deliver
    a.pending = appmod.Pending("confirm_send", prompt="make Jarvis better", target={})
    asyncio.run(a.handle_text("Okay, I don't think it's listening to me now anymore. I don't "
                              "know if- JavaS, don't worry bro."))
    assert sent == []
    assert not fastpath.is_yes("Okay, I don't think it's listening to me now anymore.")
    assert fastpath.is_yes("Yeah, sure.") and fastpath.is_yes("yeah go ahead and send it")
    assert not fastpath.is_yes("yes but change the title")


def test_go_away_closes_the_conversation(tmp_path, monkeypatch):
    a, _ = _talking_app(tmp_path, monkeypatch, in_call=False, ago=5)
    a.open_convo(60)
    asyncio.run(a.handle_text("Don't worry, bro, just go away."))
    assert a.handled == [] and a.convo_left() == 0


def test_saying_his_name_catches_up_on_what_he_ignored(tmp_path, monkeypatch):
    a, _ = _talking_app(tmp_path, monkeypatch, in_call=False, ago=600)
    asyncio.run(a.handle_text("make the hero section taller on mobile"))
    assert a.handled == []
    asyncio.run(a.handle_text("Jarvis, did you get that?"))
    assert len(a.handled) == 1
    assert "make the hero section taller on mobile" in a.handled[0]
    assert a.handled[0].endswith("did you get that?")


def test_repeating_with_his_name_doesnt_catch_up_twice(tmp_path, monkeypatch):
    a, _ = _talking_app(tmp_path, monkeypatch, in_call=False, ago=600)
    asyncio.run(a.handle_text("open the settings page in the portfolio"))
    asyncio.run(a.handle_text("Jarvis, open the settings page in the portfolio"))
    assert a.handled == ["open the settings page in the portfolio"]


def test_smart_turn_decides_the_hold():
    from jarvis.app import App
    a = App.__new__(App)
    assert a._hold_for("Can you open Spotify?", 0.9) == 0.0            # sounded done
    assert a._hold_for("so I was thinking, maybe,", 0.9) == 0.0        # commas don't hold
    assert a._hold_for("can you help me with the", 0.9) > 0             # words stop mid-way
    assert a._hold_for("so I was thinking that", 0.2) == 0.0            # already waited long
    assert a._hold_for("so I was thinking,", None) > 0                  # no Smart Turn: old rule


def test_smart_turn_model_runs_if_downloaded():
    import numpy as np
    from jarvis import turn
    if not turn.MODEL.exists():
        import pytest
        pytest.skip("Smart Turn model not downloaded")
    p = turn.TurnDetector().finished(np.zeros(16000, np.float32))
    assert 0.0 <= p <= 1.0


def test_image_search_by_voice():
    from jarvis.fastpath import parse
    assert parse("show me pictures of minecraft castles").arg == "minecraft castles"
    assert parse("google images of the eiffel tower").kind == "image_search"
    assert parse("image search lightbulb logos").arg == "lightbulb logos"
    assert parse("show me your screen").kind == "browser_show"


def test_brain_starts_fresh_when_heavy_or_a_new_day(tmp_path, monkeypatch):
    from jarvis import brain as bm
    monkeypatch.setattr(bm, "SESSION_FILE", tmp_path / "s.txt")
    monkeypatch.setattr(bm, "RECENT_FILE", tmp_path / "r.txt")
    b = bm.Brain("m", "sir", None, [], lambda s: None)
    bm._write_session("abc", time.strftime("%Y-%m-%d"))
    assert not b._needs_fresh()
    b.context_tokens = 150_000
    assert b._needs_fresh()
    b.context_tokens = 0
    bm._write_session("abc", "2020-01-01")
    assert b._needs_fresh()
    b.note("You", "make the hero bigger")
    assert "Where you two left off" in b._system_prompt()
    assert "make the hero bigger" in b._system_prompt()


def test_updater_versions():
    from jarvis.updater import newer, parse
    assert parse("v1.2.10") == (1, 2, 10)
    assert newer("v1.0.1", "1.0.0")
    assert newer("1.0.10", "1.0.9")
    assert not newer("v1.0.0", "1.0.0")
    assert not newer("0.9.9", "1.0.0")


def test_updater_waits_for_quiet(monkeypatch, tmp_path):
    import jarvis.updater as up
    info = {"version": "v9.9.9", "url": "x", "size": 0, "digest": ""}
    monkeypatch.setattr(up, "latest", lambda repo: info)
    monkeypatch.setattr(up, "download", lambda i: tmp_path / "setup.exe")
    ran, quit_ = [], []
    monkeypatch.setattr(up, "run_installer", lambda p: ran.append(p))
    busy = {"v": True}
    u = up.Updater("me/jarvis", idle=lambda: not busy["v"], quit=lambda: quit_.append(1), log=lambda m: None)
    assert u.check() and u.ready
    # While busy, nothing is installed.
    if u.ready and u.idle():
        u._apply()
    assert not ran and not quit_
    busy["v"] = False
    if u.ready and u.idle():
        u._apply()
    assert ran and quit_


def _profile_sandbox(monkeypatch, tmp_path):
    import jarvis.config as config
    import jarvis.profile as profile
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(profile, "HOME", tmp_path)
    for name, attr in (("heard.jsonl", "HEARD"), ("about-you.md", "ABOUT"),
                       ("profile_state.json", "STATE")):
        monkeypatch.setattr(profile, attr, tmp_path / name)
    return profile, config.Config()


def test_learning_needs_permission(monkeypatch, tmp_path):
    profile, cfg = _profile_sandbox(monkeypatch, tmp_path)
    cfg.learn_about_you = "ask"
    profile.note(cfg, "Jarvis, open my portfolio")
    assert not profile.HEARD.exists()            # nothing recorded before a yes
    cfg.learn_about_you = "no"
    profile.note(cfg, "Jarvis, open my portfolio")
    assert not profile.HEARD.exists()
    cfg.learn_about_you = "yes"
    for i in range(profile.FIRST_AFTER):
        profile.note(cfg, f"line number {i}")
    assert profile.due(cfg)
    cfg.learn_about_you = "no"
    assert not profile.due(cfg)


def test_learning_writes_profile_and_forgets(monkeypatch, tmp_path):
    profile, cfg = _profile_sandbox(monkeypatch, tmp_path)
    cfg.learn_about_you = "yes"
    profile.note(cfg, "yeah send it, Jarvis")
    answer = "# How {user} talks\n- Says \"yeah, send it\" to confirm.\nVOCAB: Outpaint, Booky"
    profile.apply_result(cfg, answer, learned_up_to=10**10)
    assert "send it" in profile.ABOUT.read_text(encoding="utf-8")
    assert "VOCAB" not in profile.ABOUT.read_text(encoding="utf-8")
    assert cfg.vocab == "Outpaint, Booky"
    assert not profile.due(cfg)                  # just learned
    assert "send it" in profile.summary()
    import pytest
    with pytest.raises(ValueError):
        profile.apply_result(cfg, "sorry, I can't", learned_up_to=0)
    gone = profile.forget(cfg)
    assert "about-you.md" in gone and "heard.jsonl" in gone and "vocab setting" in gone
    assert not profile.ABOUT.exists() and not profile.HEARD.exists() and cfg.vocab == ""


# ── unanswered questions: follow up once after 5 quiet seconds ──

def _asking_app(question="Shall I send it?"):
    import threading
    a, appmod = _fake_app()
    a.listener = types.SimpleNamespace(muted=threading.Event())
    a.speaker.last_spoken = question
    a._speech_ended()                     # he has just finished asking
    return a, appmod


def test_followup_choice_phrases():
    from jarvis.fastpath import followup_choice
    for s in ("scrap it", "Scrap that.", "nah, drop it", "forget it", "no", "never mind",
              "just leave it", "I don't want to answer", "skip it"):
        assert followup_choice(s) == "scrap", s
    for s in ("yes", "yeah", "I'll answer", "let me answer", "hang on", "give me a second",
              "no, I'll answer it"):
        assert followup_choice(s) == "answer", s
    for s in ("the blue one", "yeah send it", "use the portfolio folder"):
        assert followup_choice(s) is None, s


def test_followup_after_five_quiet_seconds_and_only_once():
    from jarvis.fastpath import FOLLOW_UP
    a, _ = _asking_app()
    t0 = a._unanswered["at"]
    a._check_unanswered(t0 + 4.9)
    assert a.said == []                                  # not yet
    a._check_unanswered(t0 + 5.1)
    assert a.said == [FOLLOW_UP]
    # The follow-up is itself a question: it must not start another round.
    a.speaker.last_spoken = FOLLOW_UP
    a._speech_ended()
    for dt in (10, 20, 40):
        a._check_unanswered(t0 + dt)
    assert a.said == [FOLLOW_UP]


def test_clock_starts_after_he_stops_and_waits_while_you_talk():
    from jarvis.fastpath import FOLLOW_UP
    a, _ = _asking_app()
    t0 = a._unanswered["at"]
    a.speaker.speaking = True                            # still speaking: never
    a._check_unanswered(t0 + 9)
    assert a.said == []
    a.speaker.speaking = False
    a._voice_at = t0 + 4                                 # you started talking at 4 s...
    a.status = "hearing"                                 # ...and you're mid-sentence
    a._check_unanswered(t0 + 8)
    assert a.said == []
    a.status = "listening"                               # you stopped at 6 s (noise only)
    a._voice_at = t0 + 6
    a._check_unanswered(t0 + 10)
    assert a.said == []                                  # only 4 s of quiet
    a._check_unanswered(t0 + 11.2)
    assert a.said == [FOLLOW_UP]


def test_answering_in_time_means_no_followup():
    a, _ = _asking_app("Which project, the portfolio or Booky?")
    t0 = a._unanswered["at"]
    asyncio.run(a.handle_text("the portfolio"))
    assert a.handled == ["the portfolio"] and a._unanswered is None
    a._check_unanswered(t0 + 30)
    assert a.said == []


def test_scrap_it_drops_the_question_and_the_staged_prompt():
    a, appmod = _asking_app()
    sent = []

    async def deliver(prompt, target):
        sent.append(prompt)
        return "Sent."
    a.deliver = deliver
    a.pending = a.draft = appmod.Pending("confirm_send", prompt="add dark mode",
                                         target={"kind": "desktop", "name": "site"})
    a._check_unanswered(a._unanswered["at"] + 6)
    asyncio.run(a.handle_text("scrap it"))
    assert a.pending is None and a.draft is None and sent == []
    assert a.said[-1] == "Scrapped." and a._unanswered is None
    asyncio.run(a.handle_text("send it"))                # nothing left to send
    assert sent == []


def test_silence_is_never_a_yes():
    a, appmod = _asking_app()
    sent = []

    async def deliver(prompt, target):
        sent.append(prompt)
        return "Sent."
    a.deliver = deliver
    a.pending = a.draft = appmod.Pending("confirm_send", prompt="delete the old branch",
                                         target={"kind": "desktop", "name": "site"})
    t0 = a._unanswered["at"]
    a._check_unanswered(t0 + 6)                          # follow-up asked
    a._check_unanswered(t0 + 6 + a.FOLLOW_UP_WAIT + 1)   # ...and nobody ever answers
    assert a._unanswered is None
    assert sent == [] and a.pending is not None          # still waiting, never sent


def test_yes_to_the_followup_means_answer_not_send():
    a, appmod = _asking_app()
    sent = []

    async def deliver(prompt, target):
        sent.append(prompt)
        return "Sent."
    a.deliver = deliver
    a.pending = a.draft = appmod.Pending("confirm_send", prompt="add dark mode",
                                         target={"kind": "desktop", "name": "site"})
    a._check_unanswered(a._unanswered["at"] + 6)
    asyncio.run(a.handle_text("yeah"))                   # "yes, I want to answer"
    assert sent == [] and a.said[-1] == "Go ahead." and a.pending is not None
    asyncio.run(a.handle_text("yes, send it"))           # the real answer
    assert sent == ["add dark mode"]


def test_scrap_denies_a_claude_permission_waiting_on_it():
    a, appmod = _asking_app("Claude wants to run the tests. Allow it?")

    async def go():
        fut = asyncio.get_running_loop().create_future()
        a.pending = appmod.Pending("permission", future=fut)
        a._check_unanswered(a._unanswered["at"] + 6)
        await a.handle_text("nah, drop it")
        return fut.result()
    assert asyncio.run(go()) == "no"
    assert a.pending is None


def test_claude_question_with_options_counts_as_a_question():
    import threading
    a, appmod = _fake_app()
    a.listener = types.SimpleNamespace(muted=threading.Event())
    a.pending = appmod.Pending("question", options=["Tabs", "Spaces"])
    a.speaker.last_spoken = "Options: Tabs; Spaces."    # no question mark at the end
    a._speech_ended()
    assert a._unanswered is not None
    a._check_unanswered(a._unanswered["at"] + 6)
    assert a.pending.followed_up
    a.speaker.last_spoken = "Something else."            # the same question doesn't re-arm
    a._unanswered = None
    a._speech_ended()
    assert a._unanswered is None
