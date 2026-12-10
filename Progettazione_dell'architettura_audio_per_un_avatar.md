## 1. Introduzione

L'obiettivo del progetto è sviluppare un avatar conversazionale in grado di interagire in modo naturale con una o più persone, interpretando non soltanto il contenuto linguistico degli interventi, ma anche gli elementi contestuali e sociali che caratterizzano una conversazione reale.

L'avatar non deve comportarsi come un semplice sistema domanda-risposta che reagisce automaticamente a ogni frase pronunciata. Deve essere in grado di comprendere se un intervento è effettivamente rivolto a lui, riconoscere quando è opportuno partecipare a una conversazione, valutare quando è preferibile attendere e, in alcuni casi, scegliere deliberatamente di non intervenire.

Questa esigenza rende necessario un sistema che integri più fonti di informazione:

- **Input audio:** trascrizione del parlato, identificazione dello speaker, prosodia, eventuali segnali emotivi e informazioni temporali.
- **Input video:** presenza e posizione dei partecipanti, direzione dello sguardo, movimenti e altri segnali visivi rilevanti.
- **Informazioni conversazionali:** cronologia degli interventi, argomento corrente, domande in sospeso e stato dell'interazione.
- **Informazioni persistenti:** preferenze, caratteristiche e informazioni sull'utente recuperabili da conversazioni precedenti.
- **Informazioni orientate agli obiettivi:** obiettivi e sotto-obiettivi attivi, informazioni già raccolte e informazioni ancora necessarie.

La progettazione si concentra principalmente sul **Dialogue Module**, che va ad integrarsi nell'architettura già esistente dell'avatar![[photo_2026-11-19_11-59-48.jpg]]


E nello specifico, possiamo individuare tre macro-moduli che compongono il Dialogue Module![[photo_2026-11-19_11-59-41.jpg]]
## 2. Requisiti del sistema

### 2.1 Requisiti funzionali

Il sistema dovrà essere in grado di:

1. Comprendere gli input provenienti dal Perceptual Layer
2. Identificare il tipo di intervento: domanda, risposta, richiesta, conferma, correzione, e così via.
3. Interpretare a chi è rivolto un intervento, considerando il contenuto linguistico e gli indizi contestuali disponibili.
4. Mantenere una rappresentazione aggiornata dello stato della conversazione.
5. Conservare la cronologia degli eventi e degli interventi rilevanti.
6. Recuperare informazioni pertinenti dalla Memoria e dal Goal Manager.
7. Valutare se intervenire, attendere, continuare ad ascoltare o rimanere in silenzio.
8. Selezionare il tipo di azione conversazionale più appropriato.
9. Pianificare e generare risposte coerenti con il contesto, il ruolo dell'avatar e gli obiettivi attivi.
10. Gestire interruzioni, cambi di argomento, conversazioni multi-partecipante e situazioni ambigue.

### 2.2 Requisiti comportamentali

Oltre alle funzionalità, è necessario definire alcuni vincoli sul comportamento dell'avatar:

- La disponibilità tecnica del turno non obbliga l'avatar a parlare.
- L'avatar non deve presumere che ogni frase pronunciata in sua presenza sia rivolta a lui.
- Non deve interrompere automaticamente una conversazione tra persone.
- Deve poter modificare una decisione quando cambia la situazione.
- Deve poter offrire aiuto in modo proattivo, ma senza risultare invasivo.
- Deve poter attendere ulteriori informazioni prima di formulare una risposta.
- Il silenzio deve essere considerato un comportamento legittimo e non un errore del sistema.

## 3. Gestione dei turni
Assumiamo che il Perceptual Layer produca un'informazione di _turn availability_, ottenuta combinando diversi segnali, ad esempio:

- Voice Activity Detection (VAD);
- turn detection e rilevamento della conclusione dell'enunciato;
- identificazione dello speaker;
- LR-ASD;
- Modulo di Engagement

Questa informazione descrive la possibilità tecnica di prendere la parola, ma non stabilisce se sia opportuno farlo.

La decisione finale va presa in base a certe condizioni e regole da decidere. Per esempio:

- se l'utente pone una domanda direttamente all'avatar e il turno è disponibile, l'avatar può rispondere;
- se due persone stanno conversando tra loro, l'avatar può continuare ad ascoltare;
- se l'utente manifesta una difficoltà, l'avatar può valutare se offrire aiuto;
- se la persona interrompe l'avatar, il sistema deve rivalutare la situazione e, se necessario, interrompere la generazione audio.

