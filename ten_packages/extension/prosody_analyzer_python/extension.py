#
# This file is part of TEN Framework, an open source project.
# Licensed under the Apache License, Version 2.0, with certain conditions.
# See the LICENSE file in the root directory for more information.
#
import asyncio
import io
import json
import wave
from pathlib import Path

import numpy as np
import opensmile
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
from .prosody_features import create_smile, extract_features


class ProsodyAnalyzerExtension(AsyncExtension):
    """Extract eGeMAPSv02 prosodic/acoustic functionals from TEN audio frames.

    Input audio is expected to be signed 16-bit PCM. Interleaved multi-channel
    audio is downmixed to mono before feature extraction.
    """

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self._window_seconds = 2.0
        self._hop_seconds = 1.0
        self._smile: opensmile.Smile | None = None
        self._audio_lock = asyncio.Lock()
        self._sample_rate: int | None = None
        self._samples_seen = 0
        self._audio_buffer = np.empty(0, dtype=np.float32)
        self._unsupported_format_logged = False
        self._role = "analyzer"
        self._results: asyncio.Queue[dict] = asyncio.Queue()
        self._upload_lock = asyncio.Lock()
        self._http_server: asyncio.AbstractServer | None = None
        self._ten_env: AsyncTenEnv | None = None

    async def on_init(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.INFO, "Prosody analyzer initialized")

    async def on_start(self, ten_env: AsyncTenEnv) -> None:
        self._ten_env = ten_env
        role, error = await ten_env.get_property_string("role")
        if error is None and role:
            self._role = role

        window_seconds, error = await ten_env.get_property_float("window_seconds")
        if error is None and window_seconds > 0:
            self._window_seconds = window_seconds

        hop_seconds, error = await ten_env.get_property_float("hop_seconds")
        if error is None and 0 < hop_seconds <= self._window_seconds:
            self._hop_seconds = hop_seconds
        elif error is None:
            ten_env.log(
                LogLevel.WARN,
                "hop_seconds must be greater than 0 and no larger than "
                "window_seconds; using 1.0 second",
            )

        if self._role == "file_source":
            port, error = await ten_env.get_property_int("port")
            if error is not None or not 1 <= port <= 65535:
                port = 8000
            self._http_server = await asyncio.start_server(
                self._handle_http, "127.0.0.1", port
            )
            ten_env.log(
                LogLevel.INFO,
                f"Prosody test client listening at http://127.0.0.1:{port}",
            )
            return

        self._smile = create_smile()
        ten_env.log(
            LogLevel.INFO,
            "openSMILE eGeMAPSv02 started "
            f"(window={self._window_seconds}s, hop={self._hop_seconds}s)",
        )

    async def on_stop(self, ten_env: AsyncTenEnv) -> None:
        if self._http_server is not None:
            self._http_server.close()
            await self._http_server.wait_closed()
            self._http_server = None
        async with self._audio_lock:
            self._audio_buffer = np.empty(0, dtype=np.float32)
            self._sample_rate = None
            self._samples_seen = 0
        self._smile = None
        ten_env.log(LogLevel.INFO, "Prosody analyzer stopped")

    async def on_deinit(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.DEBUG, "Prosody analyzer deinitialized")

    async def on_cmd(self, ten_env: AsyncTenEnv, cmd: Cmd) -> None:
        cmd_result = CmdResult.create(StatusCode.OK, cmd)
        await ten_env.return_result(cmd_result)

    async def on_audio_frame(
        self, ten_env: AsyncTenEnv, audio_frame: AudioFrame
    ) -> None:
        if self._role != "analyzer":
            return
        if self._smile is None:
            ten_env.log(LogLevel.ERROR, "Audio received before openSMILE started")
            return

        sample_rate = audio_frame.get_sample_rate()
        if sample_rate <= 0:
            ten_env.log(LogLevel.WARN, "Ignoring audio frame with invalid sample rate")
            return

        mono = self._decode_pcm16_mono(audio_frame, ten_env)
        if mono is None or mono.size == 0:
            return

        async with self._audio_lock:
            if self._sample_rate != sample_rate:
                if self._sample_rate is not None:
                    ten_env.log(
                        LogLevel.WARN,
                        "Audio sample rate changed; resetting the analysis window",
                    )
                self._sample_rate = sample_rate
                self._samples_seen = 0
                self._audio_buffer = np.empty(0, dtype=np.float32)

            self._audio_buffer = np.concatenate((self._audio_buffer, mono))
            self._samples_seen += mono.size
            window_size = max(1, round(self._window_seconds * sample_rate))
            hop_size = max(1, round(self._hop_seconds * sample_rate))

            while self._audio_buffer.size >= window_size:
                window_start_sample = self._samples_seen - self._audio_buffer.size
                signal = self._audio_buffer[:window_size].copy().reshape(-1, 1)
                self._audio_buffer = self._audio_buffer[hop_size:].copy()

                try:
                    features = await asyncio.to_thread(
                        extract_features, self._smile, signal, sample_rate
                    )
                    if not features:
                        continue
                    window_start_ms = round(
                        window_start_sample * 1000 / sample_rate
                    )
                    payload = {
                        "feature_set": "eGeMAPSv02",
                        "sample_rate": sample_rate,
                        "window_start_ms": window_start_ms,
                        "window_end_ms": round(
                            window_start_ms + self._window_seconds * 1000
                        ),
                        "features_json": json.dumps(
                            features, allow_nan=False, separators=(",", ":")
                        ),
                    }
                    data = Data.create("prosody_features")
                    error = data.set_property_from_json(None, json.dumps(payload))
                    if error is not None:
                        ten_env.log(
                            LogLevel.ERROR,
                            f"Failed to create prosody result: {error.error_message()}",
                        )
                        continue

                    error = await ten_env.send_data(data)
                    if error is not None:
                        ten_env.log(
                            LogLevel.ERROR,
                            f"Failed to send prosody result: {error.error_message()}",
                        )
                except Exception as error:
                    ten_env.log(
                        LogLevel.ERROR,
                        f"openSMILE analysis failed: {error}",
                    )

    def _decode_pcm16_mono(
        self, audio_frame: AudioFrame, ten_env: AsyncTenEnv
    ) -> np.ndarray | None:
        if audio_frame.get_bytes_per_sample() != 2:
            self._log_unsupported_format(ten_env)
            return None

        channels = audio_frame.get_number_of_channels()
        if channels <= 0:
            ten_env.log(LogLevel.WARN, "Ignoring audio frame with invalid channel count")
            return None

        samples = np.frombuffer(audio_frame.get_buf(), dtype="<i2")
        data_format = audio_frame.get_data_fmt()
        if data_format == AudioFrameDataFmt.INTERLEAVE:
            if samples.size % channels != 0:
                ten_env.log(
                    LogLevel.WARN,
                    "Ignoring malformed interleaved audio frame",
                )
                return None
            samples = samples.reshape(-1, channels)
        elif data_format == AudioFrameDataFmt.NON_INTERLEAVE:
            if samples.size % channels != 0:
                ten_env.log(
                    LogLevel.WARN,
                    "Ignoring malformed non-interleaved audio frame",
                )
                return None
            samples = samples.reshape(channels, -1).T
        else:
            ten_env.log(LogLevel.WARN, "Ignoring audio frame with unknown data format")
            return None

        mono = samples.astype(np.float32).mean(axis=1) / 32768.0
        return mono

    def _log_unsupported_format(self, ten_env: AsyncTenEnv) -> None:
        if not self._unsupported_format_logged:
            ten_env.log(
                LogLevel.ERROR,
                "Only signed 16-bit PCM audio is supported; "
                "convert the input before routing it to this extension",
            )
            self._unsupported_format_logged = True

    async def on_data(self, ten_env: AsyncTenEnv, data: Data) -> None:
        if self._role == "file_source" and data.get_name() == "prosody_features":
            raw, error = data.get_property_to_json(None)
            if error is None:
                try:
                    payload = json.loads(raw)
                    payload["features"] = json.loads(payload.pop("features_json"))
                    self._results.put_nowait(payload)
                except (ValueError, TypeError, KeyError) as parse_error:
                    ten_env.log(LogLevel.ERROR, f"Invalid prosody result: {parse_error}")
            return
        ten_env.log(LogLevel.DEBUG, f"Ignoring data message: {data.get_name()}")

    async def _handle_http(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        status = 200
        content_type = "application/json; charset=utf-8"
        try:
            request = (await asyncio.wait_for(reader.readline(), timeout=10)).decode("ascii").strip()
            method, path, _ = request.split(" ", 2)
            headers: dict[str, str] = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=10)
                if line in (b"\r\n", b"\n", b""):
                    break
                key, value = line.decode("latin-1").split(":", 1)
                headers[key.strip().lower()] = value.strip()

            if method == "GET" and path in ("/", "/index.html"):
                body = (Path(__file__).parent / "web" / "index.html").read_bytes()
                content_type = "text/html; charset=utf-8"
            elif method == "POST" and path == "/api/analyze":
                length = int(headers.get("content-length", "0"))
                if length <= 0 or length > 50 * 1024 * 1024:
                    raise ValueError("Il file deve avere una dimensione massima di 50 MB.")
                wav_bytes = await asyncio.wait_for(reader.readexactly(length), timeout=30)
                result = await self._analyze_wav(wav_bytes)
                body = json.dumps(result, allow_nan=False).encode()
            else:
                status = 404
                body = b'{"error":"Pagina non trovata."}'
        except (ValueError, wave.Error, asyncio.IncompleteReadError) as error:
            status = 400
            body = json.dumps({"error": str(error)}, ensure_ascii=False).encode()
        except Exception as error:
            status = 500
            body = json.dumps({"error": f"Analisi non riuscita: {error}"}, ensure_ascii=False).encode()

        reason = {200: "OK", 400: "Bad Request", 404: "Not Found", 500: "Internal Server Error"}.get(status, "Error")
        writer.write(
            f"HTTP/1.1 {status} {reason}\r\nContent-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
        )
        try:
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async def _analyze_wav(self, wav_bytes: bytes) -> dict:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
            if wav.getcomptype() != "NONE" or wav.getsampwidth() != 2:
                raise ValueError("Carica un WAV PCM non compresso a 16 bit.")
            channels = wav.getnchannels()
            sample_rate = wav.getframerate()
            if channels < 1 or sample_rate < 1:
                raise ValueError("Il WAV ha metadati audio non validi.")
            pcm = wav.readframes(wav.getnframes())
        if len(pcm) % (channels * 2):
            raise ValueError("Il WAV contiene un frame audio incompleto.")
        sample_count = len(pcm) // (channels * 2)
        window_size = round(self._window_seconds * sample_rate)
        hop_size = round(self._hop_seconds * sample_rate)
        if sample_count < window_size:
            raise ValueError(f"L'audio deve durare almeno {self._window_seconds:g} secondi.")

        expected = 1 + (sample_count - window_size) // hop_size
        async with self._upload_lock:
            while not self._results.empty():
                self._results.get_nowait()
            chunk_samples = max(1, sample_rate // 10)
            bytes_per_chunk = chunk_samples * channels * 2
            for offset in range(0, len(pcm), bytes_per_chunk):
                chunk = pcm[offset : offset + bytes_per_chunk]
                samples = len(chunk) // (channels * 2)
                frame = AudioFrame.create("audio_frame")
                frame.set_sample_rate(sample_rate)
                frame.set_samples_per_channel(samples)
                frame.set_bytes_per_sample(2)
                frame.set_number_of_channels(channels)
                frame.set_data_fmt(AudioFrameDataFmt.INTERLEAVE)
                frame.alloc_buf(len(chunk))
                buf = frame.lock_buf()
                buf[:] = chunk
                frame.unlock_buf(buf)
                if self._ten_env is None:
                    raise RuntimeError("TEN environment is not available")
                error = await self._ten_env.send_audio_frame(frame)
                if error is not None:
                    raise RuntimeError(error.error_message())

            windows = []
            for _ in range(expected):
                result = await asyncio.wait_for(self._results.get(), timeout=120)
                windows.append({
                    "start_seconds": round(result["window_start_ms"] / 1000, 3),
                    "end_seconds": round(result["window_end_ms"] / 1000, 3),
                    "features": result["features"],
                })
        return {
            "feature_set": "eGeMAPSv02",
            "sample_rate": sample_rate,
            "window_seconds": self._window_seconds,
            "hop_seconds": self._hop_seconds,
            "windows": windows,
        }

    async def on_video_frame(
        self, ten_env: AsyncTenEnv, video_frame: VideoFrame
    ) -> None:
        ten_env.log(LogLevel.DEBUG, f"Ignoring video frame: {video_frame.get_name()}")
