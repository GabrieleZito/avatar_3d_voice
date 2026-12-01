## Guida rapida

Riferirsi a [TEN Manager](https://theten.ai/docs/ten_framework/getting-started/quick-start) per installare i requisiti, dipendentemente dal sistema operativo

Per inizializzare l'app

```bash
tman install
```

## Ingresso da Unity

Il grafo avvia `websocket_server` su `ws://127.0.0.1:8765` e inoltra l'audio ricevuto al prosody analyzer come TEN `AudioFrame` sulla porta `pcm_frame`. Il server accetta audio PCM signed 16-bit little-endian, 16 kHz mono, sia in un messaggio WebSocket binario (byte PCM grezzi) sia in JSON con il PCM codificato in Base64:

```json
{"v":1,"type":"audio","audio":"<base64 PCM S16LE>","timestamp_ms":1200,"sequence":7}
```

La repository Unity cattura il microfono, converte l'audio in mono a 16 kHz e usa campioni `float`; prima dell'invio vanno convertiti in PCM16 little-endian e codificati in Base64. Inviare ogni porzione una sola volta: `AudioCapture` espone anche un buffer mobile di un secondo, che non va reinviato a ogni frame di Unity.

I messaggi JSON di percezione (per esempio `lrasd`, `engagement` o `head_pose`) vengono inoltrati intatti come JSON serializzato sulla porta dati TEN `unity_perception`; il loro `payload` può contenere la struttura definita dal mittente:

```json
{"v":1,"type":"head_pose","timestamp_ms":1234,"sequence":8,"payload":{"track_id":3,"pitch":1.2,"yaw":-4.5,"roll":0.3}}
```

Il prosody analyzer riceve soltanto l'audio. La porta `unity_perception` è disponibile per collegare in seguito un modulo dedicato ai segnali non audio.

Per avviare l'interfaccia grafica

```bash
tman designer
```

Per creare un'estensione

```bash
tman create extension nome_estensione --template nome_template --template-data class_name_prefix=NomeClasse

per esempio:

tman create extension prosody_analyzer_python --template default_async_extension_python --template-data class_name_prefix=ProsodyAnalyzer

```

Andare nel manifest.json delle singole estensioni per vedere quali sono i dati che accetta in input e quali sono gli output

Estensioni installate:

- `websocket_server` - server WebSocket locale per audio Unity e messaggi JSON
- `prosody_analyzer_python` - analizza l'audio con openSMILE
