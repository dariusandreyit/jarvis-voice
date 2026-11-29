"""Settings, read from config.json beside the project (created on first run).

Every key has a default, so a missing or partial config.json still works.
Environment variables named JARVIS_<KEY> (upper case) override the file.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import sys

ROOT = Path(__file__).resolve().parent.parent   # the code (inside the app when installed)
FROZEN = getattr(sys, "frozen", False)          # running as the installed Jarvis.exe


def _data_dir() -> Path:
    """Where your settings and Jarvis's memory live.

    From source: beside the code (config.json, jarvis_home/), as before.
    Installed: %APPDATA%\\Jarvis, so updates and uninstalls never touch it.
    JARVIS_DATA_DIR overrides both."""
    if os.environ.get("JARVIS_DATA_DIR"):
        return Path(os.environ["JARVIS_DATA_DIR"])
    if FROZEN:
        return Path(os.environ.get("APPDATA", Path.home())) / "Jarvis"
    return ROOT


DATA = _data_dir()
CONFIG_PATH = DATA / "config.json"
HOME = DATA / "jarvis_home"          # the brain's working directory + memory
CLAUDE_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))


@dataclass
class Config:
    # What Jarvis calls you.
    user_name: str = "sir"
    # Names speech recognition should expect (your projects, friends, places), comma-separated.
    # Filled in automatically when learn_about_you is on.
    vocab: str = ""
    # May Jarvis learn how you talk and remember personal things? "ask" (on first start),
    # "yes" or "no". Change it by voice: "you can / stop learning about me".
    learn_about_you: str = "ask"

    # ── listening ──
    # "wake": act on speech that starts with the wake word, or any speech while
    #         you're mid-conversation with Jarvis (see conversation_seconds).
    # "always": act on everything you say (good with a headset).
    listen_mode: str = "wake"
    wake_words: list[str] = field(default_factory=lambda: [
        "jarvis", "jervis", "javis", "jarvas", "travis", "service", "jarves"])
    # How Jarvis decides you're talking to him:
    #   smart  = wake word starts a conversation; it stays open while you're actually
    #            talking to him, closes on its own, and the brain ignores lines that
    #            weren't for him
    #   strict = wake word every time (answers to his questions still count)
    #   open   = everything for conversation_seconds after anyone spoke (old behaviour)
    awareness: str = "smart"
    conversation_seconds: float = 40.0         # only used by awareness = open
    # Apps that mean "you're in a call" when they're using the mic.
    call_apps: list[str] = field(default_factory=lambda: [
        "discord", "teams", "zoom", "slack", "skype", "whatsapp", "telegram",
        "signal", "webex", "guilded", "mumble", "teamspeak", "ts3client"])
    # While you're in one of these (window title or exe), or any full-screen game,
    # Jarvis never touches your real mouse or keyboard; he waits till you're out.
    games: list[str] = field(default_factory=lambda: [
        "minecraft", "valorant", "fortnite", "roblox", "counter-strike", "cs2.exe",
        "league of legends", "rocket league", "apex legends", "overwatch", "grand theft auto",
        "call of duty", "rainbow six", "elden ring", "terraria", "among us", "genshin"])
    closing_tone: bool = True                 # soft sound when a conversation closes
    # Talk over Jarvis to interrupt him (his own voice is filtered out).
    barge_in: bool = True
    # Press this to talk without the wake word / to interrupt Jarvis.
    hotkey: str = "<ctrl>+<alt>+j"
    mic_device: int | str | None = None        # None = Windows default mic
    silence_seconds: float = 1.3                # pause that ends a sentence (without Smart Turn)
    # Smart Turn: listens to how you speak, so he answers after a short pause when you
    # sound finished, and waits longer when you're mid-thought.
    smart_turn: bool = True
    quick_pause: float = 0.45                   # pause before asking "finished?"
    long_pause: float = 2.4                     # longest wait when you sound mid-thought
    max_utterance_seconds: float = 45.0
    vad_sensitivity: float = 2.6                # higher = needs louder speech

    # ── speech to text ──
    stt_engine: str = "whisper"                 # "whisper" (offline) or "google"
    whisper_model: str = "large-v3-turbo"       # best on your graphics card; small.en on CPU
    whisper_device: str = "auto"                # auto / cuda / cpu
    language: str = "en"

    # ── text to speech ──
    tts_engine: str = "edge"                    # "edge" (neural, online) or "sapi" (offline)
    edge_voice: str = "en-GB-RyanNeural"
    edge_rate: str = "+8%"
    sapi_rate: int = 185

    # ── the brain (the Claude that understands you) ──
    brain_model: str = "claude-sonnet-5-5"      # or opus / haiku
    brain_effort: str = "low"                   # low = fastest replies; medium / high think more
    # Keep Jarvis on your Claude subscription login. If false and an
    # ANTHROPIC_API_KEY is in the environment, Claude Code will bill that key.
    use_subscription_only: bool = True

    # ── Claude Code work ──
    # Read the improved prompt back and wait for "yes" before sending it.
    confirm_before_send: bool = True
    # Permission mode for sessions Jarvis starts itself:
    # default (ask by voice for everything risky) / acceptEdits / bypassPermissions
    jarvis_session_permission_mode: str = "acceptEdits"
    # Folders Jarvis offers as projects, besides the ones Claude Code already knows.
    project_roots: list[str] = field(default_factory=list)
    # Announce when any Claude Code session on this PC finishes or needs you.
    watch_all_sessions: bool = True

    # ── updates (installed app only) ──
    auto_update: bool = True
    update_repo: str = "dariusandreyit/jarvis-voice"   # GitHub releases to update from

    # ── window ──
    show_window: bool = True

    def save(self) -> None:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")


def _coerce(raw: str, current):
    if isinstance(current, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(current, int) and not isinstance(current, bool):
        return int(raw)
    if isinstance(current, float):
        return float(raw)
    if isinstance(current, list):
        return [p.strip() for p in raw.split(",") if p.strip()]
    return raw


def load() -> Config:
    cfg = Config()
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except ValueError as e:
            raise SystemExit(f"config.json is not valid JSON: {e}")
        known = {f.name for f in fields(Config)}
        for k, v in data.items():
            if k in known:
                setattr(cfg, k, v)
    else:
        cfg.save()
    for f in fields(Config):
        env = os.environ.get(f"JARVIS_{f.name.upper()}")
        if env is not None:
            setattr(cfg, f.name, _coerce(env, getattr(cfg, f.name)))
    HOME.mkdir(parents=True, exist_ok=True)
    return cfg
