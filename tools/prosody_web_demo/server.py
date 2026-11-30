#!/usr/bin/env python3
"""Local WAV upload demo for the shared openSMILE prosody extractor."""

from __future__ import annotations

import io
import json
import sys
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np

DEMO_ROOT = Path(__file__).resolve().parent
REPOSITORY_ROOT = DEMO_ROOT.parents[1]
EXTENSION_ROOT = (
    REPOSITORY_ROOT / "ten_packages" / "extension" / "prosody_analyzer_python"
)
sys.path.insert(0, str(EXTENSION_ROOT))

from prosody_features import create_smile, extract_features
WINDOW_SECONDS = 2.0
HOP_SECONDS = 1.0
MAX_UPLOAD_BYTES = 50 * 1024 * 1024


class ProsodyDemoHandler(BaseHTTPRequestHandler):
    server_version = "ProsodyDemo/1.0"

    def do_GET(self) -> None:
        if self.path not in ("/", "/index.html"):
            self.send_error(404)
            return

        page = (DEMO_ROOT / "index.html").read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)

    def do_POST(self) -> None:
        if self.path != "/api/analyze":
            self.send_error(404)
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
            if content_length <= 0 or content_length > MAX_UPLOAD_BYTES:
                self._send_json(
                    {"error": "Il file deve avere una dimensione massima di 50 MB."},
                    status=413,
                )
                return

            wav_bytes = self.rfile.read(content_length)
            sample_rate, signal = self._decode_wav(wav_bytes)
            response = self._analyze(signal, sample_rate)
            self._send_json(response)
        except (ValueError, wave.Error) as error:
            self._send_json({"error": str(error)}, status=400)
        except Exception as error:  # Keep the local demo's HTTP response useful.
            self._send_json({"error": f"Analisi non riuscita: {error}"}, status=500)

    @staticmethod
    def _decode_wav(wav_bytes: bytes) -> tuple[int, np.ndarray]:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
            if wav.getcomptype() != "NONE":
                raise ValueError("Carica un WAV PCM non compresso.")
            if wav.getsampwidth() != 2:
                raise ValueError("Il WAV deve usare PCM signed a 16 bit.")

            channels = wav.getnchannels()
            sample_rate = wav.getframerate()
            if channels < 1 or sample_rate < 1:
                raise ValueError("Il WAV ha metadati audio non validi.")

            pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")

        if pcm.size % channels:
            raise ValueError("Il WAV contiene un frame audio incompleto.")
        if channels > 1:
            pcm = pcm.reshape(-1, channels).astype(np.float32).mean(axis=1)
        signal = pcm.astype(np.float32).reshape(-1, 1) / 32768.0
        if signal.size == 0:
            raise ValueError("Il file WAV è vuoto.")
        return sample_rate, signal

    @staticmethod
    def _analyze(signal: np.ndarray, sample_rate: int) -> dict[str, Any]:
        window_size = round(WINDOW_SECONDS * sample_rate)
        hop_size = round(HOP_SECONDS * sample_rate)
        if signal.shape[0] < window_size:
            raise ValueError(
                f"L'audio deve durare almeno {WINDOW_SECONDS:g} secondi."
            )

        smile = create_smile()
        windows = []
        for start in range(0, signal.shape[0] - window_size + 1, hop_size):
            end = start + window_size
            features = extract_features(smile, signal[start:end], sample_rate)
            windows.append(
                {
                    "start_seconds": round(start / sample_rate, 3),
                    "end_seconds": round(end / sample_rate, 3),
                    "features": features,
                }
            )

        return {
            "feature_set": "eGeMAPSv02",
            "sample_rate": sample_rate,
            "window_seconds": WINDOW_SECONDS,
            "hop_seconds": HOP_SECONDS,
            "windows": windows,
        }

    def _send_json(self, value: dict[str, Any], status: int = 200) -> None:
        payload = json.dumps(value, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[prosody-demo] {fmt % args}")


if __name__ == "__main__":
    address = ("127.0.0.1", 8000)
    server = ThreadingHTTPServer(address, ProsodyDemoHandler)
    print(f"Prosody Analyzer demo: http://{address[0]}:{address[1]}")
    print("Only local connections are accepted. Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
