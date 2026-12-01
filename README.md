## Guida rapida

Riferirsi a [TEN Manager](https://theten.ai/docs/ten_framework/getting-started/quick-start) per installare i requisiti, dipendentemente dal sistema operativo

Per inizializzare l'app

```bash
tman install
```

## Demo web locale

Per verificare il nodo end-to-end, avvia l’app TEN (il nodo `audio_upload` espone il client web e invia gli `AudioFrame` al nodo `prosody_analyzer`):

```bash
./bin/bootstrap
./bin/start
```

Apri `http://127.0.0.1:8000` e carica un WAV PCM signed 16-bit di almeno 2 secondi (massimo 50 MB). Se compaiono i risultati eGeMAPSv02, l’audio ha attraversato il grafo TEN e l’analizzatore ha restituito i dati.

## Ingresso da Unity

Il grafo include anche `websocket_server` su `ws://127.0.0.1:8765`, collegato al prosody analyzer tramite l’uscita audio TEN `pcm_frame`. Il manifest dell’addon indica che l’audio deve arrivare come PCM codificato in base64; il nodo è configurato per 16 kHz, mono, 16 bit. Usa una sola sorgente audio alla volta (`audio_upload` oppure Unity), perché entrambe confluiscono nello stesso buffer dell’analizzatore.

Il prosody analyzer riceve soltanto l’audio. I metadati e i segnali LR-ASD, engagement e head pose andranno collegati a un modulo dedicato; il manifest di `websocket_server` espone solo un’uscita dati generica `pcm_frame`, senza porte specifiche per questi segnali.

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
