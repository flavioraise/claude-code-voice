# claude-code-voice

Dictate prompts to [Claude Code](https://claude.com/claude-code) in Italian; Claude receives them in English.

A `/v` skill that records from your microphone, stops on its own when you stop
talking, transcribes and translates locally with
[faster-whisper](https://github.com/SYSTRAN/faster-whisper), and hands the
English text straight to Claude as the prompt. Nothing is sent to a
transcription service, and there is no clipboard step.

While you speak, a small always-on-top overlay shows an input-level meter and
the running Italian transcript.

Built for Windows with an NVIDIA GPU, with automatic CPU fallback.

---

## Why a skill and not a hook

Claude Code's `UserPromptSubmit` hook cannot replace the text of a prompt — it
can only inject extra context alongside it or block it. Skills can: the
`` !`command` `` syntax runs a shell command *before* the skill content reaches
Claude and substitutes the output in place. So the transcript literally becomes
the prompt.

The built-in `/voice` dictation renders live into the prompt input, but it only
transcribes — it does not translate.

## Why the overlay is a separate window

Claude Code runs skill expansion with stdout and stderr captured and no visible
console, so anything the script draws in the terminal is invisible. The live
feedback therefore lives in a small Tkinter window that never takes focus.

## Requirements

- Python 3.9+
- Claude Code
- A microphone
- Optional: an NVIDIA GPU (CUDA). Without one it falls back to CPU `int8`.

```bash
pip install faster-whisper sounddevice
# NVIDIA GPU only — ctranslate2 needs these DLLs on Windows:
pip install nvidia-cublas-cu12 nvidia-cudnn-cu12
```

## Install

Copy `SKILL.md` and `dictate.py` into `~/.claude/skills/v/`:

```
~/.claude/skills/v/
├── SKILL.md
└── dictate.py
```

Then type `/v` in Claude Code, speak, and stop. The model downloads on first
run (`medium` is about 1.5 GB).

## Usage

```
/v
```

Speak in Italian. Recording ends roughly 1.8 s after you stop talking. Pauses
shorter than `VOICE_HANGSEC` are absorbed, so you can hesitate mid-sentence
without truncating the take.

## Configuration

All settings are environment variables — no config file.

| Variable | Default | What it does |
| --- | --- | --- |
| `VOICE_MODEL` | `medium` | faster-whisper model. `large-v3` translates noticeably better but loads in ~6 s instead of ~3 s. |
| `VOICE_DEVICE` | `auto` | `cuda`, `cpu`, or `auto` (CUDA first, CPU fallback). |
| `VOICE_MIC` | `Gruppo microfoni` | Microphone, matched by **name substring** rather than index, since indices shift when Bluetooth devices connect. A number is used as a literal index. No match falls back to the system default. |
| `VOICE_TASK` | `translate` | `translate` for English output, `transcribe` to keep the spoken language. |
| `VOICE_LANG` | `it` | Spoken language. |
| `VOICE_MAXSEC` | `120` | Hard cap on recording length. |
| `VOICE_HANGSEC` | `1.6` | Trailing silence that ends the take. |
| `VOICE_WAITSEC` | `10` | Give up if nobody speaks. |
| `VOICE_VAD` | `0.5` | Silero VAD sensitivity, 0–1. |
| `VOICE_NOUI` | unset | Set to `1` to disable the overlay. |

`VOICE_MIC` defaults to a device name from the author's machine. If it does not
match anything on yours, the system default microphone is used, so it is safe
to leave alone — but setting it explicitly is more reliable.

Whisper's `translate` task only ever outputs English; that is a property of the
model, not of this script.

## How silence detection works

Every 0.3 s the whole buffer is re-analysed with Silero VAD, which returns
speech intervals. Three quantities come out of that: whether speech ever
started, how much speech there was in total, and how much trailing silence
follows the last interval. Recording stops when there has been at least 0.7 s of
speech and the trailing silence exceeds `VOICE_HANGSEC`.

Volume is deliberately not part of the decision. An earlier version calibrated a
noise floor and compared RMS against it, which broke on microphones with a high
noise floor: the threshold landed above the level of normal speech and nothing
ever registered.

Because Silero itself will not close an interval until `VOICE_HANGSEC` of
silence has passed, and the buffer keeps growing while it waits, the two delays
overlap rather than add — the practical stop latency is about 1.8 s.

## Known limitations

- **The live transcript is Italian, not English.** Translation only happens at
  the end. Translating incrementally would make the text rewrite itself
  constantly, because English word order depends on how the Italian sentence
  finishes.
- **Translation quality is adequate, not great.** Whisper's translation is a
  by-product of a transcription model. On the same test clip, `small` produced
  "the token has fallen", `medium` "the token has fallen", `large-v3` "the token
  has expired". Technical terms and file names are where it slips. Routing the
  Italian transcript through an LLM for translation gives noticeably better
  results at the cost of one API call.
- **Partial transcripts start only once the model has loaded** (~3 s with
  `medium`). Before that you get the level meter alone.
- **Not push-to-talk.** Claude Code owns the terminal keyboard, so the cycle is
  `/v` → Enter → speak. A true hold-to-talk key would need a separate
  background process with a global hotkey.
- **Far-field microphones pick up the room.** A laptop mic array will happily
  transcribe a video playing nearby. A headset mic solves this.

## Troubleshooting

**`[nessun parlato rilevato]`** — no speech was detected. Check that
`VOICE_MIC` resolves to the microphone you are actually speaking into, and try
lowering `VOICE_VAD`.

**Nothing appears while speaking** — the overlay failed to open. Run
`python dictate.py` directly in a terminal to see the error.

**Replay a recording without a microphone**, useful for debugging:

```bash
python dictate.py --wav sample.wav   # mono 16-bit, 16 kHz
```
