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

### Provare con un file WAV senza Unity

1. Configura `DEEPGRAM_API_KEY` nel file `.env` come descritto sopra e avvia l'app:

   ```bash
   tman run start
   ```

2. Il file deve essere PCM16, mono e a 16 kHz. Se ha un formato diverso, converti una copia con FFmpeg:

   ```bash
   ffmpeg -i input.wav -ac 1 -ar 16000 -c:a pcm_s16le audio_test.wav
   ```

3. Da un secondo terminale, nella cartella principale del progetto, invia il file:

   ```bash
   python3 scripts/send_wav.py audio_test.wav
   ```

   Lo script invia frame WebSocket binari da 20 ms a `ws://127.0.0.1:8765` e aggiunge mezzo secondo di silenzio per favorire la chiusura dell'ultimo segmento ASR. Il server accetta un client alla volta: disconnetti Unity o il client WebSocket di VS Code prima di avviare lo script. Se il client gira su un altro computer, passa con `--url` l'indirizzo del server raggiungibile dal client (per esempio quello esposto da un tunnel SSH).

4. Nel terminale TEN controlla i log `[websocket_server] Received audio chunk`, `send_asr_result` di Deepgram (con testo, `start_ms` e `duration_ms`) e `prosody_features` del logger. Per verificare trascrizione e prosodia non serve Ollama; serve invece per provare l'interpretazione e la generazione della risposta.

I messaggi JSON di percezione (per esempio `lrasd`, `engagement` o `head_pose`) vengono inoltrati intatti come JSON serializzato sulla porta dati TEN `unity_perception`; il loro `payload` può contenere la struttura definita dal mittente:

```json
{"v":1,"type":"head_pose","timestamp_ms":1234,"sequence":8,"payload":{"track_id":3,"pitch":1.2,"yaw":-4.5,"roll":0.3}}
```

Il prosody analyzer riceve soltanto l'audio. La porta `unity_perception` è disponibile per collegare in seguito un modulo dedicato ai segnali non audio.

## Provare le estensioni singolarmente

Il grafo predefinito include `debug_logger_python` come uscita del `prosody_analyzer`: il percorso di prova è WebSocket → prosody analyzer → logger. Invia audio da Unity e il terminale mostrerà `prosody_features` prodotto da openSMILE. Se colleghi il logger a una porta audio, stampa solo i metadati del frame, non i campioni PCM.

Per provare un'altra estensione, collega le uscite del WebSocket ai suoi ingressi compatibili e aggiungi il logger come destinazione della sua porta di uscita. Per esempio, la connessione di `prosody_features` al logger è:

```json
{
  "extension": "prosody_analyzer",
  "data": [
    {
      "name": "prosody_features",
      "dest": [
        { "extension": "perception_event_manager" },
        { "extension": "prosody_debug_logger" }
      ]
    }
  ]
}
```

Per un altro modulo crea un nodo logger con addon `debug_logger_python` e imposta `source_label` al nome dell'estensione osservata. Usa un logger distinto per ogni modulo da diagnosticare.

Il logger dichiara i nomi delle porte dati attualmente usate dalle estensioni di questo progetto nel proprio `manifest.json`. Se aggiungi una nuova porta dati a un'estensione, aggiungi lo stesso nome e il relativo schema alla sezione `api.data_in` del logger. Le porte audio sono separate da quelle dati: per collegare l'audio, aggiungi una destinazione nella sezione `audio_frame` e dichiara quella porta in `audio_frame_in`.

Il WebSocket fornisce frame audio `pcm_frame` e messaggi dati `unity_perception` (oltre ai metadati audio `pcm_frame`). Si può collegarlo direttamente solo a un'estensione che accetta una di queste porte e quel formato. Per provare, ad esempio, un modulo che richiede `conversation_event` o `memory_candidate`, serve un produttore o un adapter che costruisca quel messaggio. Il grafo TEN è statico: per passare a un'altra estensione da testare si modificano i collegamenti in `property.json`.

## Event manager

`perception_event_manager_python` raccoglie i JSON Unity (`head_pose`, `lrasd`, `engagement`), le trascrizioni Deepgram e le feature di prosodia. Li normalizza in messaggi `conversation_event`, elimina retry identici per 10 secondi e associa gli eventi correlati in una finestra di 250 ms con `correlation_id` e `related_event_ids`. I timestamp Unity sono correlati all'audio solo se il mittente fornisce un ID condiviso o `audio_timestamp_ms`.

`dialogue_manager_python` riceve gli eventi percettivi e l'evento `llm_interpretation`, conserva gli ultimi 100 e pubblica `dialogue_state` con partecipanti, speaker, segnali percettivi, trascrizione, intent, topic, destinatario probabile, disponibilità del turno e interazioni in sospeso. Lo stato dialogico si azzera quando l'estensione si riavvia.

`dialogue_policy_python` consuma questi snapshot e pubblica `dialogue_decision`. La prima versione è intenzionalmente prudente: considera le domande e le richieste pendenti, richiede sia un destinatario esplicitamente riconosciuto come avatar sia `turn_available: true`, e sceglie `answer_question`, `handle_request`, `ask_clarification`, `wait` o `listen`. Le decisioni sono stampate nel terminale tramite `dialogue_policy_debug_logger`. La policy seleziona l'azione ma non genera ancora la risposta, non avvia il TTS e non chiude l'interazione.

