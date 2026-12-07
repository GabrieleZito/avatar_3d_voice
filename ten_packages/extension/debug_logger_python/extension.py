# Log TEN data messages and audio-frame metadata for inspecting graph outputs.
from ten_runtime import (
    AsyncExtension,
    AsyncTenEnv,
    AudioFrame,
    Cmd,
    CmdResult,
    Data,
    LogLevel,
    StatusCode,
    VideoFrame,
)


class DebugLoggerExtension(AsyncExtension):
    """Print connected module outputs to the application terminal."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self._source_label = name
        self._max_payload_chars = 4000

    async def on_init(self, ten_env: AsyncTenEnv) -> None:
        # Configure a label so each logger node identifies the module being tested.
        label, error = await ten_env.get_property_string("source_label")
        if error is None and label:
            self._source_label = label

        # Cap long payloads to keep terminal logs readable.
        max_chars, error = await ten_env.get_property_int("max_payload_chars")
        if error is None and max_chars > 0:
            self._max_payload_chars = max_chars

        ten_env.log(LogLevel.INFO, f"Debug logger ready (label={self._source_label})")

    async def on_start(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.INFO, "Debug logger started")

    async def on_stop(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.INFO, "Debug logger stopped")

    async def on_deinit(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.DEBUG, "Debug logger deinitialized")

    async def on_cmd(self, ten_env: AsyncTenEnv, cmd: Cmd) -> None:
        # Acknowledge lifecycle/control commands; this extension has no commands.
        await ten_env.return_result(CmdResult.create(StatusCode.OK, cmd))

    async def on_data(self, ten_env: AsyncTenEnv, data: Data) -> None:
        # Serialize the complete TEN data property object as compact JSON.
        payload_json, error = data.get_property_to_json(None)
        if error is not None:
            payload_json = f"<unable to serialize payload: {error}>"
        print(
            f"[{self._source_label}] DATA {data.get_name()}: "
            f"{self._truncate(payload_json)}",
            flush=True,
        )

    async def on_audio_frame(
        self, ten_env: AsyncTenEnv, audio_frame: AudioFrame
    ) -> None:
        # Report audio characteristics and size without dumping raw PCM samples.
        buffer = audio_frame.get_buf()
        print(
            f"[{self._source_label}] AUDIO {audio_frame.get_name()}: "
            f"sample_rate={audio_frame.get_sample_rate()}Hz, "
            f"channels={audio_frame.get_number_of_channels()}, "
            f"samples_per_channel={audio_frame.get_samples_per_channel()}, "
            f"bytes={len(buffer)}, timestamp={audio_frame.get_timestamp()}, "
            f"eof={audio_frame.is_eof()}",
            flush=True,
        )

    async def on_video_frame(
        self, ten_env: AsyncTenEnv, video_frame: VideoFrame
    ) -> None:
        # Include basic video metadata for future graph debugging use.
        print(
            f"[{self._source_label}] VIDEO {video_frame.get_name()}: "
            f"width={video_frame.get_width()}, height={video_frame.get_height()}, "
            f"bytes={len(video_frame.get_buf())}, "
            f"timestamp={video_frame.get_timestamp()}",
            flush=True,
        )

    def _truncate(self, value: str) -> str:
        # Keep arbitrary JSON valid-looking and indicate when it was shortened.
        if len(value) <= self._max_payload_chars:
            return value
        return value[: self._max_payload_chars] + "… <truncated>"
