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
