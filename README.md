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

`perception_event_manager_python` raccoglie i JSON Unity (`head_pose`, `lrasd`, `engagement`), le trascrizioni Deepgram e le feature di prosodia. Li normalizza in messaggi `conversation_event` con `event_id`, `event_type`, `timestamp_ms`, `source`, `sequence` e `data_json`, collegati al Dialogue Manager.

`dialogue_manager_python` riceve quegli eventi, conserva gli ultimi 100 in memoria e pubblica `dialogue_state` con lo stato corrente e la cronologia serializzati. Lo stato si azzera quando l'estensione si riavvia; il modulo non usa ancora un LLM né una memoria persistente.

## Memory manager

`memory_manager_python` è separato dal Dialogue Manager. Riceve i `memory_candidate` prodotti dall'LLM Interpreter, scarta quelli sotto le soglie di affidabilità/utilità, deduplica i fatti uguali e conserva come conflitti i valori discordanti. Un candidate con `replace_memory_id` aggiorna esplicitamente un fatto precedente. SQLite mantiene fatti strutturati e provenienza; Hindsight aggiunge retain, recall e reflect in un bank per partecipante. `memory_delete` rimuove un fatto e le relative evidenze e inoltra la cancellazione a Hindsight. La ricerca è sempre limitata al `participant_id`.

Le soglie iniziali sono `minimum_confidence=0.6` e `minimum_utility=0.5`. Il nodo è predisposto, ma gli ingressi vanno collegati all'LLM Interpreter e ai moduli che richiederanno il recupero. Per usare Hindsight, avvia il suo servizio separatamente e imposta `HINDSIGHT_BASE_URL`; il servizio richiede anche un provider LLM configurato.

Per abilitare Hindsight, configura `HINDSIGHT_BASE_URL` e, se necessario, `HINDSIGHT_API_KEY` nell'ambiente dell'app. Il servizio Hindsight deve essere avviato separatamente e configurato con un provider LLM. Senza il servizio, il registro SQLite resta disponibile.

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
- `dialogue_manager_python` - mantiene stato e cronologia conversazionale
- `memory_manager_python` - conserva e recupera memorie strutturate e semantiche
