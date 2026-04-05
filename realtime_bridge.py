"""OpenAI Realtime API WebSocket client.

Handles bidirectional audio streaming between the caller and GPT-4o voice model.
"""

import asyncio
import base64
import json
import logging
import os
from typing import Callable, Optional

import websockets

logger = logging.getLogger(__name__)

REALTIME_URL = "wss://api.openai.com/v1/realtime?model=gpt-4o-realtime-preview-2024-12-17"


class RealtimeBridge:
    """Bridges audio between a Telegram call and OpenAI Realtime API.

    Usage:
        bridge = RealtimeBridge(api_key, system_prompt)
        await bridge.connect()
        bridge.set_audio_callback(my_callback)  # called with 24kHz PCM16 bytes
        await bridge.send_audio(pcm_24k_bytes)
        await bridge.close()
    """

    def __init__(self, api_key: str, system_prompt: str = ""):
        self.api_key = api_key
        self.system_prompt = system_prompt
        self._ws = None  # websockets.ClientConnection (v10+)
        self._audio_callback: Optional[Callable[[bytes], None]] = None
        self._recv_task: Optional[asyncio.Task] = None
        self._response_active = False
        self._current_response_id: Optional[str] = None
        self._current_item_id: Optional[str] = None
        self._audio_out_samples = 0  # tracks how many audio samples AI has sent

    def set_audio_callback(self, callback: Callable[[bytes], None]):
        """Register callback that receives AI audio responses (24kHz PCM16 bytes)."""
        self._audio_callback = callback

    async def connect(self):
        """Open WebSocket connection to OpenAI Realtime API and configure session."""
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "OpenAI-Beta": "realtime=v1",
        }
        self._ws = await websockets.connect(
            REALTIME_URL,
            additional_headers=headers,
            open_timeout=15,
        )
        logger.info("Connected to OpenAI Realtime API")

        await self._configure_session()
        self._recv_task = asyncio.create_task(self._receive_loop())

    async def _configure_session(self):
        """Send session configuration: audio format, VAD, system prompt."""
        session_config = {
            "type": "session.update",
            "session": {
                "modalities": ["audio", "text"],
                "instructions": self.system_prompt or (
                    "You are a helpful voice assistant. "
                    "Keep responses concise and natural for voice conversations. "
                    "Respond in the same language the user speaks."
                ),
                "voice": "alloy",
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "input_audio_transcription": {"model": "whisper-1"},
                "turn_detection": {
                    "type": "server_vad",
                    "threshold": 0.5,
                    "prefix_padding_ms": 300,
                    "silence_duration_ms": 500,
                },
            },
        }
        await self._send(session_config)
        logger.info("Session configured")

    async def send_audio(self, pcm_24k: bytes):
        """Send a chunk of 24kHz PCM16 audio to OpenAI."""
        if not self._ws or self._ws.close_code is not None:
            return
        encoded = base64.b64encode(pcm_24k).decode("utf-8")
        await self._send({
            "type": "input_audio_buffer.append",
            "audio": encoded,
        })

    async def interrupt(self):
        """Interrupt the current AI response (user started speaking)."""
        if not self._response_active or not self._current_item_id:
            return
        logger.info("Interrupting AI response")
        # Tell OpenAI how many samples were actually played so it can truncate
        await self._send({
            "type": "conversation.item.truncate",
            "item_id": self._current_item_id,
            "content_index": 0,
            "audio_end_ms": int(self._audio_out_samples / 24),  # samples → ms at 24kHz
        })
        self._response_active = False
        self._audio_out_samples = 0

    async def close(self):
        """Close the WebSocket connection."""
        if self._recv_task:
            self._recv_task.cancel()
            try:
                await self._recv_task
            except asyncio.CancelledError:
                pass
        if self._ws and not self._ws.close_code is not None:
            await self._ws.close()
        logger.info("Disconnected from OpenAI Realtime API")

    async def _send(self, message: dict):
        """Send a JSON message to OpenAI."""
        if self._ws and not self._ws.close_code is not None:
            await self._ws.send(json.dumps(message))

    async def _receive_loop(self):
        """Continuously receive events from OpenAI and dispatch them."""
        try:
            async for raw in self._ws:
                event = json.loads(raw)
                await self._handle_event(event)
        except websockets.exceptions.ConnectionClosedOK:
            logger.info("OpenAI WebSocket closed normally")
        except Exception as e:
            logger.error(f"OpenAI receive error: {e}")

    async def _handle_event(self, event: dict):
        """Handle a single event from the Realtime API."""
        etype = event.get("type", "")

        if etype == "response.audio.delta":
            # Received an audio chunk from AI
            audio_b64 = event.get("delta", "")
            if audio_b64 and self._audio_callback:
                pcm_bytes = base64.b64decode(audio_b64)
                self._audio_out_samples += len(pcm_bytes) // 2  # bytes → samples
                self._current_item_id = event.get("item_id")
                self._response_active = True
                self._audio_callback(pcm_bytes)

        elif etype == "response.audio.done":
            logger.debug("AI finished speaking")
            self._response_active = False
            self._audio_out_samples = 0

        elif etype == "response.created":
            self._current_response_id = event.get("response", {}).get("id")
            self._response_active = True
            logger.debug(f"AI response started: {self._current_response_id}")

        elif etype == "input_audio_buffer.speech_started":
            logger.debug("User speech detected — interrupting AI if active")
            await self.interrupt()

        elif etype == "input_audio_buffer.speech_stopped":
            logger.debug("User stopped speaking")

        elif etype == "response.audio_transcript.done":
            transcript = event.get("transcript", "")
            logger.info(f"AI said: {transcript}")

        elif etype == "conversation.item.input_audio_transcription.completed":
            transcript = event.get("transcript", "")
            logger.info(f"User said: {transcript}")

        elif etype == "error":
            logger.error(f"OpenAI error: {event.get('error', {})}")

        else:
            logger.debug(f"Unhandled event: {etype}")
