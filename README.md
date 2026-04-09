# Telegram Realtime Voice Agent

A Telegram userbot that picks up voice calls and holds a live AI conversation using the **OpenAI Realtime API** (speech-to-speech, no STT/TTS round-trips). It runs as a real Telegram account authenticated with your phone number.

```
Caller ──voice call──► Telegram ──PCM 48kHz──► resample ──PCM 24kHz──► OpenAI Realtime API
                                                                                │
Caller ◄─voice call──  Telegram ◄─PCM 48kHz──  resample ◄─PCM 24kHz──────────┘
```

## Features

- Answers **incoming** Telegram voice calls automatically
- Makes **outgoing** calls on demand via chat command
- Full **speech-to-speech** — no intermediate transcription latency
- **Semantic VAD** — detects end of speech by meaning, not just silence
- Instant **interruption** — bot stops talking the moment you speak
- Background **noise suppression** (near_field / far_field)
- Configurable **system prompt**, voice, and speed
- **Audio diagnostics** — saves WAV files of every processing stage for debugging

---

## Requirements

- Python 3.10+
- A real Telegram account (phone number) — the bot runs as a userbot, not a bot token
- OpenAI API key with access to the Realtime API
- `libsoxr` system library (for high-quality resampling)

### Install libsoxr

**macOS:**
```bash
brew install libsoxr
```

**Ubuntu / Debian:**
```bash
sudo apt install libsoxr-dev
```

---

## Installation

```bash
git clone https://github.com/linkedapplybot/telegram-realtime-voice-agent.git
cd telegram-realtime-voice-agent
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

---

## Configuration

Copy the example env file and fill in your credentials:

```bash
cp .env.example .env
```

Then open `.env` in any editor.

### Required variables

| Variable | How to get it | Example |
|---|---|---|
| `TELEGRAM_API_ID` | Go to [my.telegram.org](https://my.telegram.org) → **API development tools** → create an app → copy **App api_id** | `12345678` |
| `TELEGRAM_API_HASH` | Same page, copy **App api_hash** | `abc123def456...` |
| `TELEGRAM_PHONE` | Your phone number in international format | `+79991234567` |
| `OPENAI_API_KEY` | [platform.openai.com/api-keys](https://platform.openai.com/api-keys) → **Create new secret key** | `sk-...` |

### Optional variables

| Variable | Description | Default |
|---|---|---|
| `SYSTEM_PROMPT` | Personality / instructions for the AI | Built-in assistant prompt |
| `OPENAI_REALTIME_MODEL` | Realtime API model to use | `gpt-realtime-1.5` |
| `OPENAI_VOICE` | AI voice: `marin`, `alloy`, `ash`, `ballad`, `coral`, `echo`, `sage`, `shimmer`, `verse` | `marin` |
| `OPENAI_OUTPUT_SPEED` | Speech speed multiplier (0.5 = slow, 1.0 = normal, 2.0 = fast) | `1.0` |
| `OPENAI_MAX_OUTPUT_TOKENS` | Max tokens per response (shorter = snappier replies) | `90` |
| `OPENAI_TRANSCRIPTION_MODEL` | Model used to transcribe your speech for logs | `gpt-4o-mini-transcribe` |
| `OPENAI_TRANSCRIPTION_LANGUAGE` | Language hint for transcription (ISO 639-1) | `ru` |
| `OPENAI_TURN_DETECTION_TYPE` | `semantic_vad` (understands meaning) or `server_vad` (silence-based) | `semantic_vad` |
| `OPENAI_VAD_EAGERNESS` | How quickly the bot thinks you finished speaking: `low`, `medium`, `high` | `low` |
| `OPENAI_NOISE_REDUCTION` | Noise suppression mode: `near_field` (headset), `far_field` (room), `none` | `near_field` |
| `OPENAI_VAD_THRESHOLD` | Voice detection threshold for `server_vad` (0.0–1.0) | `0.55` |
| `OPENAI_VAD_PREFIX_PADDING_MS` | Audio padding before speech for `server_vad` | `500` |
| `OPENAI_VAD_SILENCE_DURATION_MS` | Silence duration to end turn for `server_vad` | `950` |
| `PLAYBACK_START_FRAMES` | Frames to buffer before playback starts (increase to reduce glitches) | `28` |
| `MAX_SILENCE_CONCEALMENT_FRAMES` | Silent frames to insert on buffer underrun before resetting | `2` |
| `INPUT_NOISE_GATE_RMS` | Drop input frames below this RMS level (0 = disabled) | `0` |
| `DEBUG_AUDIO` | Set to `1` to save WAV files of every audio stage | `0` |
| `DEBUG_AUDIO_DUMP_DIR` | Directory for debug WAV files | `./debug_audio` |

### Example `.env`

```env
# === REQUIRED ===
TELEGRAM_API_ID=12345678
TELEGRAM_API_HASH=your_api_hash_here
TELEGRAM_PHONE=+79991234567
OPENAI_API_KEY=sk-your-openai-key-here

