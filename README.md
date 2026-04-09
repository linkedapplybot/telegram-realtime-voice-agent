# Telegram Voice Bot

Голосовой бот для Telegram, который принимает и совершает звонки и разговаривает через OpenAI Realtime API (GPT-4o). Работает как Telegram userbot — авторизуется под реальным номером телефона.

## Возможности

- Принимает входящие голосовые звонки и отвечает голосом через OpenAI Realtime
- Совершает исходящие звонки по команде
- Может сам начать разговор по заданной теме
- Поддержка Semantic VAD — корректное определение конца речи
- Подавление фонового шума (near_field / far_field)
- Настраиваемый системный промпт и голос

## Установка

```bash
git clone https://github.com/linkedapplybot/telegram-realtime-voice-agent.git
cd telegram-realtime-voice-agent
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Скопируй `.env.example` в `.env` и заполни:

```bash
cp .env.example .env
```

## Настройка `.env`

| Переменная | Описание | Дефолт |
|---|---|---|
| `TELEGRAM_API_ID` | API ID из my.telegram.org | обязательно |
| `TELEGRAM_API_HASH` | API Hash из my.telegram.org | обязательно |
| `TELEGRAM_PHONE` | Номер телефона с кодом страны | обязательно |
| `OPENAI_API_KEY` | Ключ OpenAI API | обязательно |
| `OPENAI_REALTIME_MODEL` | Модель Realtime API | `gpt-4o-realtime-preview` |
| `OPENAI_VOICE` | Голос (`marin`, `alloy`, `echo`, `shimmer`, ...) | `marin` |
| `OPENAI_OUTPUT_SPEED` | Скорость речи (0.5–2.0, 1.0 — норма) | `1.0` |
| `SYSTEM_PROMPT` | Системный промпт для бота | встроенный |
| `OPENAI_TURN_DETECTION_TYPE` | `semantic_vad` или `server_vad` | `semantic_vad` |
| `OPENAI_VAD_EAGERNESS` | Чувствительность VAD: `low`, `medium`, `high` | `low` |
| `OPENAI_NOISE_REDUCTION` | Подавление шума: `near_field`, `far_field`, `none` | `near_field` |
| `PLAYBACK_START_FRAMES` | Кол-во кадров перед началом воспроизведения (буфер) | `28` |
| `MAX_SILENCE_CONCEALMENT_FRAMES` | Кол-во тихих кадров при underrun перед сбросом | `2` |
| `INPUT_NOISE_GATE_RMS` | Шумовые ворота на входе (0 = выключено) | `0` |
| `AUTO_CALL_USER_ID` | Telegram user_id для автозвонка при старте | — |
| `AUTO_CALL_TOPIC` | Тема, с которой бот начнёт разговор при автозвонке | — |
| `DEBUG_AUDIO` | Запись WAV-файлов всех стадий аудио | `0` |
| `DEBUG_AUDIO_DUMP_DIR` | Куда сохранять WAV-файлы | `./debug_audio` |

## Запуск

```bash
source .venv/bin/activate
python main.py
```

При первом запуске Pyrogram попросит ввести код из Telegram. Сессия сохраняется в `voice_bot_session.session`.

## Команды

Отправь боту (в личку) сообщение:

| Команда | Описание |
|---|---|
| `call <user_id>` | Позвонить пользователю с id |
| `call <user_id> <тема>` | Позвонить и начать разговор по теме |
| `позвони <user_id>` | То же самое |
| `позвони <user_id> <тема>` | Позвонить и начать разговор по теме |

**Примеры:**
```
call 123456789
call 123456789 расскажи анекдот про Штирлица
позвони 123456789 обсуди планы на выходные
```

## Автозвонок при старте

Чтобы бот позвонил автоматически при запуске, добавь в `.env`:

```env
AUTO_CALL_USER_ID=123456789
AUTO_CALL_TOPIC=Привет! Расскажи мне анекдот.
```

## Аудио-диагностика

Для отладки качества звука включи `DEBUG_AUDIO=1` — бот будет писать WAV-файлы каждой стадии обработки:

- `01_telegram_input_48k_mono.wav` — аудио от Telegram (вход)
- `02_to_openai_24k_mono.wav` — аудио после ресэмплинга на OpenAI
- `03_openai_out_24k_mono.wav` — аудио от OpenAI (ответ)
- `04_telegram_playback_48k_stereo.wav` — аудио для воспроизведения

## Технические детали

- **Входящий аудио**: PCM16 48kHz mono от Telegram → ресэмпл в 24kHz mono → OpenAI
- **Исходящий аудио**: PCM16 24kHz mono от OpenAI → ресэмпл в 48kHz mono → дублирование в стерео → Telegram
- **Ресэмплер**: libsoxr (высококачественный)
- **VAD**: Semantic VAD (OpenAI) — понимает конец высказывания по смыслу, не только по паузе
- **Прерывание**: при начале речи пользователя бот мгновенно замолкает

## Зависимости

```
pyrogram      — Telegram клиент (userbot)
TgCrypto      — шифрование для Pyrogram
py-tgcalls    — голосовые звонки в Telegram
websockets    — WebSocket для OpenAI Realtime API
numpy         — обработка PCM аудио
soxr          — высококачественный ресэмплер
python-dotenv — загрузка .env файла
```
