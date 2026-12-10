# Dialogue Policy

La Dialogue Policy riceve gli snapshot `dialogue_state` e pubblica `dialogue_decision`.
La prima versione applica regole conservative:

- considera soltanto domande e richieste ancora pendenti;
- risponde solo se l'LLM Interpreter indica esplicitamente `addressee: "avatar"` (o un alias riconosciuto);
- richiede `turn_available: true`; se il turno è falso o sconosciuto, emette `wait`;
- usa `ask_clarification` quando una richiesta diretta contiene ambiguità;
- deduplica le decisioni già pubblicate per la stessa interazione e azione.

Le azioni che richiedono di parlare sono `answer_question`, `handle_request` e
`ask_clarification`. `listen` e `wait` hanno `should_speak: false`.

Questa estensione seleziona l'azione ma non genera testo, non avvia il TTS e non
risolve l'interazione pendente: un futuro response manager dovrà consumare
`dialogue_decision`, generare la risposta e pubblicare l'evento di completamento.