La disponibilità del turno deve arrivare come evento Unity; se manca, la policy emette `wait` con motivo `turn_availability_unknown`. Per esempio:

```json
{"v":1,"type":"turn_availability","timestamp_ms":2345,"sequence":9,"payload":{"turn_available":true}}
```

La domanda deve inoltre essere interpretata dall'LLM come rivolta all'avatar (`addressee: "avatar"`). Se il destinatario è incerto o è un altro partecipante, la policy seleziona `listen`.

## LLM Interpreter e State Integration

`llm_interpreter_python` aggrega i segmenti finali ASR, recupera il goal tree da `goal_manager_python` e le memorie pertinenti da `memory_manager_python`, poi invia il turno a Ollama (`POST /api/chat`, risposta JSON). La risposta strutturata contiene speech act, intent, entità, goal tree patch in formato MIRA, goal observations e memory candidates. Il modulo valida l'output, invia gli aggiornamenti ai rispettivi manager e pubblica un evento `llm_interpretation` nel Dialogue Manager. Per domande e richieste esplicitamente rivolte all'avatar invia anche `response_context` con goal, memorie e cronologia pertinenti.

`response_generator_python` abbina `response_context` e `dialogue_decision` per `source_event_id`. Se la policy approva un'azione che richiede di parlare, chiede a Ollama una risposta concisa e la pubblica come `response_text`, visibile nel logger. Usa le proprietà `OLLAMA_BASE_URL` e `OLLAMA_MODEL` condivise con l'interprete. Questo passaggio produce solo testo: nel grafo attuale non è ancora collegato un TTS né l'output audio per Unity.

Per usare questi moduli su Linux, installa Ollama e scarica il modello richiesto:

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull llama3.1
```

Il primo `pull` scarica il modello. Verifica che sia disponibile con `ollama list`. L'installer può avviare Ollama come servizio; se il server non è già attivo, avvialo in un terminale e lascialo in esecuzione:

```bash
ollama serve
```

Avvia quindi l'app TEN in un altro terminale. Le proprietà predefinite sono `OLLAMA_BASE_URL=http://127.0.0.1:11434` e `OLLAMA_MODEL=llama3.1`; puoi cambiarle nell'ambiente dell'app. L'API di chat usa il campo `format: "json"` ([documentazione Ollama](https://docs.ollama.com/api/chat)). Se Ollama non è raggiungibile, il modulo registra l'errore e non invia interpretazioni, goal observations o memory candidates; la trascrizione e gli aggiornamenti percettivi continuano a raggiungere il Dialogue Manager. Per istruzioni di installazione aggiornate, consulta la [pagina ufficiale di Ollama per Linux](https://ollama.com/download/linux).

## Memory manager

`memory_manager_python` è separato dal Dialogue Manager. Riceve i `memory_candidate` prodotti dall'LLM Interpreter, scarta quelli sotto le soglie di affidabilità/utilità, deduplica i fatti uguali e conserva come conflitti i valori discordanti. Un candidate con `replace_memory_id` aggiorna esplicitamente un fatto precedente. SQLite mantiene fatti strutturati e provenienza; Hindsight aggiunge retain, recall e reflect in un bank per partecipante. `memory_delete` rimuove un fatto e le relative evidenze e inoltra la cancellazione a Hindsight. La ricerca è sempre limitata al `participant_id`.

Le soglie iniziali sono `minimum_confidence=0.6` e `minimum_utility=0.5`. L'LLM Interpreter interroga questo manager prima di interpretare ogni turno e inoltra i candidati che superano la validazione.

Per abilitare Hindsight, configura `HINDSIGHT_BASE_URL` e, se necessario, `HINDSIGHT_API_KEY` nell'ambiente dell'app. Il servizio Hindsight deve essere avviato separatamente e configurato con un provider LLM. Senza il servizio, il registro SQLite resta disponibile.

## Goal manager

`goal_manager_python` adatta il formato dell'albero e la gestione degli stati del progetto [MIRA](https://github.com/ls-cnr/MIRA) al grafo TEN. Conserva per partecipante alberi `{"goals": [...]}` con campi MIRA (`goal_id`, `goal_type`, `goal_name`, `description`, `status`, `information`, `score`, `goal_link`, `children`). L'LLM Interpreter legge l'albero prima di ogni turno, invia nuovi rami con `merge` e applica le `goal_observation`; il manager ricalcola gli stati compositi e restituisce il prossimo goal da affrontare.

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
- `dialogue_policy_python` - decide in modo conservativo se rispondere, attendere o continuare ad ascoltare
- `response_generator_python` - genera testo per le decisioni approvate dalla policy
- `memory_manager_python` - conserva e recupera memorie strutturate e semantiche
- `goal_manager_python` - mantiene obiettivi gerarchici e informazioni raccolte
- `llm_interpreter_python` - interpreta i turni con Ollama e integra goal, memoria e Dialogue State
- `debug_logger_python` - stampa nel terminale i messaggi e i metadati multimediali collegati
