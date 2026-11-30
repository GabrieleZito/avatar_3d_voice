#
# This file is part of TEN Framework, an open source project.
# Licensed under the Apache License, Version 2.0, with certain conditions.
# See the LICENSE file in the root directory for more information.
#
import asyncio
import json
import math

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

    async def on_init(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.INFO, "Prosody analyzer initialized")

    async def on_start(self, ten_env: AsyncTenEnv) -> None:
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

        self._smile = opensmile.Smile(
            feature_set=opensmile.FeatureSet.eGeMAPSv02,
            feature_level=opensmile.FeatureLevel.Functionals,
        )
        ten_env.log(
            LogLevel.INFO,
            "openSMILE eGeMAPSv02 started "
            f"(window={self._window_seconds}s, hop={self._hop_seconds}s)",
        )

    async def on_stop(self, ten_env: AsyncTenEnv) -> None:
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
                    features_frame = await asyncio.to_thread(
                        self._smile.process_signal, signal, sample_rate
                    )
                    if features_frame.empty:
                        continue
                    features = {
                        name: (
                            float(value)
                            if math.isfinite(float(value))
                            else None
                        )
                        for name, value in features_frame.iloc[0].items()
                    }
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
        ten_env.log(LogLevel.DEBUG, f"Ignoring data message: {data.get_name()}")

    async def on_video_frame(
        self, ten_env: AsyncTenEnv, video_frame: VideoFrame
    ) -> None:
        ten_env.log(LogLevel.DEBUG, f"Ignoring video frame: {video_frame.get_name()}")
