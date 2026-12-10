# Response Generator

Il modulo abbina `dialogue_decision` e `response_context` tramite `source_event_id`.
Genera testo solo se la decisione contiene `should_speak: true`; i messaggi possono
arrivare in entrambi gli ordini. La risposta viene inviata sulla porta `response_text`.

Ollama usa per impostazione predefinita `http://127.0.0.1:11434` e il modello
`llama3.1`. Le stesse proprietà sono configurabili nel grafo TEN.

Il modulo produce testo, non audio. Un'estensione TTS deve consumare `response_text`
e segnalare quando la riproduzione è terminata prima che l'interazione venga chiusa.
