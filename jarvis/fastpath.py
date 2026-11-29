"""Instant local commands: no AI round trip for things like "press enter".

Anything not recognised here goes to the brain. Also: wake-word detection
and yes/no recognition (approvals are matched here, deterministically, so a
"yes" always comes from your own words, never from the AI's judgement).
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass


@dataclass
class Command:
    kind: str
    arg: str = ""
    n: int = 1


def normalise(text: str) -> str:
    t = text.strip().lower()
    t = re.sub(r"[^\w\s'+\-./:]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# Words that can come before his name and still mean you're talking to him.
_LEAD = {"hey", "ok", "okay", "yo", "hi", "so", "um", "uh", "oh", "alright", "right", "well",
         "yeah", "yes", "and", "but", "look", "listen", "wait", "erm", "hmm", "now", "bro",
         "mate", "dude", "man", "anyway", "also", "sorry", "thanks", "cheers"}
# Before a mid-sentence name, these mean you're talking ABOUT him, not to him.
_ABOUT = {"tell", "told", "ask", "asked", "about", "that", "with", "to", "my", "the", "is",
          "was", "and", "made", "built", "named", "called", "like", "this", "from", "for"}


def _is_name(word: str, wake_words: list[str]) -> bool:
    w = re.sub(r"[^\w]", "", word).lower()
    if not w:
        return False
    if w in wake_words:
        return True
    return len(w) >= 4 and bool(difflib.get_close_matches(w, wake_words, n=1, cutoff=0.8))


def strip_wake(text: str, wake_words: list[str]) -> tuple[bool, str]:
    """Is the line spoken TO him? Returns (woken, the line without his name).

    His name counts at the start (after fillers like "okay, alright"), at the end
    ("send it, Jarvis"), or set off by commas in the middle ("can you, Jarvis, see...").
    """
    raw = text.strip()
    words = raw.split()
    for i, word in enumerate(words):
        if not _is_name(word, wake_words):
            continue
        before = [re.sub(r"[^\w]", "", x).lower() for x in words[:i]]
        rest = words[:i] + words[i + 1:]
        if all(b in _LEAD for b in before if b):
            # Start of the line: drop the fillers too.
            return True, " ".join(words[i + 1:]).lstrip(",.!? ")
        if i == len(words) - 1:
            return True, " ".join(words[:-1]).rstrip(",.!? ")
        prev, cur = words[i - 1], word
        vocative = prev.endswith((",", ".", "!", "?", "-")) or cur.endswith((",", "!", "?", "."))
        if vocative and before[-1] not in _ABOUT:
            return True, re.sub(r"\s+", " ", " ".join(rest)).strip()
    return False, raw


def mentions_name(text: str, wake_words: list[str]) -> bool:
    """His name is in there somewhere (maybe talking ABOUT him)."""
    return any(_is_name(w, wake_words) for w in text.split())


_YES = re.compile(r"^(yes|yeah|yep|yup|sure|ok|okay|do it|go ahead|send it|send|allow( it)?|"
                  r"approve( it)?|confirm(ed)?|correct|affirmative|please do|go for it|"
                  r"that's right|sounds good|absolutely|definitely|ship it)\b")
_NO = re.compile(r"^(no|nope|nah|don't|do not|deny|cancel|stop|negative|never mind|nevermind|"
                 r"hold on|wait|scrap that|forget it|reject)\b")


# Words that can sit around a yes without changing it.
_AGREE = {"yes", "yeah", "yep", "yup", "ya", "sure", "ok", "okay", "alright", "do", "it", "go",
          "ahead", "send", "please", "sir", "bro", "mate", "man", "dude", "jarvis", "that's",
          "thats", "that", "fine", "good", "great", "sounds", "perfect", "absolutely",
          "definitely", "confirm", "confirmed", "correct", "right", "now", "for", "of", "course",
          "why", "not", "ship", "approve", "allow", "cool", "let's", "lets", "yes.", "please.",
          "just", "then", "thanks", "thank", "you", "affirmative", "go.", "on", "on.", "sounds",
          "lovely", "nice", "awesome", "mhm", "uh", "um", "huh", "yeah.", "it.", "to", "claude"}
# Words that turn "okay, ..." into something other than a yes.
_DOUBT = {"don't", "dont", "not", "no", "wait", "hold", "but", "think", "if", "maybe",
          "listening", "never", "stop", "cancel", "change", "instead", "actually", "hmm",
          "wrong", "isn't", "didn't", "doesn't", "can't", "won't", "shouldn't"}


def is_yes(text: str) -> bool:
    """A real yes: a yes-word, and nothing in the rest that changes or doubts it.
    "Yeah, send it" is a yes; "Okay, I don't think it's listening" is not."""
    t = normalise(text)
    if not _YES.match(t):
        return False
    words = [w.strip(".,!?") for w in t.split()]
    if " why not" in f" {t}":                          # "sure, why not" is a yes
        words = [w for w in words if w not in ("why", "not")]
    if any(w in _DOUBT for w in words):
        return False
    leftover = [w for w in words if w and w not in _AGREE]
    return len(leftover) <= 2


def is_no(text: str) -> bool:
    return bool(_NO.match(normalise(text)))


# ── a question nobody answered ──
# Said once, five seconds after a question of his gets no answer. Never repeated.
FOLLOW_UP = "Do you want to answer that, or shall I scrap it?"
_SCRAP = re.compile(
    r"^(?:(?:no|nah|nope)\s+)?(?:just\s+)?(?:scrap|drop|bin|ditch|skip|forget|cancel|leave|ignore)"
    r"(?:\s+(?:it|that|this|the question))?\b"
    r"|^(?:no|nah|nope|no thanks|never ?mind|don'?t worry(?: about it)?|not now)$")
_WANT_TO_ANSWER = re.compile(
    r"\b(?:answer|hang on|hold on|one sec(?:ond)?|give me a (?:sec(?:ond)?|minute|moment)|"
    r"let me think|wait)\b"
    r"|^(?:yes|yeah|yep|yup|sure|ok|okay|go on)(?:\s+(?:please|i do|sir))?$")


def followup_choice(text: str) -> str | None:
    """Your reply to FOLLOW_UP: "scrap", "answer", or None (then it's probably the answer
    itself). A bare "yes" means "I'll answer", never "yes" to the original question."""
    t = normalise(text).strip(" .!?,")
    t = re.sub(r"[.,!?]", "", t)
    if re.search(r"\b(?:don'?t|not|won'?t|no need to)\s+(?:\w+\s+){0,2}answer", t):
        return "scrap"                    # "I don't want to answer"
    if _SCRAP.search(t):
        return "scrap"
    if _WANT_TO_ANSWER.search(t):
        return "answer"
    return None


_SIMPLE = {
    "copy": "ctrl+c", "copy that": "ctrl+c", "paste": "ctrl+v", "paste it": "ctrl+v",
    "cut": "ctrl+x", "undo": "ctrl+z", "undo that": "ctrl+z", "redo": "ctrl+y",
    "save": "ctrl+s", "save it": "ctrl+s", "save file": "ctrl+s", "select all": "ctrl+a",
    "new line": "shift+enter", "enter": "enter", "press enter": "enter", "submit": "enter",
    "tab": "tab", "escape": "esc", "close tab": "ctrl+w", "new tab": "ctrl+t",
    "close window": "alt+f4", "switch window": "alt+tab", "next tab": "ctrl+tab",
    "previous tab": "ctrl+shift+tab", "go back": "alt+left", "go forward": "alt+right",
    "refresh": "f5", "reload": "f5", "find": "ctrl+f", "show desktop": "win+d",
    "minimize": "win+down", "minimise": "win+down", "maximize": "win+up", "maximise": "win+up",
    "delete": "del", "backspace": "backspace", "page down": "pagedown", "page up": "pageup",
    "zoom in": "ctrl+plus", "zoom out": "ctrl+minus", "take a screenshot": "win+shift+s",
}

_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
        "eight": 8, "nine": 9, "ten": 10, "a bit": 2, "a little": 2, "a lot": 15, "more": 5}


def _count(s: str, default: int) -> int:
    s = s.strip()
    if not s:
        return default
    m = re.search(r"\d+", s)
    if m:
        return int(m.group())
    for k, v in _NUM.items():
        if k in s:
            return v
    return default


# "image search red sports cars", "google images of the eiffel tower",
# "show me pictures of minecraft castles", "search images for cosy bedrooms"
_IMAGES = re.compile(
    r"^(?:(?:can you |could you |please )?(?:do an? |do )?)?"
    r"(?:google images?(?: search)?|image search|images? search|search (?:google )?(?:for )?images?|"
    r"search (?:for )?(?:pictures|photos|pics)|"
    r"(?:show|find|get|pull up) me (?:some )?(?:pictures|images|photos|pics))"
    r"(?:\s+(?:of|for|on))?\s+(.+)$")


def parse(text: str) -> Command | None:
    t = normalise(text).rstrip(".")
    if not t:
        return None

    if t in ("stop", "stop talking", "shut up", "be quiet", "quiet", "silence", "enough",
             "okay stop", "ok stop", "that's enough", "thanks that's enough", "hush"):
        return Command("stop_talking")
    if t in ("cancel", "cancel that", "never mind", "nevermind", "forget it", "scrap that"):
        return Command("cancel")
    if t in ("stop listening", "go to sleep", "sleep", "mute", "pause listening", "take a break"):
        return Command("pause")
    if t in ("wake up", "start listening", "unmute", "i'm back", "resume listening"):
        return Command("resume")
    if t in ("fresh start", "reset", "reset conversation", "start over", "new conversation",
             "forget this conversation"):
        return Command("reset_brain")
    if t in ("repeat", "repeat that", "say that again", "what did you say", "come again"):
        return Command("repeat")
    if t in ("start dictation", "dictation mode", "dictate", "start dictating", "take dictation"):
        return Command("dictation_on")
    if t in ("new prompt", "start a prompt", "compose a prompt", "long prompt", "let me explain",
             "i'll explain", "take notes", "let me describe it"):
        return Command("compose_on")
    if t in ("goodbye", "shut down jarvis", "exit jarvis", "quit jarvis", "goodbye jarvis"):
        return Command("quit")

    if t in ("show me your screen", "show me what you're doing", "show your screen",
             "show me your browser", "let me see your screen",
             "show me what you are doing", "show your browser"):
        return Command("browser_show")
    if t in ("hide your screen", "hide your browser", "take it back", "hide it", "put it away",
             "hide that", "go back off screen", "take your screen back"):
        return Command("browser_hide")
    if t in ("bring that tab over", "bring it over", "give me that tab", "open that in my browser",
             "bring that over", "hand it over", "send me that tab"):
        return Command("browser_hand_over")

    if t in _SIMPLE:
        return Command("press", _SIMPLE[t])

    m = re.match(r"^(?:type|write|type out)\s+(.+)$", text.strip(), re.I)
    if m:
        return Command("type", m.group(1).strip())
    m = re.match(r"^(?:press|hit|push|tap)\s+(.+?)(?:\s+(\w+)\s+times)?$", t)
    if m:
        return Command("press", m.group(1), _count(m.group(2) or "", 1))
    m = re.match(r"^scroll\s+(up|down|left|right)(.*)$", t)
    if m:
        return Command("scroll", m.group(1), _count(m.group(2), 5))
    m = re.match(r"^(double click|right click|left click|click)$", t)
    if m:
        return Command("click", m.group(1))
    m = re.match(r"^(?:move )?(?:the )?mouse\s+(up|down|left|right)(.*)$", t)
    if m:
        return Command("mouse", m.group(1), _count(m.group(2), 100) if m.group(2).strip() else 100)
    m = _IMAGES.match(t)
    if m and m.group(1).strip(" .?!"):
        return Command("image_search", m.group(1).strip(" .?!"))
    m = re.match(r"^(?:open|launch|start)\s+(.+)$", t)
    if m:
        target = m.group(1).strip()
        blocked = ("session", "project", "claude", "file", "folder", "chat", "conversation",
                   "prompt", "the ", "my ", "a new", "new ")
        is_site = bool(re.search(r"\.(com|org|net|io|dev|ai|co|uk|app)\b", target))
        if len(target.split()) == 1 and (is_site or target.startswith("www")):
            return Command("open_url", target)       # just "open github.com", nothing more
        if is_site:
            return None                              # more to it: let the brain handle it
        if len(target.split()) <= 3 and not any(b in target + " " for b in blocked):
            return Command("open_app", target)
    return None


def is_compose_end(text: str) -> bool:
    t = normalise(text).rstrip(".")
    return t in ("send it", "send", "that's it", "thats it", "done", "i'm done", "that's all",
                 "finished", "end prompt", "over", "go", "send that", "ok send it", "okay send it")


def is_dictation_end(text: str) -> bool:
    t = normalise(text).rstrip(".")
    return t in ("stop dictation", "end dictation", "stop dictating", "done dictating",
                 "exit dictation")


# Words a sentence doesn't normally end on: if the transcript stops on one, you
# probably paused mid-thought ("where do you get the ...").
_DANGLING = {"the", "a", "an", "to", "of", "and", "or", "but", "about", "for", "with", "in",
             "on", "at", "from", "into", "onto", "my", "your", "our", "their", "his", "her",
             "because", "than", "if", "um", "uh", "er", "erm", "uhm", "whether", "whose",
             "like", "uh-huh", "maybe", "also", "then", "plus", "some", "any", "every"}


def looks_unfinished(text: str) -> bool:
    t = text.strip()
    if not t:
        return False
    if t.endswith(("-", "—", "–", "...", "…", ",")):
        return True
    words = normalise(t).rstrip(".?!").split()
    return bool(words) and words[-1] in _DANGLING


_STRONG_DANGLING = {"the", "a", "an", "to", "of", "and", "or", "but", "with", "into", "my",
                    "your", "because", "than", "if", "whether", "from", "about"}


def ends_dangling(text: str) -> bool:
    """The words clearly stop mid-sentence ("...help me with the"). Commas and
    trailing "maybe"/"like" don't count: you often end on those."""
    t = text.strip()
    if t.endswith(("-", "—", "–")):
        return True
    words = normalise(t).rstrip(".?!,").split()
    return bool(words) and words[-1] in _STRONG_DANGLING


