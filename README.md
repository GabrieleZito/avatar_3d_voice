## Guida rapida

Riferirsi a [TEN Manager](https://theten.ai/docs/ten_framework/getting-started/quick-start) per installare i requisiti, dipendentemente dal sistema operativo

Per inizializzare l'app

```bash
tman install
```

Per avviare l'app e il server WebSocket:

```bash
tman run start
```

`bin/start` individua automaticamente la libreria condivisa (`libpython`) dell'interprete `python3` attivo. Se vuoi indicarne una specifica, puoi continuare a impostare `TEN_PYTHON_LIB_PATH` prima dell'avvio.

Per Deepgram, crea un file `.env` nella cartella principale del progetto:

```bash
DEEPGRAM_API_KEY='la_tua_chiave'
```

`bin/start` carica questo file automaticamente; `.env` è escluso da Git.

## Ingresso da Unity

Il grafo avvia `websocket_server` su `ws://127.0.0.1:8765` e inoltra l'audio ricevuto al prosody analyzer come TEN `AudioFrame` sulla porta `pcm_frame`. Il server accetta audio PCM signed 16-bit little-endian, 16 kHz mono, sia in un messaggio WebSocket binario (byte PCM grezzi) sia in JSON con il PCM codificato in Base64:

```json
{"v":1,"type":"audio","audio":"<base64 PCM S16LE>","timestamp_ms":1200,"sequence":7}
```

Il JSON è solo l'involucro del messaggio: in tutti gli esempi il contenuto di `audio` è Base64 dei byte PCM S16LE, 16 kHz, mono. Sono accettate queste due forme:

```json
{"type":"audio","data":{"audio":"<base64 PCM S16LE>"},"timestamp_ms":1200,"sequence":7}
```

```json
{"type":"audio","audio":"<base64 chunk PCM S16LE>","metadata":{"source":"microphone"},"timestamp_ms":1250,"sequence":8}
```

Questi esempi sono messaggi **testuali JSON**, quindi usano Base64. In alternativa puoi inviare un messaggio WebSocket **binario** contenente direttamente i byte PCM, senza JSON e senza Base64. In C# l'idea è inviare il `byte[]` del chunk con il metodo binario della libreria WebSocket usata:

```csharp
byte[] pcmChunk = ConvertFloatSamplesToPcm16LittleEndian(samples);
await websocket.SendAsync(pcmChunk); // frame binario; l'API precisa dipende dalla libreria
```

Un secondo di audio mono a 16 kHz in PCM16 occupa 32.000 byte.

Invia un messaggio per ogni chunk audio; `sequence` può aumentare a ogni chunk e `timestamp_ms` indica il tempo dall'inizio della registrazione. `metadata` è facoltativo e non cambia la decodifica. Formati diversi, come WAV, MP3 o PCM float32, vanno convertiti in PCM S16LE mono a 16 kHz prima dell'invio.

La repository Unity cattura il microfono, converte l'audio in mono a 16 kHz e usa campioni `float`; prima dell'invio vanno convertiti in PCM16 little-endian. Codificali in Base64 se li inserisci in JSON, oppure invia direttamente i byte se usi un frame binario. Inviare ogni porzione una sola volta: `AudioCapture` espone anche un buffer mobile di un secondo, che non va reinviato a ogni frame di Unity.

I messaggi JSON di percezione (per esempio `lrasd`, `engagement` o `head_pose`) vengono inoltrati intatti come JSON serializzato sulla porta dati TEN `unity_perception`; il loro `payload` può contenere la struttura definita dal mittente:

```json
{"v":1,"type":"head_pose","timestamp_ms":1234,"sequence":8,"payload":{"track_id":3,"pitch":1.2,"yaw":-4.5,"roll":0.3}}
```

Il prosody analyzer riceve soltanto l'audio. La porta `unity_perception` è disponibile per collegare in seguito un modulo dedicato ai segnali non audio.

## Event manager

`perception_event_manager_python` raccoglie i JSON Unity (`head_pose`, `lrasd`, `engagement`), le trascrizioni Deepgram e le feature di prosodia. Li normalizza in messaggi `conversation_event` con `event_id`, `event_type`, `timestamp_ms`, `source`, `sequence` e `data_json`. L'uscita è pronta per il Dialogue Manager; finché non viene collegato, TEN può segnalare che `conversation_event` non ha una destinazione.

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
- `deepgram_asr_python` - trascrive l'audio
- `perception_event_manager_python` - normalizza gli eventi percettivi
