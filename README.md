# Jarvis — talk to your PC, and code with Claude by voice

Jarvis listens for its name, understands you with Claude (on your own Claude
subscription), and then either:

- **works in your Claude Code sessions**: turns what you said into a proper
  prompt, types it into the session you're working in (in the Claude desktop
  app), tells you out loud when Claude finishes or asks something, and sums
  up Claude's answer in a sentence or two instead of reading it all out; or
- **uses the computer for you**: opens apps and sites, clicks buttons by
  name, types, presses shortcuts, scrolls, and looks at the screen when it
  needs to.

Built for Windows from two downloaded repos: the architecture ideas (one
long-lived Claude brain, session watching, the "never act on what you just
read" rule, speech-friendly replies) come from `jarvis-main` (which only
works on macOS), and the simple voice loop comes from
`Jarvis-Desktop-Voice-Assistant`. The code is all new and written for Windows.

## Install it (the easy way)

Run **`JarvisSetup.exe`** (about 270 MB). It needs no admin rights and no Python. It adds
Jarvis to the Start menu and, if you tick the boxes, to the desktop and Windows startup.
Uninstall him from Windows Settings, Apps.

- **First start:** he asks you to sign in to your Claude account once (a Claude Pro or Max
  plan). His speech model downloads by itself.
- **NVIDIA graphics card:** the first time, he downloads about 1 GB of graphics-card speech
  files in the background. From the next start, he hears you faster and more accurately.
- **Your settings and memory** live in `%APPDATA%\Jarvis` (config.json, and in jarvis_home
  his memory and `about-you.md`, which describes how you talk). Updating or uninstalling
  leaves them alone.
- **Updates are automatic.** Every few hours he checks this repo's GitHub releases. A new
  version downloads in the background and installs itself when you're not talking to him,
  not in a game or call, and no Claude session of his is working. He's back a minute
  later. No command windows, nothing to click.
- **Getting to know you (your choice).** On first start he asks whether he may learn
  about you. If you say yes, he notes what you say to him and about once a day turns it
  into a short profile (`about-you.md`): how you talk, what your "yes" sounds like, names
  he mishears, your projects and people. That makes him understand you better over time.
  It stays on your PC. Say "what do you know about me?" to hear it, "stop learning about
  me" to pause it, or "forget everything about me" to delete it all (he asks first).
- **To publish an update** (for everyone who installed him):
  `powershell -ExecutionPolicy Bypass -File packaging\release.ps1 -Notes "What changed"`.
  It runs the tests, builds, and uploads the installer as a GitHub release.
- **To make the installer:** `powershell -ExecutionPolicy Bypass -File packaging\build.ps1`
  creates `packaging\output\JarvisSetup.exe`. It needs Inno Setup
  (`winget install JRSoftware.InnoSetup`).

## Working on it from another PC

The code lives on GitHub (`dariusandreyit/jarvis-voice`). On any PC:

```powershell
git clone https://github.com/dariusandreyit/jarvis-voice.git
cd jarvis-voice
powershell -ExecutionPolicy Bypass -File setup.ps1 -Gpu
```

Then run `git pull` before you start and `git push` when you're done, so every PC stays
up to date. Your `config.json`, his memory (`jarvis_home`) and your speaking profile are
deliberately kept out of the repo. After a change, rebuild the installer with
`packaging\build.ps1`.

## Setup from source (for working on the code)

1. Double-click **`start-jarvis.bat`**. On first run it installs everything,
   downloads the speech model (~500 MB) and opens a browser to **sign in to
   Claude**. Jarvis's Claude engine needs its own sign-in. The desktop app's
   login isn't shared with other programs.
2. Optional, for faster recognition on your NVIDIA card:
   `powershell -ExecutionPolicy Bypass -File setup.ps1 -Gpu`

After that, `start-jarvis.bat` just starts it. Or use the **Jarvis** icon on
the desktop. Jarvis also starts by itself when you log in to Windows. Both
shortcuts come from `install-shortcuts.ps1`; run it with `-Remove` to stop the
auto-start. Starting it twice just shows "Jarvis is already running". With no
console window, output goes to `jarvis_home\jarvis.log`. A small status window shows
what Jarvis is doing (blue listening, green hearing you, amber thinking, cyan
speaking) and a log of everything said.

## Talking to it