## 4. Perceptual Layer

Il Perceptual Layer raccoglie le informazioni provenienti dall'ambiente e le trasforma in segnali utilizzabili dai moduli conversazionali. Per semplicità, in questa fase si assume che i moduli di percezione audio e video siano già disponibili e che il loro compito sia produrre eventi e informazioni strutturate. 

### 4.1 Output audio

Gli output audio possono comprendere:

- trascrizione del parlato;
- identificativo dello speaker;
- affidabilità dell'identificazione;
- informazioni prosodiche, come variazioni di pitch, intensità, velocità del parlato e pause;
- eventuali etichette emotive;
- timestamp e informazioni sulla segmentazione dell'enunciato.

### 4.2 Output video

Gli output video possono comprendere:

- presenza o assenza di partecipanti;
- identificativi temporanei associati ai partecipanti;
- posizione e movimento;
- direzione approssimativa dello sguardo;
- orientamento della testa;
- gesti o altri eventi visivi rilevanti.
## 5. Architettura generale

Per il Dialogue Manager, quindi il modulo che si va ad interfacciare con la memoria e con il goal manager, ho ipotizzato la seguente struttura:

![[Pasted image 20261124131040.png|566]]


## 6. Gestione degli input

Il perception layer, essendo composto da diversi moduli, genera dati con strutture eterogenee. Per poterli gestire al meglio dovrebbero essere organizzati in un formato comune.
Abbiamo bisogno di un modulo che:

- riceva gli eventi dai diversi moduli;
- ne uniformi la struttura;
- conservi la provenienza;
- associ timestamp e identificativi;
- aggreghi eventi correlati;
- gestisca eventi duplicati, ritardati o fuori ordine;
- inoltri gli eventi ai componenti interessati.

### 6.1 Formato comune degli eventi

Un possibile formato generale è:

```json
{
  "event_id": "evt_0001",
  "event_type": "participant_entered",
  "timestamp": "2026-11-24T10:00:02Z",
  "source": "visual_tracking",
  "data": {
    "participant_id": "user_02"
  }
}
```

Per un evento audio:

```json
{
  "event_id": "evt_0002",
  "event_type": "speech_recognition",
  "timestamp": "2026-11-24T10:00:00Z",
  "source": "stt",
  "speaker_id": "user_01",
  "data": {
    "text": "Mi piacerebbe organizzare un viaggio a Roma",
    "prosody": {...
    ...
    ...
  }
}
```

### 6.2 Aggregazione degli eventi

Gli eventi non arrivano necessariamente in un'unica soluzione. Un sistema STT può, per esempio, produrre segmenti parziali prima di restituire la trascrizione definitiva. Nel frattempo, il modulo di prosodia o il sistema di speaker identification potrebbero aver già prodotto le proprie informazioni.

Può quindi essere utile un meccanismo di aggregazione che attenda la disponibilità di un insieme sufficiente di eventi correlati prima di avviare l'interpretazione semantica.

L'aggregazione non deve tuttavia introdurre ritardi eccessivi. Alcuni eventi, come l'interruzione dell'avatar o l'ingresso di un partecipante, potrebbero richiedere una gestione immediata. È quindi opportuno distinguere tra:

- **eventi immediati**, da elaborare appena ricevuti;
- **eventi aggregabili**, che possono essere raccolti per un breve intervallo;
- **eventi incrementali**, che aggiornano progressivamente un'informazione già disponibile.

## 7. Conversation Understanding

Il Conversation Understanding è il componente responsabile dell'interpretazione degli eventi ricevuti e dell'aggiornamento della rappresentazione della situazione conversazionale.

Non deve essere considerato semplicemente come una chiamata a un LLM. Alcuni eventi possono essere gestiti tramite logica deterministica, mentre altri richiedono un'interpretazione semantica e contestuale.

Si possono distinguere tre responsabilità principali:

1. Event Processing.
2. LLM Interpreter.
3. State Integration.

### 7.1 Event Processing

L'Event Processing gestisce gli eventi che non richiedono necessariamente un'interpretazione linguistica.

Esempi:

- aggiornamento dei partecipanti presenti;
- ingresso o uscita di una persona dalla scena;
- a chi si rivolge chi sta parlando (tramite engagement module, posizione della testa)
- aggiornamento dello speaker identificato;
- aggiornamento della disponibilità del turno;
- rilevamento di un'interruzione;
- aggiornamento dello stato di riproduzione del TTS.