# ── Was that for Jarvis? Quick, free rules (the brain judges the rest) ──

_FILLER = {"uh", "um", "umm", "uhm", "hmm", "hm", "mm", "mmm", "ah", "oh", "er", "erm", "eh",
           "haha", "hahaha", "ha", "lol", "huh", "cough", "sigh", "wow", "oops", "ugh", "pfft",
           "yawn", "laughs", "laughter", "laughing", "coughing", "coughs", "music", "applause"}

_ACKS = {"thanks", "thank you", "thanks jarvis", "cheers", "ok", "okay", "ok cool", "okay cool",
         "cool", "nice", "nice one", "perfect", "got it", "gotcha", "got you", "alright",
         "all right", "great", "sweet", "awesome", "good", "lovely", "brilliant", "noted",
         "fair enough", "makes sense", "i see", "right", "yeah thanks", "ok thanks",
         "okay thanks", "cool thanks", "thank you jarvis", "nice thanks", "sick", "bet",
         "say less", "word", "good stuff", "ok perfect", "okay perfect", "love it"}

_CLOSERS = {"that's all", "thats all", "that's it", "thats it", "that's all thanks",
            "that's it thanks", "thanks that's all", "thanks that's it", "never mind",
            "nevermind", "bye", "bye jarvis", "goodbye", "see you", "see ya", "later",
            "i'm good", "im good", "all good", "no that's it", "no that's all", "we're done",
            "we're good", "that'll do", "that will do", "nothing else", "no thanks",
            "that's everything", "i'm done", "done for now", "talk later", "catch you later"}

