#
# This file is part of TEN Framework, an open source project.
# Licensed under the Apache License, Version 2.0.
# See the LICENSE file for more information.
#
import asyncio
import base64
import binascii
import json
import time
from typing import Any

from ten_runtime import (
    AudioFrame,
    AudioFrameDataFmt,
    AsyncExtension,
    AsyncTenEnv,
    Cmd,
    CmdResult,
    Data,
    LogLevel,
    StatusCode,
    VideoFrame,
)

try:
    from websockets.asyncio.server import serve
except ImportError:  # websockets 12 compatibility
    from websockets.server import serve

PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 4 * 1024 * 1024
PERCEPTION_OUTPUT = "unity_perception"


class WebSocketServerExtension(AsyncExtension):
    """Receive PCM audio and JSON perception events from the Unity client."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self._host = "127.0.0.1"
        self._port = 8765
        self._sample_rate = 16000
        self._channels = 1
        self._bytes_per_sample = 2
        self._server: Any = None
        self._ten_env: AsyncTenEnv | None = None
        self._client_active = False
        self._samples_sent = 0

    async def on_init(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.INFO, "WebSocket server initialized")

    async def on_start(self, ten_env: AsyncTenEnv) -> None:
        self._ten_env = ten_env
        host, error = await ten_env.get_property_string("host")
        if error is None and host:
            self._host = host

        port, error = await ten_env.get_property_int("port")
        if error is None and 1 <= port <= 65535:
            self._port = port

        sample_rate, error = await ten_env.get_property_int("sample_rate")
        if error is None and 8000 <= sample_rate <= 192000:
            self._sample_rate = sample_rate

        channels, error = await ten_env.get_property_int("channels")
        if error is None and channels in (1, 2):
            self._channels = channels

        bytes_per_sample, error = await ten_env.get_property_int("bytes_per_sample")
        if error is None and bytes_per_sample == 2:
            self._bytes_per_sample = bytes_per_sample
        elif error is None:
            ten_env.log(
                LogLevel.ERROR,
                "Only signed 16-bit PCM is supported; bytes_per_sample must be 2",
            )
            return

        self._server = await serve(
            self._handle_client,
            self._host,
            self._port,
            max_size=MAX_MESSAGE_BYTES,
            max_queue=8,
            ping_interval=20,
            ping_timeout=20,
        )
        ten_env.log(
            LogLevel.INFO,
            f"WebSocket server listening at ws://{self._host}:{self._port} "
            f"({self._sample_rate} Hz, {self._channels} channel(s), PCM16)",
        )

    async def on_stop(self, ten_env: AsyncTenEnv) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        self._ten_env = None
        self._client_active = False
        ten_env.log(LogLevel.INFO, "WebSocket server stopped")

    async def on_deinit(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.DEBUG, "WebSocket server deinitialized")

    async def on_cmd(self, ten_env: AsyncTenEnv, cmd: Cmd) -> None:
        await ten_env.return_result(CmdResult.create(StatusCode.OK, cmd))

    async def on_data(self, ten_env: AsyncTenEnv, data: Data) -> None:
        ten_env.log(LogLevel.DEBUG, f"Ignoring inbound data: {data.get_name()}")

    async def on_audio_frame(
        self, ten_env: AsyncTenEnv, audio_frame: AudioFrame
    ) -> None:
        ten_env.log(LogLevel.DEBUG, f"Ignoring inbound audio: {audio_frame.get_name()}")

    async def on_video_frame(
        self, ten_env: AsyncTenEnv, video_frame: VideoFrame
    ) -> None:
        ten_env.log(LogLevel.DEBUG, f"Ignoring inbound video: {video_frame.get_name()}")

    async def _handle_client(self, websocket: Any, _path: str | None = None) -> None:
        if self._ten_env is None:
            await websocket.close(code=1011, reason="TEN extension is not ready")
            return
        if self._client_active:
            print(
                "[websocket_server] Rejected client: another client is already connected",
                flush=True,
            )
            await websocket.close(code=1013, reason="A Unity client is already connected")
            return

        self._client_active = True
        self._samples_sent = 0
        peer = getattr(websocket, "remote_address", None)
        print(f"[websocket_server] Client connected: {peer}", flush=True)
        self._ten_env.log(LogLevel.INFO, f"Unity connected from {peer}")
        try:
            async for message in websocket:
                try:
                    if isinstance(message, bytes):
                        await self._forward_audio(message)
                    else:
                        await self._process_json_message(message)
                except (ValueError, binascii.Error, json.JSONDecodeError) as error:
                    self._ten_env.log(LogLevel.WARN, f"Rejected Unity message: {error}")
                    await websocket.send(
                        json.dumps(
                            {"v": PROTOCOL_VERSION, "type": "error", "error": str(error)}
                        )
                    )
                except Exception as error:
                    self._ten_env.log(LogLevel.ERROR, f"Failed to process Unity message: {error}")
                    await websocket.send(
                        json.dumps(
                            {
                                "v": PROTOCOL_VERSION,
                                "type": "error",
                                "error": "TEN could not forward the message",
                            }
                        )
                    )
        finally:
            self._client_active = False
            print(f"[websocket_server] Client disconnected: {peer}", flush=True)
            self._ten_env.log(LogLevel.INFO, f"Unity disconnected from {peer}")

    async def _process_json_message(self, message: str) -> None:
        try:
            envelope: Any = json.loads(message)
        except json.JSONDecodeError as error:
            raise ValueError(f"Invalid JSON: {error.msg}") from error
        if not isinstance(envelope, dict):
            raise ValueError("Each WebSocket text message must be a JSON object")

        message_type = envelope.get("type")
        metadata = envelope.get("metadata", {})
        if not isinstance(metadata, dict):
            raise ValueError("metadata must be a JSON object")

        audio_value = envelope.get("audio")
        data_value = envelope.get("data")
        if audio_value is None and isinstance(data_value, dict):
            audio_value = data_value.get("audio")

        if message_type == "audio" or (message_type is None and audio_value is not None):
            if not isinstance(audio_value, str):
                raise ValueError("Audio messages must contain a Base64 string in 'audio'")
            try:
                pcm = base64.b64decode(audio_value, validate=True)
            except (binascii.Error, ValueError) as error:
                raise ValueError("audio is not valid Base64") from error

            metadata = dict(metadata)
            if "timestamp_ms" in envelope:
                metadata["timestamp_ms"] = envelope["timestamp_ms"]
            if "sequence" in envelope:
                metadata["sequence"] = envelope["sequence"]
            await self._forward_audio(pcm, metadata)
            return

        if message_type in (None, ""):
            raise ValueError("JSON messages need type='audio' or a perception type")
        await self._forward_perception(envelope)

    async def _forward_audio(
        self, pcm: bytes, metadata: dict[str, Any] | None = None
    ) -> None:
        frame_bytes = self._channels * self._bytes_per_sample
        if not pcm or len(pcm) % frame_bytes:
            raise ValueError("PCM payload must contain complete interleaved PCM16 samples")
        if self._ten_env is None:
            raise RuntimeError("TEN environment is not available")

        samples_per_channel = len(pcm) // frame_bytes
        if metadata and "timestamp_ms" in metadata:
            timestamp_ms = self._non_negative_int(metadata["timestamp_ms"], "timestamp_ms")
        else:
            timestamp_ms = self._samples_sent * 1000 // self._sample_rate

        audio_frame = AudioFrame.create("pcm_frame")
        audio_frame.set_timestamp(timestamp_ms)
        audio_frame.set_sample_rate(self._sample_rate)
        audio_frame.set_samples_per_channel(samples_per_channel)
        audio_frame.set_bytes_per_sample(self._bytes_per_sample)
        audio_frame.set_number_of_channels(self._channels)
        audio_frame.set_data_fmt(AudioFrameDataFmt.INTERLEAVE)
        audio_frame.alloc_buf(len(pcm))
        buffer = audio_frame.lock_buf()
        buffer[:] = pcm
        audio_frame.unlock_buf(buffer)

        error = await self._ten_env.send_audio_frame(audio_frame)
        if error is not None:
            raise RuntimeError(error.error_message())
        self._samples_sent += samples_per_channel

        if metadata:
            metadata_data = Data.create("pcm_frame")
            error = metadata_data.set_property_from_json(
                None, json.dumps({"metadata": metadata}, allow_nan=False)
            )
            if error is not None:
                raise RuntimeError(error.error_message())
            error = await self._ten_env.send_data(metadata_data)
            if error is not None:
                raise RuntimeError(error.error_message())

        print(
            f"[websocket_server] Received audio chunk: {len(pcm)} bytes, "
            f"{samples_per_channel} samples/channel at {self._sample_rate} Hz, "
            f"{self._channels} channel(s), timestamp={timestamp_ms} ms",
            flush=True,
        )

    async def _forward_perception(self, envelope: dict[str, Any]) -> None:
        if self._ten_env is None:
            raise RuntimeError("TEN environment is not available")

        message_type = envelope.get("type")
        if not isinstance(message_type, str) or not message_type.strip():
            raise ValueError("Perception messages need a non-empty type")
        if message_type in ("audio", "error"):
            raise ValueError(f"Unsupported perception message type: {message_type}")

        payload = envelope.get("payload", envelope.get("data"))
        if payload is None:
            payload = {
                key: value
                for key, value in envelope.items()
                if key not in ("v", "type", "timestamp_ms", "sequence", "metadata")
            }
        if not isinstance(payload, dict):
            raise ValueError("Perception payload must be a JSON object")

        timestamp_ms = envelope.get("timestamp_ms", time.monotonic_ns() // 1_000_000)
        timestamp_ms = self._non_negative_int(timestamp_ms, "timestamp_ms")
        sequence = self._non_negative_int(envelope.get("sequence", 0), "sequence")
        properties = {
            "message_type": message_type,
            "timestamp_ms": timestamp_ms,
            "sequence": sequence,
            "payload_json": json.dumps(payload, allow_nan=False, separators=(",", ":")),
        }

        received_message = {
            "type": message_type,
            "timestamp_ms": timestamp_ms,
            "sequence": sequence,
            "payload": payload,
        }
        print(
            "[websocket_server] Received Unity JSON: "
            + json.dumps(received_message, allow_nan=False, separators=(",", ":")),
            flush=True,
        )

        data = Data.create(PERCEPTION_OUTPUT)
        error = data.set_property_from_json(None, json.dumps(properties))
        if error is not None:
            raise RuntimeError(error.error_message())
        error = await self._ten_env.send_data(data)
        if error is not None:
            raise RuntimeError(error.error_message())

        self._ten_env.log(
            LogLevel.DEBUG,
            f"Forwarded Unity JSON type={message_type}, seq={sequence}, "
            f"timestamp={timestamp_ms} ms",
        )

    @staticmethod
    def _non_negative_int(value: Any, field: str) -> int:
        if type(value) is not int or value < 0 or value > 2**63 - 1:
            raise ValueError(f"{field} must be a non-negative int64")
        return value
