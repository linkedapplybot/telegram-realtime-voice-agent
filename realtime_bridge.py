"""OpenAI Realtime API WebSocket bridge tuned for Telegram voice calls."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import quote

import websockets

logger = logging.getLogger(__name__)

REALTIME_MODEL = os.environ.get("OPENAI_REALTIME_MODEL", "gpt-realtime-1.5")
REALTIME_URL = f"wss://api.openai.com/v1/realtime?model={quote(REALTIME_MODEL)}"
DEFAULT_VOICE = os.environ.get("OPENAI_VOICE", "marin")
DEFAULT_OUTPUT_SPEED = float(os.environ.get("OPENAI_OUTPUT_SPEED", "1.0"))
DEFAULT_MAX_OUTPUT_TOKENS = os.environ.get("OPENAI_MAX_OUTPUT_TOKENS", "").strip()
DEFAULT_TRANSCRIPTION_MODEL = os.environ.get(
    "OPENAI_TRANSCRIPTION_MODEL", "gpt-4o-mini-transcribe"
)
DEFAULT_TRANSCRIPTION_LANGUAGE = os.environ.get("OPENAI_TRANSCRIPTION_LANGUAGE", "ru")
DEFAULT_TURN_DETECTION_TYPE = os.environ.get(
    "OPENAI_TURN_DETECTION_TYPE", "semantic_vad"
)
DEFAULT_VAD_EAGERNESS = os.environ.get("OPENAI_VAD_EAGERNESS", "low")
DEFAULT_NOISE_REDUCTION = os.environ.get("OPENAI_NOISE_REDUCTION", "near_field")

DEFAULT_SYSTEM_PROMPT = (
    "Ты голосовой ассистент в живом звонке. "
    "Если собеседник говорит по-русски, отвечай только по-русски. "
    "Отвечай очень коротко: одна короткая фраза или максимум два коротких предложения. "
    "Говори медленно, спокойно, ровно, с заметными паузами между мыслями. "
    "Не тараторь. "
    "Не заполняй тишину. "
    "Не начинай разговор сам. "
    "Не задавай лишних встречных вопросов. "
    "Если вопрос неполный, попроси уточнить одной короткой фразой. "
    "Если тебя перебили, сразу остановись."
)


@dataclass
class ConfigError(Exception):
    code: str | None
    param: str | None
    message: str

    def __str__(self) -> str:
        return f"{self.code or 'error'}: {self.param or '-'}: {self.message}"


class RealtimeBridge:
    def __init__(self, api_key: str, system_prompt: str = "", voice: str | None = None):
        self.api_key = api_key
        self.system_prompt = system_prompt or DEFAULT_SYSTEM_PROMPT
        self.voice = voice or DEFAULT_VOICE
        self.output_speed = DEFAULT_OUTPUT_SPEED
        self.max_output_tokens = DEFAULT_MAX_OUTPUT_TOKENS
        self.turn_detection_type = DEFAULT_TURN_DETECTION_TYPE
        self.vad_eagerness = DEFAULT_VAD_EAGERNESS

        self._ws: Optional[websockets.WebSocketClientProtocol] = None
        self._recv_task: Optional[asyncio.Task] = None
        self._send_lock = asyncio.Lock()
        self._config_waiter: Optional[asyncio.Future] = None

        self._audio_callback: Optional[Callable[[bytes], None]] = None
        self._interrupt_callback: Optional[Callable[[], None]] = None
        self._response_active = False
        self._current_item_id: Optional[str] = None
        self._played_audio_ms = 0
        self._config_mode = "unknown"

    def set_audio_callback(self, callback: Callable[[bytes], None]) -> None:
        self._audio_callback = callback

    def set_interrupt_callback(self, callback: Callable[[], None]) -> None:
        self._interrupt_callback = callback

    def mark_audio_played(self, ms: int) -> None:
        self._played_audio_ms += ms

    async def connect(self) -> None:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "OpenAI-Beta": "realtime=v1",
        }
        self._ws = await websockets.connect(
            REALTIME_URL,
            additional_headers=headers,
            open_timeout=20,
            ping_interval=20,
            ping_timeout=20,
            max_size=None,
        )
        logger.info("Connected to OpenAI Realtime API using model %s", REALTIME_MODEL)

        self._recv_task = asyncio.create_task(self._receive_loop())
        try:
            await self._configure_session_with_fallbacks()
        except Exception:
            await self.close()
            raise

    async def _configure_session_with_fallbacks(self) -> None:
        candidates = [
            ("ga_with_type", self._build_ga_session_update(include_type=True)),
            ("ga_no_type", self._build_ga_session_update(include_type=False)),
            ("legacy", self._build_legacy_session_update()),
        ]

        last_exc: Exception | None = None
        for mode, payload in candidates:
            current = json.loads(json.dumps(payload))
            while True:
                try:
                    await self._send_session_update(current)
                    self._config_mode = mode
                    logger.info(
                        "Realtime session configured: mode=%s voice=%s speed=%.2f turn_detection=%s",
                        mode,
                        self.voice,
                        self.output_speed,
                        self.turn_detection_type if mode != "legacy" else "server_vad",
                    )
                    return
                except ConfigError as exc:
                    last_exc = exc
                    logger.warning("session.update rejected in mode=%s: %s", mode, exc)
                    if (
                        exc.code == "unknown_parameter"
                        and exc.param
                        and self._prune_unknown_parameter(current, exc.param)
                    ):
                        logger.info(
                            "Removed unsupported field %s and retrying mode=%s",
                            exc.param,
                            mode,
                        )
                        continue
                    break

        if last_exc is not None:
            raise last_exc
        raise RuntimeError("Failed to configure realtime session")

    def _prune_unknown_parameter(self, payload: dict, dotted_path: str) -> bool:
        parts = dotted_path.split(".")
        if not parts:
            return False
        node = payload
        for key in parts[:-1]:
            if not isinstance(node, dict) or key not in node:
                return False
            node = node[key]
        leaf = parts[-1]
        if isinstance(node, dict) and leaf in node:
            del node[leaf]
            return True
        return False

    def _build_turn_detection(self) -> dict:
        if self.turn_detection_type == "semantic_vad":
            return {
                "type": "semantic_vad",
                "create_response": True,
                "interrupt_response": True,
                "eagerness": self.vad_eagerness,
            }
        return {
            "type": "server_vad",
            "create_response": True,
            "interrupt_response": True,
            "threshold": float(os.environ.get("OPENAI_VAD_THRESHOLD", "0.55")),
            "prefix_padding_ms": int(
                os.environ.get("OPENAI_VAD_PREFIX_PADDING_MS", "500")
            ),
            "silence_duration_ms": int(
                os.environ.get("OPENAI_VAD_SILENCE_DURATION_MS", "950")
            ),
        }

    def _build_transcription(self) -> dict:
        transcription: dict = {"model": DEFAULT_TRANSCRIPTION_MODEL}
        if DEFAULT_TRANSCRIPTION_LANGUAGE:
            transcription["language"] = DEFAULT_TRANSCRIPTION_LANGUAGE
        return transcription

    def _build_ga_session_update(self, include_type: bool) -> dict:
        session = {
            "modalities": ["audio", "text"],
            "instructions": self.system_prompt,
            **(
                {"max_output_tokens": int(self.max_output_tokens)}
                if self.max_output_tokens
                else {}
            ),
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "transcription": self._build_transcription(),
                    "turn_detection": self._build_turn_detection(),
                },
                "output": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "voice": self.voice,
                    "speed": self.output_speed,
                },
            },
        }
        # Apply optional noise reduction only if explicitly configured
        nr = (DEFAULT_NOISE_REDUCTION or "").strip().lower()
        if nr not in {"none", "off", "disabled", ""}:
            session["audio"]["input"]["noise_reduction"] = {
                "type": DEFAULT_NOISE_REDUCTION
            }
        logger.debug(
            "GA session update built: speed=%.3f, noise_reduction=%s, turn_detection=%s",
            self.output_speed,
            nr,
            self.turn_detection_type,
        )
        if include_type:
            session["type"] = "realtime"
        return {"type": "session.update", "session": session}

    def _build_legacy_session_update(self) -> dict:
        return {
            "type": "session.update",
            "session": {
                "modalities": ["audio", "text"],
                "instructions": self.system_prompt,
                **(
                    {"max_output_tokens": int(self.max_output_tokens)}
                    if self.max_output_tokens
                    else {}
                ),
                "voice": self.voice,
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "input_audio_noise_reduction": {"type": DEFAULT_NOISE_REDUCTION},
                "input_audio_transcription": self._build_transcription(),
                "turn_detection": {
                    "type": "server_vad",
                    "create_response": True,
                    "interrupt_response": True,
                    "threshold": float(os.environ.get("OPENAI_VAD_THRESHOLD", "0.55")),
                    "prefix_padding_ms": int(
                        os.environ.get("OPENAI_VAD_PREFIX_PADDING_MS", "500")
                    ),
                    "silence_duration_ms": int(
                        os.environ.get("OPENAI_VAD_SILENCE_DURATION_MS", "950")
                    ),
                },
            },
        }

    async def _send_session_update(self, payload: dict) -> None:
        loop = asyncio.get_running_loop()
        self._config_waiter = loop.create_future()
        await self._send(payload)
        try:
            await asyncio.wait_for(self._config_waiter, timeout=5)
        finally:
            self._config_waiter = None

    async def send_audio(self, pcm_24k: bytes) -> None:
        if not self._ws or self._ws.close_code is not None or not pcm_24k:
            return
        await self._send(
            {
                "type": "input_audio_buffer.append",
                "audio": base64.b64encode(pcm_24k).decode("utf-8"),
            }
        )

    async def interrupt(self) -> None:
        if self._interrupt_callback:
            self._interrupt_callback()

        if not self._response_active or not self._current_item_id:
            self._played_audio_ms = 0
            return

        await self._send(
            {
                "type": "conversation.item.truncate",
                "item_id": self._current_item_id,
                "content_index": 0,
                "audio_end_ms": int(self._played_audio_ms),
            }
        )
        logger.info(
            "Interrupting AI response at %sms of played audio", self._played_audio_ms
        )
        self._response_active = False
        self._played_audio_ms = 0

    async def close(self) -> None:
        if self._recv_task is not None:
            self._recv_task.cancel()
            try:
                await self._recv_task
            except asyncio.CancelledError:
                pass
            self._recv_task = None
        if self._ws and self._ws.close_code is None:
            await self._ws.close()
        self._ws = None
        logger.info("Disconnected from OpenAI Realtime API")

    async def _send(self, message: dict) -> None:
        if not self._ws or self._ws.close_code is not None:
            return
        async with self._send_lock:
            await self._ws.send(json.dumps(message))

    async def _receive_loop(self) -> None:
        try:
            assert self._ws is not None
            async for raw in self._ws:
                await self._handle_event(json.loads(raw))
        except websockets.exceptions.ConnectionClosedOK:
            logger.info("OpenAI WebSocket closed normally")
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.error("OpenAI receive error: %s", exc, exc_info=True)

    async def _handle_event(self, event: dict) -> None:
        etype = event.get("type", "")

        if etype == "session.updated":
            if self._config_waiter is not None and not self._config_waiter.done():
                self._config_waiter.set_result(event.get("session"))
            return

        if etype == "response.created":
            self._response_active = True
            self._played_audio_ms = 0
            return

        if etype in {"response.audio.delta", "response.output_audio.delta"}:
            audio_b64 = event.get("delta", "")
            if audio_b64 and self._audio_callback:
                self._current_item_id = event.get("item_id")
                self._response_active = True
                self._audio_callback(base64.b64decode(audio_b64))
            return

        if etype in {
            "response.audio.done",
            "response.output_audio.done",
            "response.done",
            "response.cancelled",
        }:
            self._response_active = False
            self._played_audio_ms = 0
            return

        if etype == "input_audio_buffer.speech_started":
            await self.interrupt()
            return

        if etype in {
            "response.audio_transcript.done",
            "response.output_audio_transcript.done",
        }:
            logger.info("AI said: %s", event.get("transcript", ""))
            return

        if etype == "conversation.item.input_audio_transcription.completed":
            logger.info("User said: %s", event.get("transcript", ""))
            return

        if etype == "error":
            error = event.get("error", {}) or {}
            logger.error("OpenAI error: %s", error)
            if self._config_waiter is not None and not self._config_waiter.done():
                self._config_waiter.set_exception(
                    ConfigError(
                        code=error.get("code"),
                        param=error.get("param"),
                        message=error.get("message", "Unknown error"),
                    )
                )
            return