Questi eventi possono essere gestiti direttamente, senza coinvolgere un LLM. In questo modo si riducono latenza e costi e si mantiene un comportamento deterministico per le informazioni che possono essere ricavate direttamente dai moduli percettivi.

### 7.2 LLM Interpreter

L'LLM Interpreter riceve gli input linguistici e il contesto pertinente e restituisce un'interpretazione strutturata, utilizzabile dagli altri moduli.

Non deve limitarsi a classificare una frase come domanda, risposta o affermazione. Per comprendere correttamente un intervento deve considerare anche ciò che è accaduto precedentemente, le domande ancora in sospeso, l'argomento corrente e gli obiettivi attivi.

Tra le informazioni che può estrarre troviamo:

- **Speech act:** funzione comunicativa dell'enunciato, ad esempio domanda, risposta, richiesta, conferma, correzione o rifiuto.
- **Intent:** ciò che l'utente intende ottenere o comunicare.
- **Entities:** entità, valori, vincoli e preferenze menzionati.
- **Topic e subtopic:** argomento principale e relativo sottoargomento.
- **Riferimenti contestuali:** collegamenti a messaggi precedenti, persone, oggetti o domande in sospeso.
- **Addressee:** possibile destinatario dell'intervento.
- **Ambiguities:** informazioni ambigue o interpretazioni alternative.
- **Memory candidates:** informazioni che potrebbero essere utili da conservare.
- **Goal candidates:** nuovi obiettivi o aggiornamenti da sottoporre al Goal Manager.

L'interpretazione del destinatario non è sempre semplice, quindi si potrebbe usare una combinazione tra i risultati dell'interprete llm e dell'event processing.

#### Esempio di interpretazione

Alla frase:

> Mi piacerebbe organizzare un viaggio di cinque giorni a Roma a dicembre, possibilmente spendendo poco.

L'LLM Interpreter potrebbe restituire una struttura simile alla seguente:

```json
{
  "speech_act": {
    "type": "request"
  },
  "intent": {
    "type": "travel_planning",
    "description": "Organizzare un viaggio a Roma"
  },
  "entities": {
    "destination": "Roma",
    "duration": "5 giorni",
    "period": "dicembre",
    "budget_preference": "economico"
  },
  "conversation": {
    "topic": "organizzazione di un viaggio"
  },
  "memory_candidates": [
    {
      "information": "L'utente potrebbe preferire viaggi economici",
      "type": "preference",
      "confidence": 0.75
    }
  ],
  "goal_candidate": {
    "description": "Organizzare un viaggio di cinque giorni a Roma a dicembre",
    "complexity": "complex"
  },
  "ambiguities": []
}
```

Anche questo è un esempio concettuale, non uno schema definitivo. 

### 7.3 State Integration

L'output dell'LLM Interpreter non dovrebbe modificare direttamente tutti i componenti del sistema. È preferibile introdurre una fase di integrazione che verifichi i risultati e aggiorni i componenti responsabili dei dati interessati.

Lo State Integration può:

- verificare che l'output rispetti lo schema previsto;
- controllare la coerenza con lo stato corrente;
- confrontare informazioni provenienti da fonti differenti;
- conservare l'incertezza quando le fonti sono in conflitto;
- aggiornare il Dialogue State;
- registrare gli eventi nella Conversation History;
- inoltrare candidati di memoria al Memory Manager;
- inoltrare nuovi obiettivi o aggiornamenti al Goal Manager.

## 8. Contesto della conversazione

Per interpretare correttamente un intervento non è sufficiente analizzare il testo isolatamente. È necessario fornire al sistema un contesto che descriva la conversazione in corso e recuperi le informazioni pregresse pertinenti.

Comprende:

- Dialogue State;
- Conversation History;
- informazioni pertinenti provenienti da Memoria e Goal Manager.

Questi elementi hanno responsabilità differenti e non devono essere confusi.

### 8.1 Dialogue State

Il Dialogue State è una rappresentazione strutturata e aggiornata della situazione conversazionale. Non è una copia della cronologia: contiene le informazioni che il sistema considera attualmente rilevanti per comprendere e gestire l'interazione.

Tra le informazioni che può contenere troviamo:

- **Participants:** persone presenti e relativo stato di presenza.
- **Speaker State:** speaker attuale e informazioni recenti sui cambi di speaker.
- **Conversational Context:** argomento principale, sottoargomento e fase della conversazione.
- **Interaction State:** destinatario probabile degli interventi, coinvolgimento dell'avatar e interazioni in sospeso.
- **Turn State:** disponibilità del turno.

