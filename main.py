"""Telegram Voice Call Bot with OpenAI Realtime API.

Waits for incoming calls, answers via pytgcalls, bridges audio to GPT-4o.
Uses pyrogram (not hydrogram) because pyrogram properly delivers UpdatePhoneCall
to on_raw_update handlers — hydrogram silently drops unknown update types.
"""

import asyncio
asyncio.set_event_loop(asyncio.new_event_loop())

import logging
import os

from dotenv import load_dotenv
from pyrogram import Client, idle
from pyrogram.raw.types import (
    PhoneCallRequested,
    PhoneCallDiscarded,
    UpdatePhoneCall,
)
from pytgcalls import PyTgCalls
from pytgcalls.types import (
    CallConfig,
    Device,
    Direction,
    ExternalMedia,
    MediaStream,
    RecordStream,
    StreamEnded,
    StreamFrames,
)
from pytgcalls.types.raw import AudioParameters
from pytgcalls import filters as tgfilters

from audio import resample_48k_to_24k, resample_24k_to_48k
from realtime_bridge import RealtimeBridge

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

API_ID = int(os.environ["TELEGRAM_API_ID"])
API_HASH = os.environ["TELEGRAM_API_HASH"]
OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]
SYSTEM_PROMPT = os.environ.get(
    "SYSTEM_PROMPT",
    "You are a helpful voice assistant. Keep responses concise and natural. "
    "Respond in the same language the user speaks.",
)

_bridge: RealtimeBridge | None = None
_pytgcalls: PyTgCalls | None = None
_active_chat_id: int | None = None

# Audio output buffer: accumulates raw PCM48k bytes from OpenAI,
# drained by _audio_sender_task which sends exactly 20ms frames to ntgcalls.
_audio_buf = bytearray()
_audio_sender_task: asyncio.Task | None = None

FRAME_SAMPLES = 960          # 20ms at 48kHz
FRAME_BYTES   = FRAME_SAMPLES * 2   # 16-bit = 2 bytes/sample
FRAME_MS      = 20           # milliseconds per frame


async def _audio_sender():
    """Drain _audio_buf and push exactly 960-sample frames every 20ms."""
    global _audio_buf
    start = asyncio.get_event_loop().time()
    frame_idx = 0
    while True:
        await asyncio.sleep(0)  # yield
        if _pytgcalls is None or _active_chat_id is None:
            break
        if len(_audio_buf) < FRAME_BYTES:
            await asyncio.sleep(0.005)
            continue
        frame = bytes(_audio_buf[:FRAME_BYTES])
        _audio_buf = _audio_buf[FRAME_BYTES:]

        capture_time = int((start + frame_idx * FRAME_MS / 1000) * 1000)
        try:
            from pytgcalls.types import Frame
            await _pytgcalls.send_frame(
                _active_chat_id,
                Device.MICROPHONE,
                frame,
                Frame.Info(capture_time=capture_time),
            )
        except Exception as e:
            logger.debug(f"send_frame: {e}")

        frame_idx += 1
        # Sleep until next frame boundary
        elapsed = asyncio.get_event_loop().time() - start
        next_time = (frame_idx * FRAME_MS / 1000)
        sleep_time = next_time - elapsed
        if sleep_time > 0:
            await asyncio.sleep(sleep_time)


def on_openai_audio(pcm_24k: bytes):
    """AI sent audio — upsample 24k→48k and append to output buffer."""
    if _active_chat_id is None:
        return
    pcm_48k = resample_24k_to_48k(pcm_24k)
    _audio_buf.extend(pcm_48k)


async def start_bridge(chat_id: int):
    global _bridge, _active_chat_id, _audio_sender_task, _audio_buf
    _active_chat_id = chat_id
    _audio_buf.clear()
    bridge = RealtimeBridge(api_key=OPENAI_API_KEY, system_prompt=SYSTEM_PROMPT)
    bridge.set_audio_callback(on_openai_audio)
    await bridge.connect()
    _bridge = bridge
    _audio_sender_task = asyncio.create_task(_audio_sender())
    logger.info(f"OpenAI bridge live — talking with user {chat_id}")


async def stop_bridge():
    global _bridge, _active_chat_id, _audio_sender_task, _audio_buf
    if _audio_sender_task:
        _audio_sender_task.cancel()
        _audio_sender_task = None
    _audio_buf.clear()
    if _bridge:
        await _bridge.close()
        _bridge = None
    _active_chat_id = None
    logger.info("Bridge stopped")


async def main():
    global _pytgcalls

    app = Client(
        name="voice_bot_session",
        api_id=API_ID,
        api_hash=API_HASH,
        phone_number=os.environ.get("TELEGRAM_PHONE", ""),
    )

    pytgcalls = PyTgCalls(app)
    _pytgcalls = pytgcalls

    # ── Caller audio frames → OpenAI ─────────────────────────────────────────

    @pytgcalls.on_update(tgfilters.stream_frame())
    async def on_frame(client: PyTgCalls, update: StreamFrames):
        if update.direction != Direction.INCOMING or _bridge is None:
            return
        for frame in update.frames:
            if frame.frame:
                await _bridge.send_audio(resample_48k_to_24k(frame.frame))

    # ── Call stream ended ─────────────────────────────────────────────────────

    @pytgcalls.on_update(tgfilters.stream_end())
    async def on_stream_end(client: PyTgCalls, update: StreamEnded):
        logger.info(f"Call ended ({update.chat_id})")
        await stop_bridge()

    # ── Incoming call via raw Telegram update ─────────────────────────────────

    @app.on_raw_update()
    async def on_raw(client: Client, update, users: dict, chats: dict):
        name = type(update).__name__
        logger.info(f"[RAW] {name}")  # log everything for debugging

        if not isinstance(update, UpdatePhoneCall):
            return

        phone_call = update.phone_call

        if isinstance(phone_call, PhoneCallRequested):
            caller_id = phone_call.admin_id
            logger.info(f"Incoming call from user {caller_id} — answering...")

            try:
                # pytgcalls.play() for P2P: handles DH crypto + AcceptCall automatically
                await pytgcalls.play(
                    caller_id,
                    MediaStream(
                        ExternalMedia.AUDIO,
                        audio_parameters=AudioParameters(bitrate=48000, channels=1),
                        audio_flags=MediaStream.Flags.REQUIRED,
                        video_flags=MediaStream.Flags.IGNORE,
                    ),
                    config=CallConfig(timeout=30),
                )
                logger.info("Call answered!")

                await pytgcalls.record(
                    caller_id,
                    RecordStream(
                        audio=True,
                        audio_parameters=AudioParameters(bitrate=48000, channels=1),
                    ),
                )

                await start_bridge(caller_id)

            except Exception as e:
                logger.error(f"Failed to answer: {e}", exc_info=True)

        elif isinstance(phone_call, PhoneCallDiscarded):
            logger.info("Call discarded")
            await stop_bridge()

    # ── Start ─────────────────────────────────────────────────────────────────

    await app.start()
    await pytgcalls.start()

    me = await app.get_me()
    logger.info(f"Logged in as @{me.username} ({me.first_name})")
    logger.info("Waiting for incoming calls from any Telegram account...")

    await idle()
    await app.stop()


if __name__ == "__main__":
    asyncio.run(main())
