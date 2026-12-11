#!/usr/bin/env python3
"""Send a 16 kHz, mono, PCM16 WAV to the app's local WebSocket server."""

import argparse
import asyncio
import wave
from pathlib import Path

import websockets


SAMPLE_RATE = 16_000
SAMPLES_PER_CHUNK = 320  # 20 ms at 16 kHz.
BYTES_PER_SAMPLE = 2  # Signed 16-bit PCM.
TRAILING_SILENCE_CHUNKS = 25  # 500 ms to help ASR finalize the last phrase.


async def send_wav(wav_path: Path, url: str) -> None:
    # Read WAV metadata and reject formats that the TEN audio input cannot accept.
    with wave.open(str(wav_path), "rb") as wav_file:
        channels = wav_file.getnchannels()
        sample_width = wav_file.getsampwidth()
        sample_rate = wav_file.getframerate()

        if (channels, sample_width, sample_rate) != (1, BYTES_PER_SAMPLE, SAMPLE_RATE):
            raise ValueError(
                "WAV must be mono, 16-bit PCM, 16000 Hz; "
                f"got channels={channels}, sample_width={sample_width}, "
                f"sample_rate={sample_rate}"
            )

        print(f"Connecting to {url}; streaming {wav_path} in real time")
        async with websockets.connect(url) as websocket:
            while True:
                # Each binary WebSocket frame carries raw PCM bytes, without a WAV header.
                pcm_chunk = wav_file.readframes(SAMPLES_PER_CHUNK)
                if not pcm_chunk:
                    break
                await websocket.send(pcm_chunk)
                await asyncio.sleep(0.02)

            # Trailing silence gives Deepgram time to detect the end of the utterance.
            silence = bytes(SAMPLES_PER_CHUNK * BYTES_PER_SAMPLE)
            for _ in range(TRAILING_SILENCE_CHUNKS):
                await websocket.send(silence)
                await asyncio.sleep(0.02)

            print("Audio sent; waiting briefly for final ASR results")
            await asyncio.sleep(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path, help="16 kHz mono PCM16 WAV file")
    parser.add_argument("--url", default="ws://127.0.0.1:8765")
    args = parser.parse_args()

    if not args.wav.is_file():
        parser.error(f"file not found: {args.wav}")
    asyncio.run(send_wav(args.wav, args.url))


if __name__ == "__main__":
    main()
