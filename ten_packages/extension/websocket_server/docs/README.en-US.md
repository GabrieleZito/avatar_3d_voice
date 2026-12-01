# Unity WebSocket Server

This TEN extension starts a WebSocket server and forwards audio and perception
messages from a Unity client into the TEN graph.

## Connection

By default the server listens on `ws://127.0.0.1:8765`. Configure `host` and
`port` in `property.json` to change the listening address.

Only one client can be connected at a time. The server accepts messages in
either of these forms:

### Audio

Audio is forwarded as a TEN `AudioFrame` named `pcm_frame`. The configured
format is signed 16-bit little-endian PCM, 16 kHz, mono. Unity's microphone
capture code supplies 16 kHz mono floating-point samples; convert each sample
to signed PCM16 and then Base64-encode the bytes before sending JSON:

```json
{"v":1,"type":"audio","audio":"<base64 PCM S16LE>","timestamp_ms":1200,"sequence":7}
```

The `audio` field may also be nested under `data`. A binary WebSocket message
containing raw PCM16 bytes is accepted as an alternative to Base64 JSON.
Each audio message should contain complete samples (and complete channel
frames). `timestamp_ms` and `sequence` are optional; the server tracks time
from the sample count when no timestamp is supplied.

### Perception JSON

Any other message type is forwarded on the TEN data output `unity_perception`.
The original payload is preserved as compact JSON in `payload_json`:

```json
{"v":1,"type":"head_pose","timestamp_ms":1234,"sequence":8,"payload":{"track_id":3,"pitch":1.2,"yaw":-4.5,"roll":0.3}}
```

For example, `type` can be `lrasd`, `engagement`, or `head_pose`. The extension
does not interpret those module-specific payloads. If `timestamp_ms` is
omitted, the server supplies a monotonic timestamp; `sequence` defaults to 0.

## TEN graph outputs

- Audio frames: `pcm_frame`
- JSON perception data: `unity_perception`
- Optional audio metadata: data output `pcm_frame`, with a `metadata` object

Connect `pcm_frame` to the prosody analyzer's audio input. Connect
`unity_perception` to a separate data-processing extension when one is added.

## Configuration

See `property.json` for defaults:

- `host`: `127.0.0.1`
- `port`: `8765`
- `sample_rate`: `16000`
- `channels`: `1`
- `bytes_per_sample`: `2` (PCM16)
