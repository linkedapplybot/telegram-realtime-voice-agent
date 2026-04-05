"""Telegram voice call bot bridged to OpenAI Realtime API.

Tuned for fewer audible artifacts in Telegram private calls:
- larger startup prebuffer before playback
- no long repeated-frame concealment (use very short silence instead)
- queued input sending to OpenAI
- frame-queue playback with strict 20 ms pacing
- optional audio diagnostics with WAV dumps
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import deque
from typing import Optional

from dotenv import load_dotenv
from pyrogram import Client, filters, idle
from pyrogram.raw.types import PhoneCallDiscarded, PhoneCallRequested, UpdatePhoneCall
from pytgcalls import PyTgCalls
from pytgcalls import filters as tgfilters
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

from audio import (
    OPENAI_CHUNK_BYTES,
    OPENAI_SAMPLE_RATE,
    TELEGRAM_FRAME_BYTES,
    TELEGRAM_FRAME_MS,
    TELEGRAM_OUT_CHANNELS,
    TELEGRAM_SAMPLE_RATE,
    gate_noise_floor,
    reset_resamplers,
    resample_24k_to_48k_stereo,
    resample_48k_to_24k_mono,
)
from debug_audio import AudioDiagnostics
from realtime_bridge import DEFAULT_SYSTEM_PROMPT, RealtimeBridge

load_dotenv()

LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

API_ID = int(os.environ["TELEGRAM_API_ID"])
API_HASH = os.environ["TELEGRAM_API_HASH"]
OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]
SYSTEM_PROMPT = os.environ.get("SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT)
OPENAI_VOICE = os.environ.get("OPENAI_VOICE", "marin")

FRAME_MS = TELEGRAM_FRAME_MS
FRAME_BYTES = TELEGRAM_FRAME_BYTES
SILENCE_FRAME = b"\x00" * FRAME_BYTES

PLAYBACK_START_FRAMES = int(os.environ.get("PLAYBACK_START_FRAMES", "28"))
MAX_SILENCE_CONCEALMENT_FRAMES = int(os.environ.get("MAX_SILENCE_CONCEALMENT_FRAMES", "2"))
INPUT_NOISE_GATE_RMS = float(os.environ.get("INPUT_NOISE_GATE_RMS", "0"))
INPUT_SEND_QUEUE_SIZE = int(os.environ.get("INPUT_SEND_QUEUE_SIZE", "64"))
OUTPUT_QUEUE_MAX_FRAMES = int(os.environ.get("OUTPUT_QUEUE_MAX_FRAMES", "240"))

_bridge: Optional[RealtimeBridge] = None
_pytgcalls: Optional[PyTgCalls] = None
_active_chat_id: Optional[int] = None

_input_audio_buf = bytearray()
_output_partial_buf = bytearray()
_output_frame_queue: deque[bytes] = deque()
_input_send_queue: Optional[asyncio.Queue[Optional[bytes]]] = None

_audio_sender_task: Optional[asyncio.Task] = None
_input_sender_task: Optional[asyncio.Task] = None
_diagnostics = AudioDiagnostics.from_env()


def clear_output_audio() -> None:
    _output_partial_buf.clear()
    _output_frame_queue.clear()


def on_openai_audio(pcm_24k: bytes) -> None:
    if _active_chat_id is None or not pcm_24k:
        return

    _diagnostics.write_stage("03_openai_out_24k_mono", pcm_24k, OPENAI_SAMPLE_RATE, 1)
    pcm_48k_stereo = resample_24k_to_48k_stereo(pcm_24k)
    if not pcm_48k_stereo:
        return

    _output_partial_buf.extend(pcm_48k_stereo)
    while len(_output_partial_buf) >= FRAME_BYTES:
        frame = bytes(_output_partial_buf[:FRAME_BYTES])
        del _output_partial_buf[:FRAME_BYTES]
        _output_frame_queue.append(frame)
        if len(_output_frame_queue) > OUTPUT_QUEUE_MAX_FRAMES:
            _output_frame_queue.popleft()
        _diagnostics.write_stage("04_telegram_playback_48k_stereo", frame, TELEGRAM_SAMPLE_RATE, TELEGRAM_OUT_CHANNELS)


def _enqueue_input_chunk(chunk: bytes) -> None:
    if _input_send_queue is None:
        return

    try:
        _input_send_queue.put_nowait(chunk)
        return
    except asyncio.QueueFull:
        _diagnostics.bump("input_queue_drops")

    try:
        _input_send_queue.get_nowait()
    except asyncio.QueueEmpty:
        pass

    try:
        _input_send_queue.put_nowait(chunk)
    except asyncio.QueueFull:
        _diagnostics.bump("input_queue_drops")


async def _input_sender() -> None:
    while True:
        assert _input_send_queue is not None
        chunk = await _input_send_queue.get()
        if chunk is None:
            break

        bridge = _bridge
        if bridge is None:
            continue

        try:
            await bridge.send_audio(chunk)
        except Exception as exc:
            _diagnostics.bump("send_audio_errors")
            logger.debug("send_audio error: %s", exc)


async def _audio_sender() -> None:
    loop = asyncio.get_running_loop()
    start_wall = time.time()
    start_mono = loop.time()
    frame_idx = 0
    is_playing = False
    concealment_frames = 0

    while True:
        await asyncio.sleep(0)

        if _pytgcalls is None or _active_chat_id is None:
            break

        if not is_playing:
            if len(_output_frame_queue) < PLAYBACK_START_FRAMES:
                await asyncio.sleep(0.002)
                continue
            start_wall = time.time()
            start_mono = loop.time()
            frame_idx = 0
            concealment_frames = 0
            is_playing = True

        if _output_frame_queue:
            frame = _output_frame_queue.popleft()
            concealment_frames = 0
            frame_is_concealed = False
        else:
            _diagnostics.bump("playback_underruns")
            if concealment_frames < MAX_SILENCE_CONCEALMENT_FRAMES:
                frame = SILENCE_FRAME
                concealment_frames += 1
                frame_is_concealed = True
            else:
                is_playing = False
                clear_output_audio()
                continue

        capture_time = int((start_wall + frame_idx * FRAME_MS / 1000.0) * 1000)

        try:
            from pytgcalls.types import Frame

            await _pytgcalls.send_frame(
                _active_chat_id,
                Device.MICROPHONE,
                frame,
                Frame.Info(capture_time=capture_time),
            )
            if _bridge and not frame_is_concealed:
                _bridge.mark_audio_played(FRAME_MS)
        except Exception as exc:
            _diagnostics.bump("send_frame_errors")
            logger.debug("send_frame error: %s", exc)

        frame_idx += 1
        elapsed = loop.time() - start_mono
        next_time = frame_idx * FRAME_MS / 1000.0
        sleep_time = next_time - elapsed
        if sleep_time > 0:
            await asyncio.sleep(sleep_time)


async def start_bridge(chat_id: int) -> None:
    global _bridge, _active_chat_id, _audio_sender_task, _input_sender_task, _input_send_queue

    reset_resamplers()
    clear_output_audio()
    _input_audio_buf.clear()
    _active_chat_id = chat_id
    _input_send_queue = asyncio.Queue(maxsize=INPUT_SEND_QUEUE_SIZE)

    await _diagnostics.start()

    bridge = RealtimeBridge(
        api_key=OPENAI_API_KEY,
        system_prompt=SYSTEM_PROMPT,
        voice=OPENAI_VOICE,
    )
    bridge.set_audio_callback(on_openai_audio)
    bridge.set_interrupt_callback(clear_output_audio)
    await bridge.connect()

    _bridge = bridge
    _input_sender_task = asyncio.create_task(_input_sender())
    _audio_sender_task = asyncio.create_task(_audio_sender())
    logger.info("OpenAI bridge live for chat %s", chat_id)


async def stop_bridge() -> None:
    global _bridge, _active_chat_id, _audio_sender_task, _input_sender_task, _input_send_queue

    if _input_send_queue is not None:
        try:
            _input_send_queue.put_nowait(None)
        except asyncio.QueueFull:
            pass

    for task in (_input_sender_task, _audio_sender_task):
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    _input_sender_task = None
    _audio_sender_task = None
    _input_send_queue = None

    clear_output_audio()
    _input_audio_buf.clear()
    reset_resamplers()

    if _bridge is not None:
        await _bridge.close()
        _bridge = None

    await _diagnostics.stop()
    _active_chat_id = None
    logger.info("Bridge stopped")


async def _accept_or_start_call(pytgcalls: PyTgCalls, user_id: int, incoming: bool) -> None:
    if _active_chat_id is not None:
        logger.warning("Already in a call; ignoring request for %s", user_id)
        return

    try:
        await pytgcalls.play(
            user_id,
            MediaStream(
                ExternalMedia.AUDIO,
                audio_parameters=AudioParameters(bitrate=48000, channels=2),
                audio_flags=MediaStream.Flags.REQUIRED,
                video_flags=MediaStream.Flags.IGNORE,
            ),
            config=CallConfig(timeout=30 if incoming else 60),
        )

        await pytgcalls.record(
            user_id,
            RecordStream(
                audio=True,
                audio_parameters=AudioParameters(bitrate=48000, channels=1),
            ),
        )

        await start_bridge(user_id)
        logger.info("%s call active with %s", "Incoming" if incoming else "Outgoing", user_id)
    except Exception as exc:
        logger.error("Failed to %s call: %s", "answer" if incoming else "start", exc, exc_info=True)


async def main() -> None:
    global _pytgcalls

    app = Client(
        name="voice_bot_session",
        api_id=API_ID,
        api_hash=API_HASH,
        phone_number=os.environ.get("TELEGRAM_PHONE", ""),
    )

    pytgcalls = PyTgCalls(app)
    _pytgcalls = pytgcalls

    @pytgcalls.on_update(tgfilters.stream_frame())
    async def on_frame(client: PyTgCalls, update: StreamFrames) -> None:
        if update.direction != Direction.INCOMING or _bridge is None:
            return

        for frame in update.frames:
            if not frame.frame:
                continue

            _diagnostics.write_stage("01_telegram_input_48k_mono", frame.frame, TELEGRAM_SAMPLE_RATE, 1)

            pcm_24k = resample_48k_to_24k_mono(frame.frame)
            pcm_24k = gate_noise_floor(pcm_24k, INPUT_NOISE_GATE_RMS)
            _diagnostics.write_stage("02_to_openai_24k_mono", pcm_24k, OPENAI_SAMPLE_RATE, 1)

            _input_audio_buf.extend(pcm_24k)
            while len(_input_audio_buf) >= OPENAI_CHUNK_BYTES:
                chunk = bytes(_input_audio_buf[:OPENAI_CHUNK_BYTES])
                del _input_audio_buf[:OPENAI_CHUNK_BYTES]
                _enqueue_input_chunk(chunk)

    @pytgcalls.on_update(tgfilters.stream_end())
    async def on_stream_end(client: PyTgCalls, update: StreamEnded) -> None:
        logger.info("Call ended (%s)", update.chat_id)
        await stop_bridge()

    @app.on_raw_update()
    async def on_raw(client: Client, update, users: dict, chats: dict) -> None:
        if not isinstance(update, UpdatePhoneCall):
            return

        phone_call = update.phone_call
        if isinstance(phone_call, PhoneCallRequested):
            caller_id = phone_call.admin_id
            logger.info("Incoming call from %s; answering", caller_id)
            await _accept_or_start_call(pytgcalls, caller_id, incoming=True)
        elif isinstance(phone_call, PhoneCallDiscarded):
            logger.info("Call discarded")
            await stop_bridge()

    @app.on_message(filters.private & filters.incoming)
    async def on_message(client: Client, message) -> None:
        text = (message.text or "").strip().lower()
        if not text.startswith(("call", "позвони")):
            return

        target_id = int(message.text.split()[1]) if len(message.text.split()) >= 2 and message.text.split()[1].lstrip("-").isdigit() else message.from_user.id
        logger.info("Call command from %s -> %s", message.from_user.id, target_id)
        asyncio.create_task(_accept_or_start_call(pytgcalls, target_id, incoming=False))

    await app.start()
    await pytgcalls.start()
    me = await app.get_me()
    logger.info("Logged in as @%s (%s)", me.username, me.first_name)
    logger.info("Waiting for calls")

    try:
        await idle()
    finally:
        await stop_bridge()
        await app.stop()


if __name__ == "__main__":
    asyncio.run(main())