_NOT_YOU = re.compile(r"\b(not (talking|speaking) to you|wasn't (talking|speaking) to you|"
                      r"i'?m not (talking|speaking) to you|not you|wasn'?t for you|"
                      r"that wasn'?t for you|not for you|i wasn'?t asking you)\b")


def classify(text: str) -> str:
    """'noise' | 'ack' | 'closer' | 'not_you' | 'other' (needs a real look)."""
    t = normalise(text).strip(" .!?,")
    if not t:
        return "noise"
    words = re.findall(r"[a-z']+", t)
    if words and all(w in _FILLER for w in words):
        return "noise"
    if _NOT_YOU.search(t):
        return "not_you"
    if t in _CLOSERS or (len(words) <= 10 and _CLOSER_PHRASES.search(t)):
        return "closer"
    if t in _ACKS:
        return "ack"
    return "other"


# ── Following the conversation (no name needed) ──

_CLOSER_PHRASES = re.compile(r"\b(just go away|go away|leave it|don'?t worry about it|forget it|"
                             r"you can stop|stop listening|that'?s all for now|we'?re done here)\b")

# "He's not listening", "can you hear me?": complaining about him IS talking to him.
_NOT_LISTENING = re.compile(r"\b(not listening|isn'?t listening|stopped listening|ignoring me|"
                            r"(don'?t think|doesn'?t seem( like)?) (it'?s|he'?s|you'?re|it is|he is) "
                            r"(even )?(listening|hearing)|is (it|he) (even )?listening|"
                            r"can you hear me|are you (there|listening)|you there|hello\?|"
                            r"did you hear (me|that)|you('?re| are) not (hearing|listening))\b")