# === PERSONALITY ===
SYSTEM_PROMPT=You are a helpful voice assistant. Keep answers short and clear.
OPENAI_VOICE=marin
OPENAI_OUTPUT_SPEED=1.0
OPENAI_MAX_OUTPUT_TOKENS=90

# === VOICE DETECTION ===
OPENAI_TURN_DETECTION_TYPE=semantic_vad
OPENAI_VAD_EAGERNESS=low
OPENAI_NOISE_REDUCTION=near_field

# === AUDIO TUNING ===
PLAYBACK_START_FRAMES=28
MAX_SILENCE_CONCEALMENT_FRAMES=2
INPUT_NOISE_GATE_RMS=0

# === DEBUG ===
DEBUG_AUDIO=0
```

---

## Running

```bash
source .venv/bin/activate
python main.py
```

**First run:** Pyrogram will ask you to enter the login code sent to your Telegram account. After that a session file (`voice_bot_session.session`) is saved and you won't need to log in again.

The bot is now running and will answer any incoming voice call automatically.

---

## Making outgoing calls

Send the bot a **private message** from any Telegram account that can message it:

| Message | Action |
|---|---|
| `call 123456789` | Call the user with that Telegram ID |
| `call 123456789 tell me a joke` | Call and open with that topic |
| `позвони 123456789` | Same, Russian keyword |
| `позвони 123456789 расскажи анекдот` | Russian with topic |

> **How to find a Telegram user ID:** forward a message from that person to [@userinfobot](https://t.me/userinfobot).

---

## How to get Telegram API credentials

1. Open [my.telegram.org](https://my.telegram.org) in a browser
2. Log in with your phone number
3. Go to **API development tools**
4. Fill in the app form (any name, any platform)
5. Copy **App api_id** → `TELEGRAM_API_ID`
6. Copy **App api_hash** → `TELEGRAM_API_HASH`

> You can use your personal account or create a separate Telegram account just for the bot.

---

## Audio diagnostics

If the voice quality sounds choppy or robotic, enable debug mode:

```env
DEBUG_AUDIO=1
```

The bot will write WAV files to `./debug_audio/` for each stage:

| File | What it contains |
|---|---|
| `01_telegram_input_48k_mono.wav` | Raw audio received from the caller |
| `02_to_openai_24k_mono.wav` | After resampling, sent to OpenAI |
| `03_openai_out_24k_mono.wav` | Audio received from OpenAI |
| `04_telegram_playback_48k_stereo.wav` | Final audio played back to the caller |

Listen to each file to pinpoint where quality degrades.

---

## How it works

1. **Incoming call** → `pytgcalls` receives raw PCM audio frames (48 kHz, mono)
2. **Resampling down** → `libsoxr` converts 48 kHz → 24 kHz mono
3. **Sent to OpenAI** → streamed via WebSocket to the Realtime API
4. **AI responds** → OpenAI streams back PCM 24 kHz audio
5. **Resampling up** → 24 kHz → 48 kHz stereo
6. **Played back** → `pytgcalls` sends frames to Telegram with precise 20 ms pacing
7. **Interruption** → when the caller speaks, the bot stops instantly

The bridge (`realtime_bridge.py`) automatically tries multiple session config formats to handle different versions of the OpenAI Realtime API.

---

## Dependencies

| Package | Purpose |
|---|---|
| `pyrogram` | Telegram MTProto client (userbot) |
| `TgCrypto` | Fast encryption for Pyrogram |
| `py-tgcalls` | Telegram voice call audio I/O |
| `websockets` | WebSocket connection to OpenAI Realtime API |
| `numpy` | PCM audio frame manipulation |
| `soxr` | High-quality audio resampling (wraps libsoxr) |
| `python-dotenv` | Load `.env` file |
