# Telegram Voice Bot

A Telegram userbot that answers and makes voice calls using the OpenAI Realtime API (GPT-4o). Runs as a real Telegram account — authenticates with a phone number.

## Features

- Answers incoming Telegram voice calls and responds with AI voice in real time
- Makes outgoing calls on demand
- Can initiate a conversation on a given topic
- Semantic VAD — detects end of speech by meaning, not just silence
- Background noise suppression (near_field / far_field)
- Configurable system prompt and voice

## Installation

```bash
git clone https://github.com/linkedapplybot/telegram-realtime-voice-agent.git
cd telegram-realtime-voice-agent
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Copy `.env.example` to `.env` and fill in your credentials:

```bash
cp .env.example .env
```

## Configuration (`.env`)

| Variable | Description | Default |
|---|---|---|
| `TELEGRAM_API_ID` | API ID from my.telegram.org | required |
| `TELEGRAM_API_HASH` | API Hash from my.telegram.org | required |
| `TELEGRAM_PHONE` | Phone number with country code | required |
| `OPENAI_API_KEY` | OpenAI API key | required |
| `OPENAI_REALTIME_MODEL` | Realtime API model | `gpt-4o-realtime-preview` |
| `OPENAI_VOICE` | Voice (`marin`, `alloy`, `echo`, `shimmer`, ...) | `marin` |
| `OPENAI_OUTPUT_SPEED` | Speech speed (0.5–2.0, 1.0 = normal) | `1.0` |
| `SYSTEM_PROMPT` | System prompt for the bot | built-in |
| `OPENAI_TURN_DETECTION_TYPE` | `semantic_vad` or `server_vad` | `semantic_vad` |
| `OPENAI_VAD_EAGERNESS` | VAD sensitivity: `low`, `medium`, `high` | `low` |
| `OPENAI_NOISE_REDUCTION` | Noise suppression: `near_field`, `far_field`, `none` | `near_field` |
| `PLAYBACK_START_FRAMES` | Frames to buffer before playback starts | `28` |
| `MAX_SILENCE_CONCEALMENT_FRAMES` | Silent frames to play on underrun before resetting | `2` |
| `INPUT_NOISE_GATE_RMS` | Input noise gate (0 = disabled) | `0` |
| `AUTO_CALL_USER_ID` | Telegram user_id to call automatically on startup | — |
| `AUTO_CALL_TOPIC` | Topic the bot will open with on auto-call | — |
| `DEBUG_AUDIO` | Write WAV files for each audio stage | `0` |
| `DEBUG_AUDIO_DUMP_DIR` | Directory for WAV debug files | `./debug_audio` |

## Running

```bash
source .venv/bin/activate
python main.py
```

On the first run Pyrogram will ask for the Telegram login code. The session is saved to `voice_bot_session.session`.

## Commands

Send the bot a private message:

| Command | Description |
|---|---|
| `call <user_id>` | Call a user by their Telegram ID |
| `call <user_id> <topic>` | Call and start a conversation on a topic |

**Examples:**
```
call 123456789
call 123456789 tell me a joke
call 123456789 discuss weekend plans
```

## Auto-call on startup

To make the bot call someone automatically when it starts, add to `.env`:

```env
AUTO_CALL_USER_ID=123456789
AUTO_CALL_TOPIC=Hey! Tell me a joke.
```

## Audio diagnostics

Enable `DEBUG_AUDIO=1` to record WAV files for each processing stage:

- `01_telegram_input_48k_mono.wav` — raw audio from Telegram (input)
- `02_to_openai_24k_mono.wav` — audio after resampling to 24kHz (sent to OpenAI)
- `03_openai_out_24k_mono.wav` — audio received from OpenAI
- `04_telegram_playback_48k_stereo.wav` — audio sent back to Telegram

## How it works

- **Input**: PCM16 48kHz mono from Telegram → resample to 24kHz mono → OpenAI Realtime API
- **Output**: PCM16 24kHz mono from OpenAI → resample to 48kHz → duplicate to stereo → Telegram
- **Resampler**: libsoxr (high quality)
- **VAD**: Semantic VAD — understands end of utterance by meaning, not just pause length
- **Interruption**: bot stops speaking immediately when the user starts talking

## Dependencies

```
pyrogram      — Telegram client (userbot)
TgCrypto      — encryption for Pyrogram
py-tgcalls    — Telegram voice calls
websockets    — WebSocket for OpenAI Realtime API
numpy         — PCM audio processing
soxr          — high-quality resampler
python-dotenv — .env file loader
```