_FOLLOW_ON = re.compile(r"^(anyway|anyways|also|and also|so|ok so|okay so|alright so|right so|"
                        r"what about|how about|and what|plus|oh and|one more thing|another thing|"
                        r"actually|wait|no,? i mean|i mean)\b")
_TO_YOU = re.compile(r"\b(can you|could you|would you|will you|do you|did you|have you|are you|"
                     r"you can|you should|you could|help me|tell me|show me|let me know|"
                     r"what do you think|your|yourself)\b")
_STOP = set("""a an the and or but so to of in on at for with from into about this that these
those it its it's is are was were be been being i i'm im me my we our you your he she they them
their his her what which who how why when where there here just like really very can could would
should will do does did done have has had not no yes yeah okay ok um uh well gonna wanna kind
sort thing things something stuff maybe also then than more some any all get got make think know
mean want need right now one bit""".split())


_NOT_NAMES = {"okay", "alright", "anyway", "anyways", "bro", "bruh", "man", "dude", "mate",
              "guys", "wait", "what", "nah", "yeah", "hey", "look", "listen", "honestly",
              "actually", "sorry", "please", "thanks", "dang", "damn", "bro.", "sure", "nope"}


def content_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z'\-]{3,}", normalise(text)) if w not in _STOP}


def on_topic(text: str, recent: list[str]) -> str:
    """'yes' | 'no' | 'maybe': does a line said WITHOUT his name carry on your talk
    with him? recent = the last few exchange lines ("You: ...", "Jarvis: ...")."""
    t = normalise(text).strip(" .!?,")
    if not t:
        return "no"
    words = t.split()
    # "Jake, push left": someone else's name first.
    first = text.strip().split()[0] if text.strip() else ""
    if (first.endswith(",") and first[:1].isupper() and len(first) > 3
            and first.rstrip(",").lower() not in _STOP | _FILLER | _NOT_NAMES):
        return "no"
    if _NOT_LISTENING.search(t):
        return "yes"
    shared = content_words(text) & content_words(" ".join(recent[-6:]))
    if len(shared) >= 2:
        return "yes"
    if len(words) >= 4 and (_FOLLOW_ON.match(t) or _TO_YOU.search(t)) and shared:
        return "yes"
    if len(words) >= 6 and _TO_YOU.search(t) and _FOLLOW_ON.match(t):
        return "yes"
    return "maybe"


def not_listening(text: str) -> bool:
    return bool(_NOT_LISTENING.search(normalise(text)))