Un possibile esempio:

```json
{
  "participants": {
    "user_01": {
      "present": true
    },
    "user_02": {
      "present": true
    }
  },
  "speaker_state": {
    "current_speaker": "user_01"
  },
  "conversational_context": {
    "topic": "travel",
    "subtopic": "planning"
  },
  "interaction_state": {
    "addressed_to_avatar": {
      "value": true,
      "confidence": 0.87
    },
    "pending_interactions": []
  },
  "turn_state": {
    "turn_available": true,
  },
  
}
```

Lo schema è indicativo. In una versione più completa sarebbe opportuno associare alle informazioni anche la fonte, il timestamp e il livello di affidabilità. Per esempio, il partecipante identificato come speaker può derivare da un modulo di speaker recognition, mentre il fatto che stia parlando all'avatar è un'interpretazione basata su più segnali.

### 8.2 Conversation History

La Conversation History conserva una registrazione cronologica degli eventi e degli interventi rilevanti.

Ha due funzioni principali:

1. Permettere di ricostruire ciò che è avvenuto durante l'interazione.
2. Fornire al modello linguistico il contesto necessario per interpretare correttamente i messaggi successivi.

Le chiamate a un LLM tramite una normale API non condividono automaticamente la cronologia delle chiamate precedenti..

Un esempio di cronologia:

```
[10:00] user_01:
  "Vorrei organizzare un viaggio."

[10:00] Conversation Understanding:
  topic = travel
  speech_act = request

[10:00] Goal Manager:
  Nuovo goal ricevuto

[10:01] Avatar:
  "Dove vorresti andare?"

[10:01] user_01:
  "A Roma."
```

Non è necessariamente utile inviare l'intera cronologia a ogni chiamata. Le conversazioni possono diventare molto lunghe e contenere informazioni non pertinenti all'intervento corrente. Una strategia possibile consiste nel combinare:

- gli ultimi messaggi;
- una sintesi aggiornata della conversazione;
- le domande e le interazioni ancora in sospeso;
- le informazioni recuperate selettivamente dalla Memoria e dal Goal Manager.

## 9. Memoria

La Memoria conserva informazioni che possono essere utili anche al di fuori della conversazione corrente, permettendo all'avatar di mantenere una certa continuità tra interazioni differenti.

Esempi di informazioni potenzialmente memorizzabili:

- preferenze generali;
- interessi ricorrenti;
- abitudini;
- informazioni personali condivise dall'utente;
- progetti e attività ricorrenti;
- informazioni apprese durante interazioni precedenti.

### 9.1 Inserimento delle informazioni

L'LLM Interpreter può identificare informazioni potenzialmente utili da conservare e produrre dei _memory candidates_. 

Il Memory Manager dovrà valutare:

- rilevanza e utilità futura;
- presenza di informazioni contraddittorie;
- necessità di aggiornare una memoria già esistente;

### 9.2 Recupero delle informazioni

Quando un nuovo input richiede informazioni pregresse, si può interrogare la Memoria e fornire ai moduli soltanto i risultati pertinenti.

La memoria può contenere informazioni riferite a persone differenti. In una conversazione multi-partecipante è quindi importante conservare la provenienza: una preferenza espressa da un partecipante non deve essere attribuita automaticamente a un altro.

## 10. Goal Manager

Il Goal Manager è un componente già individuato per la gestione di richieste articolate e obiettivi complessi. Il riferimento scelto è il modello presentato in _Graph of Goal-Oriented Thoughts: Design and Implementation of LLM Agents_.

Nel progetto, il Goal Manager mantiene la responsabilità di:

- rappresentare gli obiettivi e i relativi sotto-obiettivi;
- conservare lo stato degli obiettivi;
- identificare informazioni già disponibili e informazioni mancanti;
- valutare l'avanzamento;
- individuare quando è necessario richiedere ulteriori informazioni.

Il Dialogue Manager può consultare il Goal Manager per capire a che punto si trova una richiesta, quali informazioni sono già state raccolte e quali sono ancora necessarie. Queste informazioni possono influenzare la scelta della prossima azione: chiedere un dettaglio mancante, fornire un aggiornamento oppure attendere.

## 11. Dialogue Policy

La Dialogue Policy è il componente che decide come deve comportarsi l'avatar sulla base del contesto disponibile.

è utile distinguere due responsabilità:

