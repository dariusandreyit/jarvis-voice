"""Getting to know the user: with their permission, Jarvis learns how they talk.

Protocol:
1. **Ask first.** On first start Jarvis asks whether he may learn about the user.
   The answer is stored as `learn_about_you` ("yes" / "no") in config.json and can be
   changed any time by voice ("stop learning about me", "you can learn about me").
2. **Keep it local.** What the user says to Jarvis is noted in jarvis_home\\heard.jsonl.
   Nothing leaves the PC except the summary step below, which uses the same Claude
   login as the rest of Jarvis. None of it is in the code or the GitHub repo.
3. **Learn in the background.** About once a day (once enough has been said) a short
   Claude call rewrites about-you.md: how the user talks, what "yes" sounds like from
   them, words speech recognition gets wrong, their projects and people, and how
   they like replies. Names worth hearing correctly go into the `vocab` setting.
4. **Easy to see and undo.** "What do you know about me?" reads it back.
   "Forget everything about me" deletes all of it (after a spoken yes).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .config import HOME

HEARD = HOME / "heard.jsonl"            # what the user said to Jarvis (consent only)
ABOUT = HOME / "about-you.md"           # how they talk, read into Jarvis's instructions
STATE = HOME / "profile_state.json"     # when he last learned
PERSONAL = ("about-you.md", "memory.md", "heard.jsonl", "addressing.md", "recent.txt",
            "profile_state.json")

FIRST_AFTER = 25        # lines before the first profile
THEN_AFTER = 60         # new lines before each update
MIN_GAP = 20 * 3600     # and at most about once a day
KEEP = 300              # lines kept for context after learning

ASK_TEXT = ("Can Jarvis learn about you?\n\n"
            "He'd learn how you talk (your words for yes and no, names he mishears) and "
            "remember things you tell him about yourself and your projects, so he "
            "understands you better over time.\n\n"
            "It stays on this computer. You can say \"what do you know about me\" to hear "
            "it, or \"forget everything about me\" to delete it, any time.")


def enabled(cfg) -> bool:
    return getattr(cfg, "learn_about_you", "ask") == "yes"


def note(cfg, text: str) -> None:
    """Record one thing the user said to Jarvis (only with consent)."""
    text = (text or "").strip()
    if not enabled(cfg) or len(text) < 3:
        return
    HOME.mkdir(parents=True, exist_ok=True)
    with HEARD.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"t": int(time.time()), "said": text}, ensure_ascii=False) + "\n")


def _state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _lines() -> list[dict]:
    if not HEARD.exists():
        return []
    out = []
    for line in HEARD.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def due(cfg, now: float | None = None) -> bool:
    if not enabled(cfg):
        return False
    now = now or time.time()
    st = _state()
    lines = _lines()
    new = [x for x in lines if x.get("t", 0) > st.get("learned_up_to", 0)]
    if not st.get("last"):
        return len(new) >= FIRST_AFTER
    return len(new) >= THEN_AFTER and now - st["last"] >= MIN_GAP


LEARN_PROMPT = """You maintain a short profile that helps a voice assistant (Jarvis) understand
one person. Below is the current profile (may be empty) and things they recently said to Jarvis,
transcribed by speech recognition. Rewrite the profile.

Rules:
- Markdown, at most 40 lines, starting with the heading "# How {{user}} talks".
- Cover what helps Jarvis understand them: filler words and restarts to ignore; how they say
  yes / no / stop / "that's all"; phrases that mean "not for you" (thinking aloud, plans,
  talking to others); words speech recognition gets wrong ("X" = Y); their projects, people
  and places by name; how they like replies (length, tone, swearing ok?).
- Keep what's still true from the current profile; drop what the new lines contradict.
- Write instructions to Jarvis ("When they say X, they mean Y"), not a biography.
- Nothing sensitive: no health, money, passwords, addresses, or other people's private details.
- After the profile, one final line: VOCAB: comma-separated proper names (projects, people,
  places, tools) speech recognition should expect. Up to 30.

# Current profile
{current}

# Recently said to Jarvis (oldest first)
{lines}
"""


def build_prompt(current: str, lines: list[dict]) -> str:
    said = "\n".join("- " + x["said"] for x in lines[-400:])
    return LEARN_PROMPT.format(current=current or "(empty)", lines=said)


def apply_result(cfg, text: str, learned_up_to: int) -> None:
    """Write the new profile and vocab from the model's answer."""
    text = text.strip().strip("`")
    vocab = ""
    body = []
    for line in text.splitlines():
        if line.strip().upper().startswith("VOCAB:"):
            vocab = line.split(":", 1)[1].strip()
        else:
            body.append(line)
    profile = "\n".join(body).strip()
    if not profile.startswith("#"):
        raise ValueError("the profile came back in the wrong shape")
    ABOUT.write_text(profile + "\n", encoding="utf-8")
    if vocab:
        cfg.vocab = vocab
        cfg.save()
    lines = _lines()
    keep = lines[-KEEP:]
    HEARD.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in keep),
                     encoding="utf-8")
    STATE.write_text(json.dumps({"last": int(time.time()), "learned_up_to": learned_up_to}),
                     encoding="utf-8")


async def learn(cfg, model: str, log=print) -> bool:
    """One background update of about-you.md. Returns True if it changed."""
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, TextBlock, query

    lines = _lines()
    if not lines:
        return False
    current = ABOUT.read_text(encoding="utf-8") if ABOUT.exists() else ""
    opts = ClaudeAgentOptions(model=model, max_turns=1, allowed_tools=[], cwd=str(HOME),
                              system_prompt="You write concise user profiles for a voice assistant.")
    out = []
    async for msg in query(prompt=build_prompt(current, lines), options=opts):
        if isinstance(msg, AssistantMessage):
            out += [b.text for b in msg.content if isinstance(b, TextBlock)]
    try:
        apply_result(cfg, "".join(out), max(x.get("t", 0) for x in lines))
    except ValueError as e:
        log(f"(couldn't update what I know about you: {e})")
        return False
    log("(updated what I know about how you talk)")
    return True


def summary() -> str:
    """What Jarvis knows, for "what do you know about me"."""
    parts = []
    if ABOUT.exists():
        parts.append(ABOUT.read_text(encoding="utf-8").strip())
    mem = HOME / "memory.md"
    if mem.exists() and mem.read_text(encoding="utf-8").strip():
        parts.append("# Things you asked me to remember\n" + mem.read_text(encoding="utf-8").strip())
    n = len(_lines())
    parts.append(f"(I also have {n} recent things you said to me, kept to learn from.)")
    return "\n\n".join(parts) if parts else "Nothing yet."


def forget(cfg) -> list[str]:
    """Delete everything personal. Returns what was removed."""
    gone = []
    for name in PERSONAL:
        p = HOME / name
        if p.exists():
            p.unlink()
            gone.append(name)
    if cfg.vocab:
        cfg.vocab = ""
        cfg.save()
        gone.append("vocab setting")
    return gone