Start with **"Jarvis, …"**. After that you're in a conversation and can just
talk, no name needed. Saying "Jarvis" on its own gives a little chime: he's
listening.

**He knows when you're not talking to him:**
- **No reply needed:** coughs, laughs and "hmm" are ignored. "Thanks", "ok cool" and
  "got it" get no reply, and the conversation winds down.
- **Talking to someone else:** lines said without his name that weren't meant for him
  get nothing back, such as talking to a friend, game callouts or thinking aloud. Two in
  a row and he stops listening without his name.
- **His name anywhere:** "Okay, alright Jarvis, can you…", "…can you, Jarvis, check this"
  and "send it, Jarvis" all count. "I told Jarvis…" (talking *about* him) is left to his
  judgement.
- **Following the topic:** lines that carry on what you two were discussing (same subject,
  "anyway…", "can you…") count without his name for two minutes after you last talked.
- **In a call:** while Discord, Teams, Zoom and similar apps are using your mic, he only
  responds to his name, your answer to his question, or a clear follow-up within 45
  seconds of his last reply. When unsure, he stays quiet.
- **Catching up:** if he ignored something and you then say his name (or "he's not
  listening"), he picks up what you said in the last minute.
- **A real yes:** "yeah, send it" confirms. "Okay, I don't think it's listening…" doesn't.
- **Unanswered questions:** if he asks you something and you say nothing for 5 seconds
  after he finishes speaking, he asks once: "Do you want to answer that, or shall I scrap
  it?" Say "scrap it" (or "drop it", "never mind") and he drops the question and anything
  waiting on it: a staged prompt isn't sent, and a Claude permission is denied. "I'll
  answer" / "yeah" gets "Go ahead." Silence never counts as a yes, and he won't ask twice.
  He doesn't count while you're talking.
- **Ending it:** "that's all", "never mind" or "bye Jarvis" ends the conversation.
- **Telling him off:** "I wasn't talking to you" stops him at once. He notes the mistake
  (`jarvis_home\addressing.md`) and learns from it. So does having to repeat yourself
  with his name after he stayed quiet.
- **Window length:** after he asks you a question the conversation stays open about 90
  seconds; after a plain answer, about 60. A soft falling tone means it has closed. The
  status window always shows "in conversation, 12s left", "say Jarvis to start" or "in a
  call (discord), say Jarvis".

**Interrupt him any time by talking over him.** He stops mid-sentence and
deals with what you just said. His own voice coming out of the speakers is
filtered out. "Stop" shuts him up. **Ctrl+Alt+J** (or the window's *Talk*
button) also cuts him off and listens.

Pausing to think mid-sentence is fine. A neural voice detector tells your
voice apart from game audio and background noise, and **Smart Turn** listens
to *how* you're speaking: when you sound finished he answers after half a
second; when you sound mid-thought he waits up to about two and a half. If he
already started answering and you carry on, he stops and takes the whole
sentence. The log shows how long each reply took ("timing: words 0.6s, reply
1.4s, voice 1.9s after you stopped").

**He stays quick all day.** His brain starts a fresh conversation each day, or
once it gets long, carrying over his memory and your last few exchanges.

**Pictures:** "show me pictures of minecraft castles", "google images of…" or
"image search…" opens Google Images. If you're in a game, they wait in his
browser until you say "show me".

A short beep means your request went to the brain. Replies start in about a
second: the brain runs Sonnet 5.5 at low effort and speaks each sentence as
soon as it's written.

### Coding with Claude

| Say | What happens |
|---|---|
| "Jarvis, which sessions are running?" | Lists your Claude Code sessions and what each is doing |
| "Jarvis, let's work on the portfolio" | Attaches to that session; prompts go there from now on |
| "Jarvis, add a dark mode toggle to the navbar that remembers the choice" | Writes a full prompt, reads you the gist, **"Shall I send it?"**, then you say "yes" and it's typed into the session |
| "Jarvis, new prompt" … talk for as long as you like … "send it" | For long, multi-part requests |
| "Jarvis, what did Claude say?" | Reads Claude's last reply and sums it up |
| *(Claude finishes)* | "The portfolio session's done: it added the toggle and the tests pass." |
| *(Claude asks a question)* | Jarvis reads the question and options; you answer out loud ("the second one", "use Postgres") |
| "Jarvis, stop Claude" | Interrupts the session |
| "Jarvis, start a new project called recipe app in my Software folder and set up a Next.js site" | Starts a new Claude Code session that Jarvis runs itself, and relays its questions and permission requests to you |

Two kinds of session:
- **Your desktop app sessions.** Jarvis types into them like your hands
  would, and reads Claude's replies from Claude Code's own transcript files,
  so it hears every session on the PC finish or ask for something.
- **Sessions Jarvis starts.** These run through the Claude Agent SDK, so
  permission prompts and questions come straight to Jarvis by voice.
  They're normal Claude Code sessions with your settings and CLAUDE.md. Pick
  one up later in a terminal with `claude --resume`.

### Jarvis's own browser: he works without taking over your screen

Web jobs (Claude chat, searching, sites, web apps) happen in Jarvis's own Edge
window. It sits off-screen with its own profile. He works inside the page, so
your mouse, keyboard and the window you're in are never touched. Keep coding
or gaming while he works.

| Say / do | What happens |
|---|---|
| "Show me your screen" / "show me what you're doing" | His browser comes onto your screen |
| "Take it back" / "hide your screen" | It goes back off-screen and you're returned to your window |
| "Bring that tab over" | The page he's on opens in your own browser |
| **His screen** button in the Jarvis window | A live view of his browser. Click or type in it to use his browser directly |
| "Use my screen…" | He works on your real screen instead (the old way) |

**First time:** ask him to open claude.ai (or any site you want him to use). When he
shows you the window, sign in once; his profile remembers it. He never types
passwords or card details, and he hands CAPTCHAs to you.

### Using the computer

Instant (no AI round trip): *press enter*, *press control shift T*, *type
hello there*, *scroll down a lot*, *click*, *double click*, *right click*,
*copy*, *paste*, *undo*, *save*, *select all*, *new tab*, *close tab*,
*switch window*, *go back*, *open notepad*, *open github.com*, *mouse left
200*, *start dictation* … *stop dictation*.

Anything else goes to the brain, which can see the screen, read the window's
buttons and fields, and chain steps: "open Spotify and play my liked songs",
"click the Deploy button", "what's on my screen?".

**Desktop apps without taking your screen.**
- **In the background:** Jarvis reads an app's buttons and fields without bringing it to
  the front. He presses and fills them through Windows accessibility, with no mouse and
  no keyboard, so you can keep working or gaming.
- **Claude Code prompts:** these go into the Claude app the same way. He fills the
  session's message box and presses its Send button in the background. If you already
  have something typed in that box, he asks before replacing it.
- **When he needs the real mouse or keyboard:**
  - He waits until you pause (two seconds without input).
  - He does it, then gives you back the window you were in, with the pointer where it was.
  - If you touch the mouse or keyboard while he's at it, he stops and leaves it to you.
  - If you're busy for a while, he asks: "I need your screen for a few seconds, OK?"
- **"Use my screen":** lets him go ahead without waiting, for a few minutes.
- **Never while you're gaming:** if a full-screen game is running, or the window you're in
  matches the `games` list (Minecraft, Valorant…), he doesn't touch your mouse or keyboard
  at all. He does the background parts, says "I'll do it when you're out of the game", and
  waits. "Use my screen" overrides this. Things you say directly ("press enter",
  dictation) still go through, because that's you typing by voice.
- **Opening apps:** he launches them straight from Windows' list of installed apps, with no
  Start menu and no typing. When he opens one for his own work, it opens behind your window.
  When you say "open Spotify", it comes to the front, unless you're in a game.
- **New Claude sessions with a model and effort:** "start a new session in Booky on Opus,
  high effort". Jarvis runs these himself, off-screen, so they don't take your screen. They
  also don't show up as tabs in the Claude app. He tells you when Claude's done, and relays
  its questions.

Control: *stop* (shut up), *cancel*, *repeat that*, *go to sleep* /
*Jarvis, wake up*, *fresh start* (clear Jarvis's memory of the conversation),
*goodbye Jarvis*.

## Settings — `config.json`

Created on first run. The useful ones:

| Key | Default | Meaning |
|---|---|---|
| `listen_mode` | `wake` | `always` = no wake word needed (best with a headset) |
| `confirm_before_send` | `true` | Read the prompt's gist back and wait for "yes" |
| `brain_model` | `claude-sonnet-5-5` | `opus` is smarter but slower, `haiku` faster |
| `brain_effort` | `low` | `medium` / `high` think longer before answering |
| `awareness` | `smart` | `strict` = his name every time; `open` = old fixed window of `conversation_seconds` |
| `call_apps` | Discord, Teams, Zoom… | Apps that mean "you're in a call" when using the mic |
| `closing_tone` | `true` | Soft sound when a conversation closes |
| `games` | Minecraft, Valorant… | Windows (title or exe) during which he never touches your mouse/keyboard; full-screen games count anyway |
| `barge_in` | `true` | Talk over Jarvis to interrupt him. Set `false` if he keeps cutting himself off (loud speakers, no headset) |
| `whisper_model` | `large-v3-turbo` | Best on an NVIDIA card (falls back to `small.en` on the processor) |
| `smart_turn` | `true` | Answer as soon as you sound finished; `false` = fixed `silence_seconds` pause |
| `stt_engine` | `whisper` | `google` = online recogniser, no model download |
| `edge_voice` | `en-GB-RyanNeural` | Any Edge neural voice; `tts_engine: "sapi"` for offline |
| `jarvis_session_permission_mode` | `acceptEdits` | For sessions Jarvis starts: `default` asks you about every edit too |
| `project_roots` | `[]` | Folders where your projects live, e.g. `["C:\\Users\\you\\Documents\\Software"]` |
| `watch_all_sessions` | `true` | Announce every session, not just the attached one |
| `hotkey` | `<ctrl>+<alt>+j` | Push-to-talk / interrupt |
| `mic_device` | `null` | Run `start-jarvis.bat --list-mics` to pick one |

## Safety rules built in

- **Approvals are yours.** When Claude asks permission, Jarvis asks you and
  only a spoken yes/no from you answers it. That match is done by simple
  word rules, not by the AI. The brain is blocked from clicking "Allow" in
  the Claude app on its own.
- **Reports can't trigger actions.** When a session finishes, Claude's text
  can contain anything. Jarvis summarises it, but every acting tool is
  refused on those turns. Only your voice starts actions.
- **Jarvis doesn't code or run commands itself.** Its own Claude can read
  files and search the web, and that's it. Engineering goes to Claude Code.
- **Your subscription, not an API key.** Any `ANTHROPIC_*` variable is hidden
  from Claude so it can't silently bill a key.
- Jarvis asks before anything destructive or outward-facing (deleting,
  sending messages, purchases), and won't type passwords or card numbers.
- Slam the mouse into a screen corner to abort a runaway mouse action.

## Limits worth knowing

- Typing into the desktop app works on the session pane the app is showing,
  or one it can open from the sidebar by name. If it can't find the session
  on screen, Jarvis asks you to click it in the sidebar rather than guess.
- Clicking answer buttons for a question *inside the desktop app* is
  best-effort (it looks for buttons labelled with the option). Sessions
  Jarvis starts itself handle questions and permissions properly.
- Terminal sessions can be watched and read, but not typed into.
- Speech recognition runs on the NVIDIA card (about 0.3 seconds a sentence;
  about 2.5 on CPU).
- Usage counts against your normal Claude plan limits.

## Files

| File | What it does |
|---|---|
| `jarvis/app.py` | The conductor: wake word, modes, approvals, routing |
| `jarvis/brain.py` + `persona.md` | The Claude that understands you; edit `persona.md` to change its personality |
| `jarvis/tools.py` | Everything the brain can do |
| `jarvis/sessions.py` | Watches every Claude Code session (status + transcripts) |
| `jarvis/desktop_app.py` | Types into / clicks in the Claude desktop app |
| `jarvis/runner.py` | Sessions Jarvis runs itself (Agent SDK) |
| `jarvis/screengate.py`, `callwatch.py` | Waiting politely for your screen; noticing you're in a call |
| `jarvis/browser.py`, `winfocus.py` | His own off-screen browser; giving your window back |
| `jarvis/computer.py` | Mouse, keyboard, windows, screenshots, accessibility tree |
| `jarvis/fastpath.py` | Instant commands, wake word, yes/no |
| `jarvis/audio.py`, `stt.py`, `tts.py` | Microphone, speech recognition, voice |
| `jarvis/ui.py` | Status window |

Tests: `.venv\Scripts\python -m pytest`