1. **Scelta del momento opportuno:** decide se e quando l'avatar dovrebbe intervenire.
2. **Scelta dell'azione da eseguire:** decide quale azione eseguire, una volta stabilito che un intervento è appropriato.    

### 11.1 Scelta del momento opportuno
La decisione può dipendere da diversi fattori:

- disponibilità tecnica del turno;
- probabilità che l'intervento sia rivolto all'avatar;
- presenza di altri interlocutori;
- eventuali sovrapposizioni tra speaker;
- contenuto e rilevanza dell'intervento;
- presenza di domande in sospeso;
- obiettivi attivi;
- segnali di difficoltà o richiesta di aiuto;
- comportamento corrente dell'avatar, ad esempio se sta già parlando.

Se l'avatar sta per parlare ma nel frattempo un partecipante riprende la conversazione, l'intervento può essere rinviato o annullato.

### 11.2 Scelta dell'azione da eseguire

Dopo che si è stabilito che è opportuno intervenire, va individuato il tipo di azione conversazionale.

Possibili azioni:

- rispondere a una domanda;
- fare una domanda;
- chiedere un chiarimento;
- confermare o correggere un'informazione;
- proporre un suggerimento;
- offrire aiuto;
- fornire un aggiornamento sullo stato di un obiettivo;
- intervenire per moderare o facilitare una conversazione;
- segnalare di aver compreso o ascoltato;
- rinunciare all'intervento se le condizioni cambiano.

La scelta dipende dal Dialogue State, dalla cronologia, dagli obiettivi attivi e dalle informazioni recuperate dalla Memoria.

Per esempio potrebbe esserci un momento di pausa, viene segnalato che la conversazione potrebbe non continuare, allora l'avatar prende parola per chiarire o terminare le "pending_interactions" presenti nello Stato

### 11.3 Prima implementazione nel progetto

L'estensione `dialogue_policy_python` implementa una prima policy deterministica collegata agli snapshot del Dialogue Manager. Considera le domande e richieste ancora pendenti e autorizza un'azione che parla solo quando l'interpretazione indica esplicitamente l'avatar come destinatario e il turno risulta disponibile. In caso di ambiguità seleziona una richiesta di chiarimento; senza indirizzamento esplicito continua ad ascoltare; con disponibilità del turno falsa o sconosciuta attende.

La policy pubblica `dialogue_decision` con l'azione, la motivazione e i riferimenti all'interazione. Questa prima versione non genera il testo, non avvia il TTS, non interrompe la riproduzione e non risolve l'interazione: queste responsabilità spettano ai successivi moduli di risposta e output.

## 12. Risposta

Una volta selezionata l'azione da eseguire, va generata la risposta.
Va definito cosa comunicare e con quale struttura.

Può stabilire:

- quali informazioni includere;
- se la risposta deve essere breve o articolata;
- quale tono adottare;
- se è opportuno includere una spiegazione o un suggerimento.

Prima di inviare il contenuto al livello di output, è utile effettuare controlli per verificare che:

- la risposta sia coerente con l'azione selezionata;
- rispetti il ruolo e le regole dell'avatar;
- non risponda a una richiesta diversa da quella effettivamente formulata;
- non sia diventata obsoleta a causa di un cambiamento della situazione.

Quest'ultimo punto è particolarmente importante visto che tra la generazione della risposta e la sua riproduzione, un utente potrebbe riprendere a parlare o interrompere l'avatar.

## 13. Output 

### 13.1 TTS

Il testo validato viene inviato al sistema Text-to-Speech, che produce l'audio da riprodurre.

### 13.2 Avatar Behavior

In parallelo all'audio, il sistema può gestire animazioni e movimenti fisici dell'avatar:

- lip sync;
- gesti;
- movimenti del corpo;
- animazioni associate al parlato;
- segnali di ascolto e feedback non verbale.

## 15. Considerazioni su TEN Framework

Da prendere in considerazione la possibilità di utilizzare **TEN Framework** in alternativa a Pipecat.

Elementi potenzialmente interessanti per il progetto:

- possibilità di sviluppare moduli in linguaggi differenti;
- definizione della pipeline attraverso un grafo;
- interfaccia grafica per configurare e gestire le estensioni;
- TEN Cloud Store e TEN Manager per la distribuzione e gestione delle estensioni.

Queste caratteristiche potrebbero facilitare lo sviluppo di moduli personalizzati, ad esempio un modulo di prosodia o un componente dedicato al Dialogue Manager, mantenendoli separati dai moduli percettivi.

